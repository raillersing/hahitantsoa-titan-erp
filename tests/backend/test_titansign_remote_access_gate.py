"""Rate-limit unit tests; simulated SQL/transaction, not PostgreSQL proof."""

import sys
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from apps.signatures.remote import access_gate as gate
from apps.signatures.remote.invitation import InvitationError


@pytest.fixture
def args():
    return dict(peer="192.0.2.1", tenant_id=uuid4(), invitation_id=uuid4(), key=b"k" * 32)


def test_domain_separation(args):
    source, target = gate.attempt_buckets(**args)
    assert len(source) == len(target) == 64 and source != target
    assert gate.attempt_buckets(**args) == (source, target)
    for field in ("tenant_id", "invitation_id"):
        a = gate.attempt_buckets(**(args | {field: uuid4()}))
        assert a[0] == source and a[1] != target
    assert gate.attempt_buckets(**(args | {"key": b"z" * 32}))[0] != source
    assert gate.attempt_buckets(**(args | {"peer": "192.0.2.2"}))[0] != source


def test_network_normalization(args):
    assert gate.attempt_buckets(**args) == gate.attempt_buckets(
        **(args | {"peer": "::ffff:192.0.2.1"})
    )
    a = gate.attempt_buckets(**(args | {"peer": "2001:db8:1:2::1"}))
    assert a == gate.attempt_buckets(**(args | {"peer": "2001:0db8:0001:0002::ffff"}))
    assert a != gate.attempt_buckets(**(args | {"peer": "2001:db8:1:3::1"}))


@pytest.mark.parametrize(
    "peer",
    [
        None,
        "",
        "unknown",
        "192.0.2.1:80",
        "192.0.2.1, 192.0.2.2",
        "fe80::1%eth0",
        " 192.0.2.1",
        "01.2.3.4",
        "x" * 100,
    ],
)
def test_bad_peer(args, peer):
    with pytest.raises(InvitationError):
        gate.attempt_buckets(**(args | {"peer": peer}))


@pytest.mark.parametrize("key", [None, "", b"x" * 31, b"x" * 65, bytearray(32), "x" * 32])
def test_bad_key(args, key):
    with pytest.raises(InvitationError):
        gate.attempt_buckets(**(args | {"key": key}))


@pytest.mark.parametrize("field", ["tenant_id", "invitation_id"])
@pytest.mark.parametrize("value", [None, "abc", __import__("uuid").UUID(int=0)])
def test_bad_scope(args, field, value):
    with pytest.raises(InvitationError):
        gate.attempt_buckets(**(args | {field: value}))


class FakeDB:
    vendor = "postgresql"
    in_atomic_block = False
    autocommit = True
    window = 600

    def __init__(self):
        self.rows = {}
        self.calls = []
        self.commits = 0
        self.rowcount = 0

    def get_autocommit(self):
        return self.autocommit

    @contextmanager
    def cursor(self):
        yield self

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        if sql.startswith("SELECT floor"):
            self.result = (self.window,)
        elif sql.startswith("INSERT"):
            bucket, window, limit = params
            old = self.rows.get((bucket, window), 0)
            self.result = None if old >= limit else (old + 1,)
            if self.result:
                self.rows[bucket, window] = old + 1
        elif sql.startswith("WITH expired"):
            cutoff, batch = params
            rows = sorted((k for k in self.rows if k[1] < cutoff), key=lambda k: (k[1], k[0]))[
                :batch
            ]
            for k in rows:
                del self.rows[k]
            self.rowcount = len(rows)
        else:
            raise AssertionError(sql)

    def fetchone(self):
        return self.result

    @contextmanager
    def atomic(self, *, using):
        assert using == "default" and not self.in_atomic_block
        self.in_atomic_block = True
        old = self.rows.copy()
        try:
            yield
        except BaseException:
            self.rows = old
            raise
        else:
            self.commits += 1
        finally:
            self.in_atomic_block = False


@pytest.fixture
def db(monkeypatch):
    d = FakeDB()
    mod = SimpleNamespace(connections={"default": d}, transaction=SimpleNamespace(atomic=d.atomic))
    monkeypatch.setitem(sys.modules, "django", SimpleNamespace(db=mod))
    monkeypatch.setitem(sys.modules, "django.db", mod)
    return d


def test_limits_and_new_window(args, db):
    for i in range(30):
        assert gate.charge_attempt(**args, schema="private") is (i < 5)
    assert not gate.charge_attempt(**(args | {"invitation_id": uuid4()}), schema="private")
    assert len(db.rows) == 2 and sorted(db.rows.values()) == [5, 30]
    assert db.commits == 31
    db.window += 60
    assert gate.charge_attempt(**args, schema="private")


def test_source_shared_across_tenants(args, db):
    for _ in range(30):
        assert gate.charge_attempt(**(args | {"tenant_id": uuid4()}), schema="private")
    assert not gate.charge_attempt(**(args | {"tenant_id": uuid4()}), schema="private")
    assert len(db.rows) == 31


def test_exchange_rejection_does_not_refund(args, db, monkeypatch):
    def reject(**kwargs):
        assert db.in_atomic_block and db.commits > 0
        raise InvitationError("remote_invitation_unavailable")

    monkeypatch.setattr(gate, "exchange_invitation", reject)
    for _ in range(6):
        with pytest.raises(InvitationError, match="^remote_invitation_unavailable$"):
            gate.throttled_exchange(
                **args,
                schema="private",
                token="bad",
                resolve_current_access=None,
                create_capture_session=None,
            )
    assert db.commits == 6 and sorted(db.rows.values()) == [5, 6]


def test_saturated_gate_never_calls_exchange(args, db, monkeypatch):
    for _ in range(5):
        gate.charge_attempt(**args, schema="private")
    monkeypatch.setattr(gate, "exchange_invitation", lambda **kw: pytest.fail("called"))
    with pytest.raises(InvitationError):
        gate.throttled_exchange(
            **args,
            schema="private",
            token="bad",
            resolve_current_access=None,
            create_capture_session=None,
        )


def test_success_delegates_without_key_or_peer(args, db, monkeypatch):
    sid = uuid4()

    def exchange(**kwargs):
        assert db.commits == 1 and db.in_atomic_block
        assert "key" not in kwargs and "peer" not in kwargs
        assert kwargs["token"] == "secret"
        return sid

    monkeypatch.setattr(gate, "exchange_invitation", exchange)
    assert (
        gate.throttled_exchange(
            **args,
            schema="private",
            token="secret",
            resolve_current_access=None,
            create_capture_session=None,
        )
        == sid
    )
    assert db.commits == 2
    assert "secret" not in repr(db.calls) and args["peer"] not in repr(db.calls)


@pytest.mark.parametrize(
    "field,value", [("vendor", "sqlite"), ("in_atomic_block", True), ("autocommit", False)]
)
def test_requires_independent_postgres_transaction(args, db, field, value):
    setattr(db, field, value)
    with pytest.raises(InvitationError):
        gate.charge_attempt(**args, schema="private")
    assert not db.calls


@pytest.mark.parametrize("schema", [None, "", "x;DROP TABLE a", "a.b", "A", "a" * 64])
def test_invalid_schema(schema):
    with pytest.raises(InvitationError):
        gate.attempt_schema_statements(schema)


def test_purge_bounded(args, db):
    for w in (300, 360, 420, 480, 540, 600):
        db.window = w
        gate.charge_attempt(**args, schema="private")
    assert gate.purge_old_attempts(schema="private", batch_size=2) == 2
    assert gate.purge_old_attempts(schema="private", batch_size=100) == 4
    assert {w for _, w in db.rows} == {480, 540, 600}


@pytest.mark.parametrize("batch", [0, -1, True, 10001, None])
def test_invalid_purge_batch(db, batch):
    with pytest.raises(InvitationError):
        gate.purge_old_attempts(schema="private", batch_size=batch)
