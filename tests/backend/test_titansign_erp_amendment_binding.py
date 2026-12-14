from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from apps.signatures.lifecycle import SignatureLifecycleError


@pytest.mark.parametrize("activity", ["titan", "hahitantsoa"])
@pytest.mark.parametrize(
    ("case", "error_code"),
    [
        ("valid", None),
        ("scan", "signature_amendment_review_required"),
        ("unsigned", "signature_operational_target_invalid"),
        ("document", "signature_operational_target_invalid"),
        ("proposal", "signature_amendment_proposal_required"),
    ],
)
def test_amendment_projection_requires_exact_approved_scan(
    monkeypatch, activity, case, error_code, settings
):
    if not any(
        a == "apps.signatures" or a.startswith("apps.signatures.") for a in settings.INSTALLED_APPS
    ):
        settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, "apps.signatures"]
    from apps.signatures import erp_sync_adapter

    draft = SimpleNamespace(pk=uuid4())
    document = SimpleNamespace(pk=uuid4())
    actor = object()
    proposal_id, review_id, event_id = uuid4(), uuid4(), uuid4()
    receipt = SimpleNamespace(
        activity=activity,
        original_pdf_sha256="0" * 64,
        signed_pdf_sha256="1" * 64,
        outbox_event_id=event_id,
    )
    target = Mock(
        return_value={
            "revision": 2,
            "document_id": str(uuid4() if case == "document" else document.pk),
            "unsigned_pdf_sha256": "2" * 64 if case == "unsigned" else receipt.original_pdf_sha256,
        }
    )
    reviews = Mock()
    review_manager = Mock()
    review_manager.using.return_value.filter.return_value = reviews
    reviews.filter.return_value = reviews
    reviews.order_by.return_value.first.return_value = (
        SimpleNamespace(pk=review_id) if case != "scan" else None
    )
    apply = Mock()
    modules = {
        f"apps.documents.contract_{activity}_amendment": SimpleNamespace(
            **{f"apply_{activity}_approved_amendment": apply}
        ),
        "apps.documents.models": SimpleNamespace(
            ContractScanReview=SimpleNamespace(objects=review_manager)
        ),
        "apps.documents.contract_revision_binding": SimpleNamespace(
            get_bound_signature_target=target
        ),
    }
    monkeypatch.setattr(erp_sync_adapter, "import_module", modules.__getitem__)
    kwargs = {
        "draft": draft,
        "document": document,
        "receipt": receipt,
        "actor": actor,
        "using": "default",
        "amendment_context": {"proposal_id": proposal_id, "review_id": review_id},
    }

    if case == "proposal":
        kwargs["amendment_context"] = {}

    if error_code is None:
        erp_sync_adapter._default_erp_sync_amendment_service(**kwargs)
        apply.assert_called_once_with(
            dossier_id=draft.pk,
            proposal_id=proposal_id,
            review_id=review_id,
            operation_id=str(event_id),
            actor=actor,
        )
    else:
        with pytest.raises(SignatureLifecycleError) as error:
            erp_sync_adapter._default_erp_sync_amendment_service(**kwargs)
        assert error.value.code == error_code
        apply.assert_not_called()

    if case == "proposal":
        target.assert_not_called()
        review_manager.using.assert_not_called()
        return

    target.assert_called_once_with(
        scope=activity, dossier_id=draft.pk, proposal_id=proposal_id, actor=actor
    )
    if case in {"unsigned", "document"}:
        review_manager.using.assert_not_called()
        return

    review_manager.using.return_value.filter.assert_called_once_with(
        proposal_id=proposal_id, approved=True, scan_sha256=receipt.signed_pdf_sha256
    )
    reviews.filter.assert_called_once_with(pk=review_id)
    reviews.order_by.assert_called_once_with("-reviewed_at", "pk")
