"""Native PostgreSQL qualification of the isolated financial read snapshot."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import DatabaseError, connection, connections, transaction

from apps.billing.financial_snapshot import FinancialSnapshotUnavailable, financial_read_snapshot


@pytest.mark.django_db(transaction=True)
def test_snapshot_sees_same_rows_across_concurrent_commit(django_user_model):
    user = django_user_model.objects.create_user(username="sync-snapshot-before")

    def concurrent_update():
        try:
            django_user_model.objects.filter(pk=user.pk).update(username="sync-snapshot-after")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with financial_read_snapshot():
            with connection.cursor() as cursor:
                cursor.execute("SHOW transaction_isolation")
                assert cursor.fetchone()[0] == "repeatable read"
                cursor.execute("SHOW transaction_read_only")
                assert cursor.fetchone()[0] == "on"
            assert django_user_model.objects.get(pk=user.pk).username == "sync-snapshot-before"
            executor.submit(concurrent_update).result(timeout=10)
            assert django_user_model.objects.get(pk=user.pk).username == "sync-snapshot-before"
    assert django_user_model.objects.get(pk=user.pk).username == "sync-snapshot-after"
    assert connection.get_autocommit()


@pytest.mark.django_db(transaction=True)
def test_snapshot_rejects_writes_and_restores_autocommit(django_user_model):
    user = django_user_model.objects.create_user(username="sync-snapshot-no-write")
    with pytest.raises(DatabaseError):
        with financial_read_snapshot():
            django_user_model.objects.filter(pk=user.pk).update(username="sync-snapshot-forbidden")
    assert connection.get_autocommit()
    assert django_user_model.objects.get(pk=user.pk).username == "sync-snapshot-no-write"


@pytest.mark.django_db(transaction=True)
def test_snapshot_refuses_existing_transaction():
    with transaction.atomic():
        with pytest.raises(FinancialSnapshotUnavailable):
            with financial_read_snapshot():
                pytest.fail("Nested snapshot must not run.")
