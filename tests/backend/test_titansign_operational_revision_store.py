"""Isolated repository composition; SQL execution is simulated except opt-in PG test."""

import sys
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from types import ModuleType, SimpleNamespace
from uuid import uuid4

import pytest
from test_titansign_operational_issuance import HASH, PDF, make

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_revision_store import (
    OperationalRevision,
    OperationalSigningInputs,
    issue_persisted_operational_request,
    load_operational_revision,
    read_source_pdf,
    revision_schema_statements,
    store_operational_revision,
)

ERROR = "signature_operational_revision_invalid"


def set_path(document, full=False):
    digest = document.pdf_content_checksum
    document.pdf_storage_path = f"documents/{document.pk}/{digest if full else digest[:12]}.pdf"


@pytest.mark.parametrize("full", [True, False])
def test_read_exact_canonical_source(full, tmp_path):
    d = make().doc
    set_path(d, full)
    file = tmp_path / "original.pdf"
    file.write_bytes(PDF)
    opened = []

    def open_private(key):
        opened.append(key)
        return file.open("rb")

    assert read_source_pdf(document=d, open_private=open_private) == PDF
    assert opened == [d.pdf_storage_path]


@pytest.mark.parametrize(
    "path",
    [
        "../secret.pdf",
        "/tmp/file.pdf",
        "http://example.test/x",
        "documents/elsewhere/file.pdf",
        "",
        None,
    ],
)
def test_bad_path_refused_before_open(path):
    d = make().doc
    d.pdf_storage_path = path
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        read_source_pdf(document=d, open_private=lambda _: pytest.fail("storage opened"))


@pytest.mark.parametrize(
    "data", [b"", PDF[:-1], PDF + b"x", PDF.replace(b"synthetic", b"modified!"), b"not a pdf"]
)
def test_source_corruption(data):
    d = make().doc
    set_path(d)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        read_source_pdf(document=d, open_private=lambda _: BytesIO(data))


def test_matching_digest_does_not_accept_non_pdf():
    d = make().doc
    d.pdf_content_checksum = sha256(b"bad").hexdigest()
    set_path(d)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        read_source_pdf(document=d, open_private=lambda _: BytesIO(b"bad"))


@pytest.mark.parametrize("limit,accepted", [(len(PDF), True), (len(PDF) - 1, False)])
def test_bounded_storage_reads(limit, accepted):
    d = make().doc
    set_path(d)
    reads = []

    class Stream(BytesIO):
        def read(self, size):
            reads.append(size)
            return super().read(size)

    if accepted:
        assert (
            read_source_pdf(
                document=d, open_private=lambda _: Stream(PDF), tenant_max_pdf_bytes=limit
            )
            == PDF
        )
    else:
        with pytest.raises(SignatureLifecycleError, match=ERROR):
            read_source_pdf(
                document=d, open_private=lambda _: Stream(PDF), tenant_max_pdf_bytes=limit
            )
    assert all(0 < n <= min(limit + 1, 65536) for n in reads)


def test_bad_stream_and_missing_object():
    d = make().doc
    set_path(d)

    class Bad(BytesIO):
        def read(self, size):
            return b"x" * (size + 1)

    def missing(key):
        raise FileNotFoundError("private path")

    for opener in (missing, lambda _: Bad()):
        with pytest.raises(SignatureLifecycleError, match=ERROR):
            read_source_pdf(document=d, open_private=opener)


@pytest.mark.parametrize(
    "schema", ["public", "information_schema", "pg_temp", "a.b", 'x";DROP', "UPPER", "", None]
)
def test_schema_rejection(schema):
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        revision_schema_statements(schema)


def test_ddl_guard_contract():
    ddl = "\n".join(revision_schema_statements("titansign"))
    assert '"titansign"."titansign_operational_revision"' in ddl
    assert "UNIQUE (tenant_id, document_id, pdf_sha256)" in ddl
    assert "pg_catalog.sha256(pdf_bytes)" in ddl
    assert "BEFORE UPDATE OR DELETE OR TRUNCATE" in ddl
    assert "ENABLE ALWAYS TRIGGER" in ddl


@pytest.fixture
def durable(composed, monkeypatch):
    """Real prior issuer, real new resolver; fake cursor and transaction storage."""
    c = composed
    db = sys.modules["django.db"].connections["default"]
    db.in_atomic_block = True
    c.settings.TITANSIGN_SCHEMA = "titansign"
    c.settings.TITANSIGN_OPERATIONAL_FREEZE_ENABLED = True
    set_path(c.x.doc)
    opened = []
    queries = []

    def rows():
        return [w[1] for w in c.writes if w[0] == "revision"]

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params):
            assert '"titansign"."titansign_operational_revision"' in sql
            queries.append(sql)
            self.result = None
            if sql.startswith("INSERT"):
                row = tuple(params)
                if not any(
                    r[0] == row[0] or (r[1], r[4], r[8]) == (row[1], row[4], row[8]) for r in rows()
                ):
                    c.writes.append(("revision", row))
                return
            if "AND document_id = %s AND pdf_sha256 = %s" in sql:
                row = next((r for r in rows() if (r[1], r[4], r[8]) == tuple(params)), None)
            else:
                assert "tenant_id = %s AND revision_id = %s" in sql
                row = next((r for r in rows() if r[1] == params[0] and r[0] == params[1]), None)
            if row is not None:
                if sql.startswith("SELECT pdf_bytes"):
                    if row[9] == params[2] == params[3] == len(row[10]):
                        self.result = (row[10],)
                else:
                    self.result = row[:10]

        def fetchone(self):
            return self.result

    db.cursor = Cursor

    def open_pdf(key, mode):
        assert mode == "rb" and key == c.x.doc.pdf_storage_path
        opened.append(key)
        return BytesIO(PDF)

    storage = ModuleType("django.core.files.storage")
    storage.default_storage = SimpleNamespace(open=open_pdf)
    monkeypatch.setitem(sys.modules, storage.__name__, storage)
    args = dict(c.args)
    del args["resolve_frozen_document"]
    args["resolve_signing_inputs"] = lambda *a: OperationalSigningInputs(
        c.x.frozen.policy_key, c.x.frozen.participants, c.x.frozen.available_methods
    )
    revision = OperationalRevision(
        c.x.t, c.x.doc.template_key, c.x.doc.effective_contract_application_id, HASH, PDF
    )
    return SimpleNamespace(c=c, db=db, args=args, revision=revision, opened=opened, queries=queries)


def load(durable, **changes):
    r = durable.revision
    args = dict(
        target=r.target,
        template_key=r.template_key,
        application_id=r.application_id,
        digest=r.pdf_sha256,
    )
    args.update(changes)
    return load_operational_revision(**args)


def test_freeze_and_real_issuer(durable):
    d = durable
    assert issue_persisted_operational_request(**d.args) is d.c.request
    assert [r[0] for r in d.c.writes] == ["revision", "request", "policy"]
    assert load(d) == d.revision
    assert len(d.opened) == 1


def test_reuses_same_snapshot_without_erp_storage(durable):
    d = durable
    store_operational_revision(d.revision)
    assert issue_persisted_operational_request(**d.args) is d.c.request
    assert d.opened == []
    assert [r[0] for r in d.c.writes] == ["revision", "request", "policy"]


def test_idempotent_exact_insert(durable):
    d = durable
    assert store_operational_revision(d.revision) == d.revision
    assert store_operational_revision(d.revision) == d.revision
    assert len(d.c.writes) == 1


@pytest.mark.parametrize("field", ["dossier_id", "document_id", "event_id"])
def test_load_mismatch(durable, field):
    d = durable
    store_operational_revision(d.revision)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        load(d, target=replace(d.revision.target, **{field: uuid4()}))


def test_cross_tenant_read_refused(durable):
    d = durable
    store_operational_revision(d.revision)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        load(d, target=replace(d.revision.target, tenant_id=uuid4()))


@pytest.mark.parametrize(
    "change",
    [
        "new_revision_same_pdf",
        "new_pdf_same_revision",
        "other_tenant_same_revision",
        "wrong_application",
    ],
)
def test_conflicting_insert_refused(durable, change):
    d = durable
    r = store_operational_revision(d.revision)
    if change == "new_revision_same_pdf":
        other = replace(r, target=replace(r.target, revision_id=uuid4()))
    elif change == "new_pdf_same_revision":
        data = PDF.replace(b"synthetic", b"different")
        other = replace(r, pdf_bytes=data, pdf_sha256=sha256(data).hexdigest())
    elif change == "other_tenant_same_revision":
        other = replace(r, target=replace(r.target, tenant_id=uuid4()))
    else:
        other = replace(r, application_id=uuid4())
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        store_operational_revision(other)
    assert load(d) == r and len(d.c.writes) == 1


@pytest.mark.parametrize("change", ["size", "digest", "content"])
def test_corruption_readback_refused(durable, change):
    d = durable
    store_operational_revision(d.revision)
    row = list(d.c.writes[0][1])
    if change == "size":
        row[9] += 1
    elif change == "digest":
        row[8] = "0" * 64
    else:
        row[10] = PDF.replace(b"synthetic", b"different")
    d.c.writes[0] = ("revision", tuple(row))
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        load(d)


def test_limit_checked_before_blob_fetch(durable):
    d = durable
    store_operational_revision(d.revision)
    d.queries.clear()
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        load(d, tenant_max_pdf_bytes=len(PDF) - 1)
    assert len(d.queries) == 1 and not d.queries[0].startswith("SELECT pdf_bytes")


@pytest.mark.parametrize(
    "case", ["disabled", "no_transaction", "invalid_schema", "not_postgres", "wrong_alias"]
)
def test_repository_disabled_or_wrong_context(durable, case):
    d = durable
    args = {}
    if case == "disabled":
        d.c.settings.TITANSIGN_OPERATIONAL_FREEZE_ENABLED = False
    elif case == "no_transaction":
        d.db.in_atomic_block = False
    elif case == "invalid_schema":
        d.c.settings.TITANSIGN_SCHEMA = "public"
    elif case == "not_postgres":
        d.db.vendor = "sqlite"
    else:
        args["using"] = "other"
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        store_operational_revision(d.revision, **args)
    assert not d.queries


@pytest.mark.parametrize(
    "case",
    [
        "policy",
        "permission",
        "page_count",
        "policy_writer",
        "invalid_inputs",
        "exception",
        "wrong_tenant",
    ],
)
def test_no_orphan_on_issuance_failure(durable, case):
    d = durable
    if case == "policy":
        d.args["policies"] = {}
    elif case == "permission":
        d.c.caps["canSensitiveWrite"] = False
    elif case == "page_count":
        d.args["read_page_count"] = lambda data: 0
    elif case == "policy_writer":

        def fail(*a, **k):
            raise RuntimeError("writer failure")

        d.c.storage.store_request_policy = fail
    elif case == "invalid_inputs":
        d.args["resolve_signing_inputs"] = lambda *a: None
    elif case == "exception":
        d.c.x.e.signature_status = "exception"
    else:
        d.c.settings.TITANSIGN_SINGLE_TENANT_ID = str(uuid4())
    with pytest.raises((SignatureLifecycleError, RuntimeError)):
        issue_persisted_operational_request(**d.args)
    assert d.c.writes == []
    if case in {"permission", "exception", "wrong_tenant"}:
        assert d.opened == []


def test_fresh_server_uuid_reuses_existing_revision(durable):
    d = durable
    store_operational_revision(d.revision)
    d.args["target"] = replace(d.revision.target, revision_id=uuid4())
    assert issue_persisted_operational_request(**d.args) is d.c.request
    assert d.c.request.revision_id == d.revision.target.revision_id
    assert d.opened == []
    assert d.c.writes[1][1]["revision_id"] == d.revision.target.revision_id


def test_existing_revision_with_conflicting_event_not_reused(durable):
    d = durable
    store_operational_revision(
        replace(d.revision, target=replace(d.revision.target, event_id=uuid4()))
    )
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        issue_persisted_operational_request(**d.args)
    assert len(d.c.writes) == 1 and d.opened == []


def test_cannot_insert_new_tenant_even_with_new_revision(durable):
    d = durable
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        store_operational_revision(
            replace(
                d.revision,
                target=replace(d.revision.target, tenant_id=uuid4(), revision_id=uuid4()),
            )
        )
    assert not d.c.writes and not d.queries


def test_new_pdf_can_have_new_revision_without_rewriting_previous(durable):
    d = durable
    first = store_operational_revision(d.revision)
    data = PDF.replace(b"synthetic", b"different")
    second = replace(
        first,
        target=replace(first.target, revision_id=uuid4()),
        pdf_sha256=sha256(data).hexdigest(),
        pdf_bytes=data,
    )
    assert store_operational_revision(second) == second
    assert load(d) == first and len(d.c.writes) == 2


def test_actual_large_source_above_old_16_mib_limit(tmp_path, monkeypatch):
    monkeypatch.delenv("TITANSIGN_MAX_PDF_BYTES", raising=False)
    data = b"%PDF-1.7\n" + b"x" * (17 * 1024 * 1024) + b"\n%%EOF\n"
    doc = make().doc
    doc.pdf_content_checksum = sha256(data).hexdigest()
    set_path(doc)
    path = tmp_path / "large.pdf"
    path.write_bytes(data)
    assert read_source_pdf(document=doc, open_private=lambda _: path.open("rb")) == data
