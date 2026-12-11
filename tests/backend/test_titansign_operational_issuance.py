"""Pure checks and isolated composition tests, not database qualification."""

import sys
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace as NS
from uuid import UUID, uuid4

import pytest

from apps.signatures.fields import SignatureField
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_issuance import (
    FrozenOperationalDocument,
    OperationalTarget,
    issue_operational_request,
    validate_frozen_document,
    validate_locked_document,
)
from apps.signatures.policies import SignaturePolicySnapshot, SignatureRoleRule

NOW = datetime(2026, 1, 1, tzinfo=UTC)
PDF = b"%PDF-1.7\nsynthetic test bytes\n%%EOF\n"
HASH = sha256(PDF).hexdigest()
ERROR = "signature_operational_target_invalid"


@dataclass(frozen=True)
class Participant:
    role: str
    signer_ref: str


# Explicit cases derived from the existing document registry. Shared templates
# may be used in either activity, but must still have exactly one dossier owner.
CASES = [
    ("titan.delivery_note.v1", "titan", "delivery_note", "outbound", True),
    ("hahitantsoa.delivery_note.v1", "hahitantsoa", "delivery_note", "outbound", True),
    ("shared.return_note.v1", "shared", "return_note", "return", True),
    ("shared.preparation_sheet.v1", "shared", "preparation_sheet", None, True),
    ("hahitantsoa.preparation_sheet.v1", "hahitantsoa", "preparation_sheet", None, True),
    ("titan.proforma.v1", "titan", "proforma", None, False),
    ("hahitantsoa.proforma.v1", "hahitantsoa", "proforma", None, False),
    ("titan.invoice.v1", "titan", "invoice", None, True),
    ("hahitantsoa.invoice.v1", "hahitantsoa", "invoice", None, True),
    ("titan.payment_receipt.v1", "titan", "payment_receipt", None, False),
    ("hahitantsoa.payment_receipt.v1", "hahitantsoa", "payment_receipt", None, False),
    ("shared.payment_refund_receipt.v1", "shared", "payment_refund_receipt", None, False),
    ("titan.breakage_repair_invoice.v1", "titan", "breakage_repair_invoice", None, False),
    (
        "hahitantsoa.breakage_repair_invoice.v1",
        "hahitantsoa",
        "breakage_repair_invoice",
        None,
        False,
    ),
    ("hahitantsoa.liability_release.v1", "hahitantsoa", "liability_release", None, False),
]


def make(key="titan.delivery_note.v1", activity=None):
    _, scope, kind, operation, current = next(c for c in CASES if c[0] == key)
    activity = activity or ("titan" if scope == "shared" else scope)
    t = OperationalTarget(
        uuid4(), activity, uuid4(), uuid4(), uuid4(), uuid4() if operation else None
    )
    owner = dict(
        reservation_draft_id=t.dossier_id if activity == "titan" else None,
        hahitantsoa_event_draft_id=t.dossier_id if activity == "hahitantsoa" else None,
    )
    d = NS(
        pk=t.dossier_id,
        customer_id=uuid4(),
        status="confirmed",
        is_deleted=False,
        contract_signed_at=NOW - timedelta(days=3),
        required_deposit_received_at=NOW - timedelta(days=2),
        confirmed_at=NOW - timedelta(days=1),
    )
    effective = uuid4()
    doc = NS(
        pk=t.document_id,
        customer_id=d.customer_id,
        **owner,
        template_key=key,
        business_scope=scope,
        document_type=kind,
        template_version="v1",
        template_validated_by_client=True,
        status="issued",
        voided_at=None,
        pdf_generated_at=NOW - timedelta(minutes=1),
        pdf_storage_path="private.pdf",
        pdf_content_checksum=HASH,
        valid_until=NOW + timedelta(hours=1) if kind == "proforma" else None,
        effective_contract_application_id=effective if current else None,
    )
    e = (
        NS(
            pk=t.event_id,
            **owner,
            document_instance_id=t.document_id,
            event_type="handover",
            operation=operation,
            status="completed",
            executed_at=NOW - timedelta(minutes=2),
            signature_required=True,
            signature_received=False,
            signature_status="pending",
            signature_exception_reason="",
            signed_document_file="",
            signed_document_hash="",
            signed_by_client_name="",
            signed_at=None,
            signed_by_id=None,
            contract_revision_application_id=None,
        )
        if operation
        else None
    )
    frozen = FrozenOperationalDocument(
        t,
        key,
        doc.effective_contract_application_id,
        HASH,
        PDF,
        "approved-policy",
        (Participant("operator", "employee-17"),),
        frozenset({"native"}),
    )
    return NS(t=t, d=d, doc=doc, e=e, effective=effective, frozen=frozen)


def check(x):
    return validate_locked_document(
        target=x.t, draft=x.d, document=x.doc, event=x.e, effective_id=x.effective, now=NOW
    )


def check_frozen(x, **kw):
    return validate_frozen_document(
        target=x.t,
        document=x.doc,
        effective_id=x.doc.effective_contract_application_id,
        frozen=x.frozen,
        **kw,
    )


@pytest.mark.parametrize("key,scope,kind,operation,current", CASES)
def test_exact_registry_route(key, scope, kind, operation, current):
    x = make(key)
    route = check(x)
    assert (route.activity, route.document_type, route.operation, route.current_contract) == (
        scope,
        kind,
        operation,
        current,
    )
    assert check_frozen(x) is x.frozen


@pytest.mark.parametrize("key", [c[0] for c in CASES if c[1] == "shared"])
def test_shared_route_for_hahitantsoa(key):
    assert check(make(key, "hahitantsoa")).activity == "shared"


@pytest.mark.parametrize(
    "key",
    [
        "titan.material_contract.v1",
        "titan.material_amendment.v1",
        "hahitantsoa.contract.v1",
        "hahitantsoa.contract_amendment.v1",
        "hahitantsoa.house_rules.v1",
        "shared.internal_release_note.v1",
        "shared.supplier_purchase_order.v1",
        "unknown",
    ],
)
def test_unsupported_routes(key):
    x = make()
    x.doc.template_key = key
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check(x)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", UUID(int=0)),
        ("dossier_id", uuid4()),
        ("document_id", uuid4()),
        ("revision_id", UUID(int=0)),
        ("activity", "shared"),
        ("event_id", uuid4()),
    ],
)
def test_target_mismatch(field, value):
    x = make()
    x.t = replace(x.t, **{field: value})
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check(x)


@pytest.mark.parametrize(
    "field,value",
    [
        ("business_scope", "hahitantsoa"),
        ("document_type", "invoice"),
        ("template_version", "v2"),
        ("template_validated_by_client", False),
        ("status", "prepared"),
        ("status", "voided"),
        ("voided_at", NOW),
        ("customer_id", uuid4()),
        ("reservation_draft_id", uuid4()),
        ("hahitantsoa_event_draft_id", uuid4()),
        ("pdf_generated_at", None),
        ("pdf_generated_at", NOW + timedelta(seconds=1)),
        ("pdf_storage_path", ""),
        ("pdf_content_checksum", "bad"),
        ("effective_contract_application_id", None),
        ("effective_contract_application_id", uuid4()),
        ("valid_until", NOW),
        ("valid_until", NOW.replace(tzinfo=None)),
    ],
)
def test_document_mismatch(field, value):
    x = make()
    setattr(x.doc, field, value)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check(x)


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "draft"),
        ("status", "cancelled"),
        ("is_deleted", True),
        ("contract_signed_at", None),
        ("required_deposit_received_at", None),
        ("confirmed_at", None),
    ],
)
def test_dossier_not_eligible(field, value):
    x = make()
    setattr(x.d, field, value)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check(x)


@pytest.mark.parametrize(
    "field,value",
    [
        ("document_instance_id", uuid4()),
        ("reservation_draft_id", uuid4()),
        ("hahitantsoa_event_draft_id", uuid4()),
        ("operation", "return"),
        ("event_type", "delivery"),
        ("status", "planned"),
        ("status", "cancelled"),
        ("executed_at", None),
        ("executed_at", NOW + timedelta(seconds=1)),
        ("signature_required", False),
        ("signature_received", True),
        ("signature_status", "exception"),
        ("signature_status", "received"),
        ("signature_exception_reason", "approved exception"),
        ("signed_document_file", "paper.pdf"),
        ("signed_document_hash", HASH),
        ("signed_by_client_name", "client"),
        ("signed_at", NOW),
        ("signed_by_id", 17),
        ("contract_revision_application_id", uuid4()),
    ],
)
def test_handover_mismatch_or_legacy_marker(field, value):
    x = make()
    setattr(x.e, field, value)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check(x)


def test_missing_event_and_old_revision_refused():
    x = make()
    x.e = None
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check(x)
    x = make()
    x.effective = uuid4()
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check(x)


def test_explicit_event_correction_matches_current_contract():
    x = make()
    x.e.contract_revision_application_id = x.effective
    assert check(x).operation == "outbound"


def test_proforma_requires_explicit_unexpired_deadline_but_can_be_draft():
    x = make("titan.proforma.v1")
    x.d.status = "draft"
    assert check(x).document_type == "proforma"
    x.doc.valid_until = None
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check(x)


def test_historical_receipt_keeps_own_provenance():
    x = make("titan.payment_receipt.v1")
    x.doc.effective_contract_application_id = uuid4()
    x.frozen = replace(x.frozen, effective_application_id=x.doc.effective_contract_application_id)
    assert check(x).document_type == "payment_receipt"
    assert check_frozen(x) is x.frozen


@pytest.mark.parametrize(
    "field,value",
    [
        ("template_key", "titan.invoice.v1"),
        ("effective_application_id", uuid4()),
        ("pdf_sha256", "0" * 64),
        ("pdf_bytes", PDF + b"x"),
        ("pdf_bytes", bytearray(PDF)),
        ("policy_key", ""),
        ("policy_key", "../x"),
        ("participants", ()),
        ("participants", []),
        ("available_methods", frozenset()),
        ("available_methods", frozenset({"unknown"})),
        ("available_methods", {"native"}),
    ],
)
def test_frozen_metadata_rejected(field, value):
    x = make()
    x.frozen = replace(x.frozen, **{field: value})
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check_frozen(x)


@pytest.mark.parametrize(
    "field", ["tenant_id", "dossier_id", "document_id", "revision_id", "event_id"]
)
def test_frozen_target_substitution(field):
    x = make()
    x.frozen = replace(x.frozen, target=replace(x.t, **{field: uuid4()}))
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check_frozen(x)


def test_matching_digest_not_pdf_and_size_limit(monkeypatch):
    x = make()
    x.doc.pdf_content_checksum = sha256(b"not pdf").hexdigest()
    x.frozen = replace(x.frozen, pdf_sha256=x.doc.pdf_content_checksum, pdf_bytes=b"not pdf")
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check_frozen(x)
    x = make()
    monkeypatch.setenv("TITANSIGN_MAX_PDF_BYTES", str(len(PDF)))
    assert check_frozen(x) is x.frozen
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        check_frozen(x, tenant_max_pdf_bytes=len(PDF) - 1)


def test_pdf_not_in_repr():
    assert "synthetic test bytes" not in repr(make().frozen)


@pytest.fixture
def composed(monkeypatch, request):
    """Actual issuer and policy functions, isolated simulated ORM and SQL writer."""
    args_case = getattr(request, "param", ("titan.delivery_note.v1", None))
    x = make(*args_case)
    owner = {
        (
            "reservation_draft_id" if x.t.activity == "titan" else "hahitantsoa_event_draft_id"
        ): x.t.dossier_id
    }
    history = []
    writes = []

    def install(name, **attrs):
        m = ModuleType(name)
        m.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, m)
        return m

    class User:
        pk = 17
        is_active = True
        is_authenticated = True
        _state = NS(adding=False, db="default")

    actor = User()
    caps = {"canSensitiveWrite": True, "canOperateLogistics": True}

    @contextmanager
    def atomic(*, using):
        assert using == "default"
        index = len(writes)
        history.append("begin")
        try:
            yield
        except BaseException:
            del writes[index:]
            history.append("rollback")
            raise
        else:
            history.append("commit")

    class Manager:
        def __init__(self, label, row):
            self.label = label
            self.row = row

        def select_for_update(self):
            history.append("lock:" + self.label)
            return self

        def get(self, **kwargs):
            assert all(getattr(self.row, k) == v for k, v in kwargs.items())
            return self.row

        def filter(self, **kwargs):
            if "pk" in kwargs:
                assert {k: v for k, v in kwargs.items() if k != "pk"} == owner
                self.lookup_pk = kwargs["pk"]
            else:
                assert kwargs == owner
            return self

        def exists(self):
            return self.lookup_pk in getattr(x, "historical_applications", set())

        def order_by(self, *args):
            assert args == ("-revision_number",)
            return self

        def first(self):
            return self.row

    install(
        "django.db",
        connections={"default": NS(vendor="postgresql"), "other": NS(vendor="postgresql")},
        transaction=NS(atomic=atomic),
    )
    settings = NS(TITANSIGN_SINGLE_TENANT_ID=str(x.t.tenant_id))
    install("django.conf", settings=settings)
    install("django.contrib.auth", get_user_model=lambda: User)
    clock = NS(now=lambda: NOW)
    install("django.utils", timezone=clock)
    install("apps.reservations.models", ReservationDraft=NS(objects=Manager("dossier", x.d)))
    install("apps.hahitantsoa.models", HahitantsoaEventDraft=NS(objects=Manager("dossier", x.d)))
    install(
        "apps.documents.models",
        DocumentInstance=NS(objects=Manager("document", x.doc)),
        ContractRevisionApplication=NS(objects=Manager("application", NS(pk=x.effective))),
    )
    install("apps.logistics.models", LogisticsEvent=NS(objects=Manager("event", x.e)))
    install("apps.identity.authorization", capabilities_for_persisted_actor=lambda **k: caps)
    guard = install("apps.documents.authorization", document_action_blocker=lambda *args: None)
    definition = NS(
        validated_by_client=True,
        business_scope=x.doc.business_scope,
        document_type=x.doc.document_type,
        version="v1",
    )
    install("apps.documents.registry", get_document_template_definition=lambda key: definition)
    request = NS(
        tenant_id=x.t.tenant_id,
        revision_id=x.t.revision_id,
        document_sha256=HASH,
        expires_at=NOW + timedelta(seconds=30),
    )

    def writer(**kwargs):
        assert kwargs["identities"] == x.frozen.participants
        assert kwargs["page_count"] == 2
        writes.append(("request", kwargs))
        return request

    install(
        "apps.signatures.request_issuance",
        ParticipantIdentity=Participant,
        issue_signature_request=writer,
    )

    def store(*args, **kwargs):
        writes.append(("policy", args, kwargs))

    storage = install("apps.signatures.policy_repository", store_request_policy=store)
    # Load the actual repository implementation rather than a mock of the issuer.
    corefile = Path(__file__).resolve().parents[2] / "backend/apps/signatures/erp_issuance.py"
    spec = spec_from_file_location("apps.signatures.erp_issuance", corefile)
    core = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, core)
    spec.loader.exec_module(core)
    snapshot = SignaturePolicySnapshot(
        "approved-policy",
        1,
        "consent-v1",
        30,
        (SignatureRoleRule("operator", frozenset({"native"})),),
        (SignatureField(1, 1, 1, 10, 10, "operator"),),
    )
    policies = {(x.t.tenant_id, x.t.activity, snapshot.policy_key): snapshot}

    def resolve(target, doc, app, using):
        locks = ["lock:dossier"] + (["lock:event"] if x.e else []) + ["lock:document"]
        assert history[-len(locks) :] == locks
        assert (
            target == x.t
            and doc is x.doc
            and app == x.doc.effective_contract_application_id
            and using == "default"
        )
        return x.frozen

    def parser(data):
        assert data == PDF
        return 2

    args = dict(
        actor=actor,
        target=x.t,
        policies=policies,
        approved_template_policies={x.doc.template_key: snapshot.policy_key},
        resolve_frozen_document=resolve,
        read_page_count=parser,
    )
    return NS(
        x=x,
        args=args,
        writes=writes,
        history=history,
        request=request,
        caps=caps,
        settings=settings,
        clock=clock,
        definition=definition,
        guard=guard,
        storage=storage,
        snapshot=snapshot,
    )


@pytest.mark.parametrize(
    "composed",
    [(c[0], None) for c in CASES] + [(c[0], "hahitantsoa") for c in CASES if c[1] == "shared"],
    indirect=True,
)
def test_real_core_composition(composed):
    c = composed
    assert issue_operational_request(**c.args) is c.request
    assert [w[0] for w in c.writes] == ["request", "policy"]
    assert c.writes[0][1]["document_sha256"] == HASH
    if c.x.e:
        assert c.x.e.signature_status == "pending" and c.x.e.signature_received is False
    expected = ["begin", "lock:dossier"] + (["lock:event"] if c.x.e else [])
    assert c.history == expected + ["lock:document", "begin", "commit", "commit"]


@pytest.mark.parametrize(
    "case",
    [
        "wrong_tenant",
        "unauthorized",
        "not_logistics",
        "wrong_policy",
        "no_policy",
        "invalid_actor",
        "unsaved_actor",
        "wrong_alias",
        "blocker",
        "unapproved_template",
        "fake_page_count",
        "expired_request",
        "wrong_request_revision",
        "wrong_request_digest",
        "wrong_request_tenant",
        "unavailable_method",
    ],
)
def test_composition_fails_closed(composed, case):
    c = composed
    if case == "wrong_tenant":
        c.settings.TITANSIGN_SINGLE_TENANT_ID = str(uuid4())
    elif case == "unauthorized":
        c.caps["canSensitiveWrite"] = False
    elif case == "not_logistics":
        c.caps["canOperateLogistics"] = False
    elif case == "wrong_policy":
        c.args["approved_template_policies"][c.x.doc.template_key] = "other"
    elif case == "no_policy":
        c.args["policies"] = {}
    elif case == "invalid_actor":
        c.args["actor"] = NS(pk=17)
    elif case == "unsaved_actor":
        c.args["actor"]._state.adding = True
    elif case == "wrong_alias":
        c.args["using"] = "other"
    elif case == "blocker":
        c.guard.document_action_blocker = lambda *args: "full_payment_required"
    elif case == "unapproved_template":
        c.definition.validated_by_client = False
    elif case == "fake_page_count":
        c.args["read_page_count"] = lambda data: True
    elif case == "expired_request":
        c.request.expires_at = NOW
    elif case == "wrong_request_revision":
        c.request.revision_id = uuid4()
    elif case == "wrong_request_digest":
        c.request.document_sha256 = "0" * 64
    elif case == "wrong_request_tenant":
        c.request.tenant_id = uuid4()
    elif case == "unavailable_method":
        c.x.frozen = replace(c.x.frozen, available_methods=frozenset({"connect"}))
    with pytest.raises(SignatureLifecycleError):
        issue_operational_request(**c.args)
    assert c.writes == []


def test_rollback_on_revocation_after_core_writes(composed):
    c = composed
    original = c.storage.store_request_policy

    def revoked(*args, **kwargs):
        original(*args, **kwargs)
        c.caps["canSensitiveWrite"] = False

    c.storage.store_request_policy = revoked
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        issue_operational_request(**c.args)
    assert c.writes == [] and c.history[-1] == "rollback"


def test_rollback_on_policy_writer_failure(composed):
    c = composed

    def failure(*args, **kwargs):
        raise RuntimeError("synthetic failure")

    c.storage.store_request_policy = failure
    with pytest.raises(RuntimeError):
        issue_operational_request(**c.args)
    assert c.writes == []


def test_rollback_when_document_expires_during_issue(composed):
    c = composed
    c.x.doc.valid_until = NOW + timedelta(seconds=20)
    with pytest.raises(SignatureLifecycleError, match=ERROR):
        issue_operational_request(**c.args)
    assert c.writes == []


@pytest.mark.parametrize("page_count", [1, 2])
def test_actual_pdf_page_count_and_policy_geometry(composed, page_count):
    from io import BytesIO

    pdf = pytest.importorskip("pypdf")
    writer = pdf.PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=595, height=842)
    output = BytesIO()
    writer.write(output)
    content = output.getvalue()
    c = composed
    digest = sha256(content).hexdigest()
    c.x.doc.pdf_content_checksum = digest
    c.x.frozen = replace(c.x.frozen, pdf_bytes=content, pdf_sha256=digest)
    c.request.document_sha256 = digest
    c.args["policies"][(c.x.t.tenant_id, c.x.t.activity, c.snapshot.policy_key)] = replace(
        c.snapshot, fields=(SignatureField(2, 1, 1, 10, 10, "operator"),)
    )

    def parse_exact_pdf(data):
        assert data == content
        return len(pdf.PdfReader(BytesIO(data), strict=True).pages)

    c.args["read_page_count"] = parse_exact_pdf
    if page_count == 1:
        from apps.signatures.fields import SignatureFieldError

        with pytest.raises(SignatureFieldError, match="outside document"):
            issue_operational_request(**c.args)
        assert c.writes == []
    else:
        assert issue_operational_request(**c.args) is c.request
        assert c.writes[0][1]["page_count"] == 2


@pytest.mark.parametrize("composed", [("titan.payment_receipt.v1", None)], indirect=True)
@pytest.mark.parametrize("belongs_to_dossier", [True, False])
def test_historical_receipt_contract_owner_is_checked(composed, belongs_to_dossier):
    c = composed
    previous = uuid4()
    c.x.doc.effective_contract_application_id = previous
    c.x.frozen = replace(c.x.frozen, effective_application_id=previous)
    c.x.historical_applications = {previous} if belongs_to_dossier else set()
    if belongs_to_dossier:
        assert issue_operational_request(**c.args) is c.request
    else:
        with pytest.raises(SignatureLifecycleError, match=ERROR):
            issue_operational_request(**c.args)
        assert c.writes == []
