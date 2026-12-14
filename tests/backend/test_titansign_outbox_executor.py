import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.signatures import outbox_executor
from apps.signatures.outbox_store import OutboxError


@pytest.fixture
def batch(monkeypatch):
    connection = SimpleNamespace(get_autocommit=Mock(return_value=True))
    consumer = Mock()
    monkeypatch.setattr(outbox_executor, "connections", {"worker": connection})
    monkeypatch.setitem(
        sys.modules,
        "apps.signatures.finalization_transaction",
        SimpleNamespace(consume_verified_finalization_candidate=consumer),
    )
    options = {
        "schema": "ts_qualification",
        "using": "worker",
        "resolve_inputs": Mock(),
        "key_provider": Mock(),
        "verify_role_artifact": Mock(),
        "verify_final_document": Mock(),
        "apply_database_projection": Mock(),
    }
    return connection, consumer, options


def test_batch_reports_only_counts_and_always_calls_guarded_consumer(batch):
    _, consumer, options = batch
    consumer.side_effect = ["delivered", "pending", "quarantined", None]
    result = outbox_executor.run_finalization_batch(**options, should_stop=lambda: False)
    assert result == outbox_executor.OutboxBatchResult(1, 1, 1)
    assert consumer.call_count == 4
    consumer.assert_called_with(**options)


def test_batch_honors_limit_and_shutdown_between_events(batch):
    _, consumer, options = batch
    consumer.return_value = "delivered"
    result = outbox_executor.run_finalization_batch(**options, should_stop=lambda: False, limit=2)
    assert result.delivered == consumer.call_count == 2
    consumer.reset_mock()
    stop = Mock(side_effect=[False, True])
    result = outbox_executor.run_finalization_batch(**options, should_stop=stop)
    assert result.delivered == consumer.call_count == 1


def test_batch_rejects_transaction_owned_by_caller(batch):
    connection, consumer, options = batch
    connection.get_autocommit.return_value = False
    with pytest.raises(OutboxError, match="outbox_batch_requires_autocommit"):
        outbox_executor.run_finalization_batch(**options, should_stop=lambda: False)
    consumer.assert_not_called()


def test_batch_does_not_mask_failed_verification_or_continue_to_project(batch):
    _, consumer, options = batch
    consumer.side_effect = OutboxError("invalid_finalization")
    with pytest.raises(OutboxError, match="invalid_finalization"):
        outbox_executor.run_finalization_batch(**options, should_stop=lambda: False)
    assert consumer.call_count == 1
    options["apply_database_projection"].assert_not_called()
