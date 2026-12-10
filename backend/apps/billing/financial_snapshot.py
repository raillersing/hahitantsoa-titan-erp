from contextlib import contextmanager

from django.db import connection, transaction


class FinancialSnapshotUnavailable(RuntimeError):
    """A coherent PostgreSQL read transaction cannot be established."""


@contextmanager
def financial_read_snapshot():
    """Start an independent read-only snapshot before any business queries."""
    if (
        connection.vendor != "postgresql"
        or connection.in_atomic_block
        or not connection.get_autocommit()
    ):
        raise FinancialSnapshotUnavailable("Independent PostgreSQL snapshot required.")
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield
