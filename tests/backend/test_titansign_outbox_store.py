"""PostgreSQL test schemas only; never install outbox DDL in ERP settings."""

from dataclasses import replace
from uuid import uuid4

import pytest
from django.db import connection, connections, transaction

from apps.signatures.outbox_store import (
    MAX_ATTEMPTS,
    OutboxCandidate,
    OutboxError,
    RetryableOutboxError,
    consume_next_candidate,
    outbox_schema_statement,
    stage_outbox_candidate,
)


@pytest.fixture
def schema():
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL required")
    name = "ts_outbox_" + uuid4().hex
    with connection.cursor() as cursor:
        cursor.execute(f'CREATE SCHEMA "{name}"')
        cursor.execute(outbox_schema_statement(name))
        cursor.execute(f'CREATE TABLE "{name}".projection (event_id uuid PRIMARY KEY)')
    return name


@pytest.fixture
def candidate():
    return OutboxCandidate(uuid4(), uuid4(), uuid4(), uuid4(), "a" * 64, "b" * 64, "c" * 64)


def status(schema, candidate):
    with connection.cursor() as cursor:
        cursor.execute(
            f'SELECT state, attempts FROM "{schema}".titansign_finalization_outbox '
            "WHERE event_id = %s",
            [candidate.event_id],
        )
        return cursor.fetchone()


def projection_count(schema):
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT count(*) FROM "{schema}".projection')
        return cursor.fetchone()[0]


def write_projection(schema, candidate, using):
    with connections[using].cursor() as cursor:
        cursor.execute(
            f'INSERT INTO "{schema}".projection VALUES (%s)',
            [candidate.event_id],
        )


@pytest.mark.django_db
def test_idempotent_stage_and_atomic_delivery(schema, candidate):
    assert stage_outbox_candidate(candidate, schema=schema) == candidate.event_id
    assert stage_outbox_candidate(candidate, schema=schema) == candidate.event_id
    assert status(schema, candidate) == ("pending", 0)

    def apply(event, alias):
        write_projection(schema, event, alias)

    assert consume_next_candidate(schema=schema, apply_database_projection=apply) == "delivered"
    assert consume_next_candidate(schema=schema, apply_database_projection=apply) is None
    assert status(schema, candidate) == ("delivered", 1)
    assert projection_count(schema) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["event_id", "revision_id", "final_sha256", "manifest_sha256"])
def test_conflicting_retry_refused(schema, candidate, field):
    stage_outbox_candidate(candidate, schema=schema)
    changed = replace(candidate, **{field: "d" * 64 if field.endswith("sha256") else uuid4()})
    with pytest.raises(OutboxError, match="outbox_event_conflict"):
        stage_outbox_candidate(changed, schema=schema)
    assert status(schema, candidate) == ("pending", 0)


@pytest.mark.django_db
def test_outer_rollback_removes_candidate(schema, candidate):
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            stage_outbox_candidate(candidate, schema=schema)
            raise RuntimeError("synthetic finalization failure")
    assert status(schema, candidate) is None


@pytest.mark.django_db
def test_retry_rolls_back_projection_and_eventually_quarantines(schema, candidate):
    stage_outbox_candidate(candidate, schema=schema)

    def fail(event, alias):
        write_projection(schema, event, alias)
        raise RetryableOutboxError("synthetic sensitive text never persisted")

    for attempt in range(1, MAX_ATTEMPTS + 1):
        expected = "quarantined" if attempt == MAX_ATTEMPTS else "pending"
        assert consume_next_candidate(schema=schema, apply_database_projection=fail) == expected
        assert status(schema, candidate) == (expected, attempt)
        assert projection_count(schema) == 0
        assert consume_next_candidate(schema=schema, apply_database_projection=fail) is None
        if expected == "pending":
            with connection.cursor() as cursor:
                cursor.execute(
                    f'UPDATE "{schema}".titansign_finalization_outbox '
                    "SET available_at = clock_timestamp() WHERE event_id = %s",
                    [candidate.event_id],
                )


@pytest.mark.django_db
def test_unexpected_failure_rolls_back_everything(schema, candidate):
    stage_outbox_candidate(candidate, schema=schema)

    def fail(event, alias):
        write_projection(schema, event, alias)
        raise RuntimeError("synthetic worker crash")

    with pytest.raises(RuntimeError):
        consume_next_candidate(schema=schema, apply_database_projection=fail)
    assert status(schema, candidate) == ("pending", 0)
    assert projection_count(schema) == 0


@pytest.mark.django_db
def test_outer_rollback_reverts_delivery_and_projection(schema, candidate):
    stage_outbox_candidate(candidate, schema=schema)
    with pytest.raises(RuntimeError), transaction.atomic():
        consume_next_candidate(
            schema=schema,
            apply_database_projection=lambda event, alias: write_projection(schema, event, alias),
        )
        raise RuntimeError("synthetic commit failure")
    assert status(schema, candidate) == ("pending", 0)
    assert projection_count(schema) == 0


@pytest.mark.parametrize("schema_name", ["", "public;DROP TABLE x", "a.b", "UPPER", "a" * 64])
def test_reject_unsafe_schema_identifier(schema_name):
    with pytest.raises(OutboxError, match="outbox_invalid_schema"):
        outbox_schema_statement(schema_name)


@pytest.mark.parametrize("field", ["original_sha256", "final_sha256", "manifest_sha256"])
def test_reject_invalid_digest_before_db(candidate, field):
    with pytest.raises(OutboxError, match="outbox_invalid_candidate"):
        stage_outbox_candidate(replace(candidate, **{field: "bad"}), schema="test")


@pytest.mark.django_db(transaction=True)
def test_staging_requires_caller_owned_transaction(candidate):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL required")
    assert not connection.in_atomic_block
    with pytest.raises(OutboxError, match="outbox_transaction_required"):
        stage_outbox_candidate(candidate, schema="test")
