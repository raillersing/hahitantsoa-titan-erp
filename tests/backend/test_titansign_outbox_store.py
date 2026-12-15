"""PostgreSQL test schemas only; never install outbox DDL in ERP settings."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, connections, transaction

from apps.signatures.outbox_store import (
    MAX_ATTEMPTS,
    OutboxCandidate,
    OutboxError,
    RetryableOutboxError,
    consume_next_candidate,
    outbox_guard_statements,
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
        for statement in outbox_guard_statements(name):
            cursor.execute(statement)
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


@pytest.mark.django_db
@pytest.mark.parametrize("failure", ["rollback", "return_value"])
def test_callback_must_not_silently_fail(schema, candidate, failure):
    stage_outbox_candidate(candidate, schema=schema)

    def fail(event, alias):
        write_projection(schema, event, alias)
        if failure == "rollback":
            transaction.set_rollback(True, using=alias)
            return None
        return False

    with pytest.raises(OutboxError, match="outbox_projection_not_committed"):
        consume_next_candidate(schema=schema, apply_database_projection=fail)
    assert status(schema, candidate) == ("pending", 0)
    assert projection_count(schema) == 0


@pytest.mark.django_db
def test_global_event_id_collision_across_tenants(schema, candidate):
    stage_outbox_candidate(candidate, schema=schema)
    other = replace(candidate, tenant_id=uuid4(), request_id=uuid4())
    with pytest.raises(OutboxError, match="outbox_event_conflict"):
        stage_outbox_candidate(other, schema=schema)
    assert status(schema, candidate) == ("pending", 0)


@pytest.fixture
def committed_schema(schema):
    # transaction=True tests create a committed schema visible to other connections.
    # Explicitly remove it; normal ORM flush does not clean arbitrary schemas.
    try:
        yield schema
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f'DROP SCHEMA "{schema}" CASCADE')


def worker_consume(schema):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET statement_timeout = '10s'")
        return consume_next_candidate(
            schema=schema,
            apply_database_projection=lambda event, alias: write_projection(schema, event, alias),
        )
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("second_event", [False, True])
def test_concurrent_worker_skips_locked_event(committed_schema, candidate, second_event):
    schema = committed_schema
    other = replace(candidate, event_id=uuid4(), request_id=uuid4())
    with transaction.atomic():
        stage_outbox_candidate(candidate, schema=schema)
        if second_event:
            stage_outbox_candidate(other, schema=schema)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    f'SELECT event_id FROM "{schema}".titansign_finalization_outbox '
                    "WHERE event_id = %s FOR UPDATE",
                    [candidate.event_id],
                )
                assert cursor.fetchone()[0] == candidate.event_id
            result = pool.submit(worker_consume, schema).result(timeout=15)
            assert result == ("delivered" if second_event else None)
            assert status(schema, candidate) == ("pending", 0)
        assert pool.submit(worker_consume, schema).result(timeout=15) == "delivered"
        assert pool.submit(worker_consume, schema).result(timeout=15) is None
    assert status(schema, candidate) == ("delivered", 1)
    assert projection_count(schema) == (2 if second_event else 1)


@pytest.mark.django_db(transaction=True)
def test_concurrent_exact_stage_creates_one_event(committed_schema, candidate):
    schema = committed_schema
    barrier = Barrier(2, timeout=10)

    def stage():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '10s'")
            with transaction.atomic():
                barrier.wait()
                return stage_outbox_candidate(candidate, schema=schema)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(stage)
        second = pool.submit(stage)
        assert first.result(timeout=15) == second.result(timeout=15) == candidate.event_id
    with connection.cursor() as cursor:
        cursor.execute(f'SELECT count(*) FROM "{schema}".titansign_finalization_outbox')
        assert cursor.fetchone()[0] == 1
    assert status(schema, candidate) == ("pending", 0)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "mutation",
    [
        "UPDATE {table} SET tenant_id = gen_random_uuid()",
        "UPDATE {table} SET final_sha256 = repeat('d', 64)",
        "UPDATE {table} SET attempts = 3",
        "DELETE FROM {table}",
        "TRUNCATE TABLE {table}",
    ],
)
def test_outbox_guards_preserve_metadata_and_history(schema, candidate, mutation):
    stage_outbox_candidate(candidate, schema=schema)
    table = f'"{schema}".titansign_finalization_outbox'
    with pytest.raises(DatabaseError), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(mutation.format(table=table))
    assert stage_outbox_candidate(candidate, schema=schema) == candidate.event_id
    assert status(schema, candidate) == ("pending", 0)


@pytest.mark.django_db
def test_delivered_event_cannot_be_reset(schema, candidate):
    stage_outbox_candidate(candidate, schema=schema)
    assert (
        consume_next_candidate(
            schema=schema,
            apply_database_projection=lambda event, alias: write_projection(schema, event, alias),
        )
        == "delivered"
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                f'UPDATE "{schema}".titansign_finalization_outbox '
                "SET state = 'pending', attempts = 0, delivered_at = NULL"
            )
    assert status(schema, candidate) == ("delivered", 1)
