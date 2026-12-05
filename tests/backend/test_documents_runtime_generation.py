import hashlib
import sys
from datetime import timedelta

import pytest
from django.core.files.storage import FileSystemStorage
from django.test import RequestFactory
from django.utils import timezone
from test_documents_document_instance_foundation import (
    _draft_with_line,
    _hahitantsoa_event_draft_with_line,
)

import apps.documents.runtime as runtime_module
from document_gate_fixtures import prepare_paid_dossier

from apps.documents.models import DocumentInstanceStatus
from apps.documents.runtime import (
    DocumentRuntimeGenerationError,
    calculate_document_html_checksum,
    generate_document_instance_html,
)
from apps.documents.services import (
    create_document_instance_from_hahitantsoa_event_draft,
    create_document_instance_from_reservation_draft,
)
from apps.hahitantsoa.models import HahitantsoaDurationOption, HahitantsoaEventDraft

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def isolated_document_storage(tmp_path, monkeypatch):
    """Redirect artifact writes to a pytest-managed temp directory.

    Monkeypatches both the ``default_storage`` name in the runtime module
    and in this test module so that both writes and reads hit the same
    isolated FileSystemStorage instance.
    """
    storage = FileSystemStorage(location=str(tmp_path))
    monkeypatch.setattr(runtime_module, "default_storage", storage)
    # Also patch the name imported into this test module so reads work.
    monkeypatch.setattr(sys.modules[__name__], "FileSystemStorage", FileSystemStorage)
    return storage


def test_generate_document_instance_html_success(isolated_document_storage) -> None:
    draft = _draft_with_line()
    instance = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.proforma.v1",
    )

    result = generate_document_instance_html(document_instance=instance)

    assert instance.status == DocumentInstanceStatus.GENERATED
    assert instance.content_checksum is not None
    assert instance.storage_path is not None
    assert not instance.storage_path.startswith("/") and ".." not in instance.storage_path
    assert instance.storage_path.endswith(".html")
    # Verify stored content matches generated HTML
    with isolated_document_storage.open(instance.storage_path, "rb") as f:
        stored_bytes = f.read()
    assert stored_bytes == result.html_content.encode("utf-8")
    assert instance.generated_content_size_bytes == len(stored_bytes)

    # Checksum/content integrity
    assert hashlib.sha256(stored_bytes).hexdigest() == instance.content_checksum

    assert result.document_instance == instance
    assert result.content_checksum == instance.content_checksum
    assert len(result.content_checksum) == 64

    assert "Client documents" in result.html_content
    assert draft.public_reference in result.html_content
    assert "Description inventory" in result.html_content
    assert "2 x" in result.html_content


@pytest.mark.parametrize("option", ["day", "night_1", "night_2"])
def test_invoice_period_snapshot_survives_event_changes(option):
    draft = _hahitantsoa_event_draft_with_line()
    draft.duration_option = option
    draft.save(update_fields=["duration_option"])
    prepare_paid_dossier(draft)
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft, template_key="hahitantsoa.invoice.v1"
    )
    original = instance.event_period_snapshot.copy()
    draft.start_at += timedelta(days=5)
    draft.end_at += timedelta(days=5)
    draft.save(update_fields=["start_at", "end_at"])
    result = generate_document_instance_html(document_instance=instance)
    instance.refresh_from_db()
    assert instance.event_period_snapshot == original
    expected = timezone.localtime(timezone.datetime.fromisoformat(original["start_at"]))
    assert expected.strftime("%d/%m/%Y") in result.html_content
    assert original["duration_label"] in result.html_content


def test_unrendered_legacy_invoice_captures_period_only_on_first_generation():
    draft = _hahitantsoa_event_draft_with_line()
    prepare_paid_dossier(draft)
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft, template_key="hahitantsoa.invoice.v1"
    )
    instance.event_period_snapshot = None
    instance.save(update_fields=["event_period_snapshot"])
    generate_document_instance_html(document_instance=instance)
    instance.refresh_from_db()
    original = instance.event_period_snapshot.copy()
    draft.start_at += timedelta(days=5)
    draft.end_at += timedelta(days=5)
    draft.save(update_fields=["start_at", "end_at"])
    generate_document_instance_html(document_instance=instance, force=True)
    instance.refresh_from_db()
    assert instance.event_period_snapshot == original


def test_rendered_legacy_invoice_does_not_fabricate_historical_period():
    draft = _hahitantsoa_event_draft_with_line()
    prepare_paid_dossier(draft)
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft, template_key="hahitantsoa.invoice.v1"
    )
    generate_document_instance_html(document_instance=instance)
    instance.event_period_snapshot = None
    instance.save(update_fields=["event_period_snapshot"])
    original_checksum = instance.content_checksum
    with pytest.raises(DocumentRuntimeGenerationError):
        generate_document_instance_html(document_instance=instance)
    instance.refresh_from_db()
    assert instance.content_checksum == original_checksum
    assert instance.event_period_snapshot is None
    result = generate_document_instance_html(document_instance=instance, force=True)
    assert "document ancien sans instantané" in result.html_content
    instance.refresh_from_db()
    assert instance.event_period_snapshot is None


@pytest.mark.parametrize(
    "snapshot",
    [[], {}, {"start_at": "bad", "end_at": "bad", "duration_label": "Jour"}],
)
def test_malformed_invoice_period_returns_controlled_generation_error(snapshot):
    draft = _hahitantsoa_event_draft_with_line()
    prepare_paid_dossier(draft)
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft, template_key="hahitantsoa.invoice.v1"
    )
    instance.event_period_snapshot = snapshot
    instance.save(update_fields=["event_period_snapshot"])
    with pytest.raises(DocumentRuntimeGenerationError) as caught:
        generate_document_instance_html(document_instance=instance)
    assert caught.value.code == "invalid_event_period_snapshot"


def test_generate_document_instance_html_determinism() -> None:
    draft = _draft_with_line()
    instance1 = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.proforma.v1",
    )
    instance2 = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.proforma.v1",
    )

    result1 = generate_document_instance_html(document_instance=instance1)
    result2 = generate_document_instance_html(document_instance=instance2)

    assert result1.content_checksum == result2.content_checksum
    assert result1.html_content == result2.html_content
    assert instance1.generated_content_size_bytes == instance2.generated_content_size_bytes


def test_generate_material_contract_document_instance_html_success(
    isolated_document_storage,
) -> None:
    draft = _draft_with_line()
    instance = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.material_contract.v1",
    )

    result = generate_document_instance_html(document_instance=instance)

    assert instance.status == DocumentInstanceStatus.GENERATED
    assert "Contrat materiel Titan" in result.html_content
    assert "Contract generated from reservation-linked backend truth." in result.html_content
    assert draft.public_reference in result.html_content
    with isolated_document_storage.open(instance.storage_path, "rb") as f:
        assert f.read() == result.html_content.encode("utf-8")


def test_generate_hahitantsoa_contract_document_instance_html_success(
    isolated_document_storage,
) -> None:
    draft = _hahitantsoa_event_draft_with_line()
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract.v1",
    )

    result = generate_document_instance_html(document_instance=instance)

    assert instance.status == DocumentInstanceStatus.GENERATED
    assert "Contrat Hahitantsoa" in result.html_content
    assert draft.public_reference in result.html_content
    assert draft.event_name in result.html_content
    assert "Autre" in result.html_content
    assert "<li>Prix de casse</li>" in result.html_content
    assert "<li>Proforma</li>" not in result.html_content
    removed_note = (
        "Cette liste est consultée par le prestataire et le client"
        " lors de la passation d’entrée et de sortie."
    )
    assert removed_note not in result.html_content
    with isolated_document_storage.open(instance.storage_path, "rb") as f:
        assert f.read() == result.html_content.encode("utf-8")


def test_hahitantsoa_contract_uses_duration_and_prior_night_occupancy(
    isolated_document_storage,
) -> None:
    draft = _hahitantsoa_event_draft_with_line()
    event_start = timezone.localtime(draft.start_at).replace(hour=10, minute=0)
    draft.start_at = event_start
    draft.end_at = event_start.replace(hour=23, minute=59)
    draft.venue_name = "Grande salle Hahitantsoa"
    draft.duration_option = HahitantsoaDurationOption.NIGHT_2
    draft.save()
    HahitantsoaEventDraft.objects.create(
        customer=draft.customer,
        event_name="Réception de la veille",
        start_at=event_start - timedelta(days=1),
        end_at=event_start - timedelta(hours=7),
        venue_name=draft.venue_name,
        duration_option=HahitantsoaDurationOption.NIGHT_2,
        status="confirmed",
    )
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract.v1",
    )

    result = generate_document_instance_html(document_instance=instance)

    assert (
        "Les intervenants du client peuvent accéder aux locaux à le jour-J à 07 heures."
        in result.html_content
    )
    assert (
        "Utilisation de nuit Option 2 (Arrêt de fête 00:00 / Sortie J+1 à 03:30)"
        in result.html_content
    )


def test_generate_hahitantsoa_checking_passation_html_success() -> None:
    draft = _hahitantsoa_event_draft_with_line()
    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.preparation_sheet.v1",
    )

    result = generate_document_instance_html(document_instance=instance)

    assert "Checking de passation" in result.html_content
    assert draft.public_reference in result.html_content
    assert draft.lines.get().inventory_item.name in result.html_content
    assert "Aucun prix" not in result.html_content


def test_hahitantsoa_contract_contains_customer_identity_snapshot(
    isolated_document_storage,
) -> None:
    draft = _hahitantsoa_event_draft_with_line()
    draft.customer.address = "Lot 12 Tana"
    draft.customer.id_type = "CIN"
    draft.customer.id_number = "101010101010"
    draft.customer.id_issue_place = "Antananarivo"
    draft.customer.nif = "NIF-IND-001"
    draft.customer.stat = "STAT-IND-002"
    draft.customer.rcs = "RCS-IND-003"
    draft.customer.save(
        update_fields=[
            "address",
            "id_type",
            "id_number",
            "id_issue_place",
            "nif",
            "stat",
            "rcs",
        ]
    )

    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract.v1",
    )
    result = generate_document_instance_html(document_instance=instance)

    assert "Lot 12 Tana" in result.html_content
    assert "101010101010" in result.html_content
    assert "Antananarivo" in result.html_content
    assert "NIF-IND-001" in result.html_content
    assert "STAT-IND-002" in result.html_content
    assert "RCS-IND-003" in result.html_content


def test_titan_contract_contains_customer_company_identity_snapshot() -> None:
    draft = _draft_with_line()
    draft.customer.nif = "NIF-TITAN-001"
    draft.customer.stat = "STAT-TITAN-002"
    draft.customer.rcs = "RCS-TITAN-003"
    draft.customer.save(update_fields=["nif", "stat", "rcs"])

    instance = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.material_contract.v1",
    )
    result = generate_document_instance_html(document_instance=instance)

    assert "NIF-TITAN-001" in result.html_content
    assert "STAT-TITAN-002" in result.html_content
    assert "RCS-TITAN-003" in result.html_content


def test_generate_document_instance_html_invalid_status() -> None:
    draft = _draft_with_line()
    instance = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.proforma.v1",
    )
    instance.status = DocumentInstanceStatus.GENERATED
    instance.content_checksum = "a" * 64
    instance.save(update_fields=["status", "content_checksum"])

    with pytest.raises(DocumentRuntimeGenerationError) as exc_info:
        generate_document_instance_html(document_instance=instance)

    assert exc_info.value.code == "invalid_document_status_for_generation"
    # Ensure no storage path was set
    assert instance.storage_path is None


def test_generate_document_instance_html_no_reservation_mutation() -> None:
    draft = _draft_with_line()
    before_updated_at = draft.updated_at
    instance = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.proforma.v1",
    )

    generate_document_instance_html(document_instance=instance)

    draft.refresh_from_db()
    assert draft.updated_at == before_updated_at


def test_titan_document_uses_customer_snapshot_after_customer_changes() -> None:
    draft = _draft_with_line()
    draft.customer.address = "Adresse au moment de la commande"
    draft.customer.save(update_fields=["address"])
    instance = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.material_contract.v1",
    )

    draft.customer.address = "Adresse modifiée ensuite"
    draft.customer.save(update_fields=["address"])
    result = generate_document_instance_html(document_instance=instance)

    assert "Adresse au moment de la commande" in result.html_content
    assert "Adresse modifiée ensuite" not in result.html_content


def test_calculate_document_html_checksum_returns_sha256_hex_digest() -> None:
    html = "<html><body>Test</body></html>"
    checksum = calculate_document_html_checksum(html)
    assert len(checksum) == 64
    assert calculate_document_html_checksum(html) == checksum
    assert checksum == hashlib.sha256(html.encode("utf-8")).hexdigest()


def test_generate_document_instance_html_empty_content(monkeypatch) -> None:
    draft = _draft_with_line()
    instance = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.proforma.v1",
    )
    # Monkeypatch render_to_string to return empty content
    monkeypatch.setattr("apps.documents.runtime.render_to_string", lambda *args, **kwargs: "")
    with pytest.raises(DocumentRuntimeGenerationError) as exc_info:
        generate_document_instance_html(document_instance=instance)
    assert exc_info.value.code == "empty_generated_html_content"


def test_generate_document_instance_html_invalid_checksum_length(monkeypatch) -> None:
    draft = _draft_with_line()
    instance = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.proforma.v1",
    )
    # Monkeypatch calculate_document_html_checksum to return short checksum
    monkeypatch.setattr(
        "apps.documents.runtime.calculate_document_html_checksum", lambda *args: "short"
    )
    with pytest.raises(DocumentRuntimeGenerationError) as exc_info:
        generate_document_instance_html(document_instance=instance)
    assert exc_info.value.code == "invalid_calculated_checksum"


def test_generate_document_instance_html_unsafe_storage_path(monkeypatch) -> None:
    draft = _draft_with_line()
    instance = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.proforma.v1",
    )
    # Monkeypatch store_document_html_artifact to return unsafe path
    monkeypatch.setattr(
        "apps.documents.runtime.store_document_html_artifact", lambda *args: "../unsafe.html"
    )
    with pytest.raises(DocumentRuntimeGenerationError) as exc_info:
        generate_document_instance_html(document_instance=instance)
    assert exc_info.value.code == "unsafe_storage_path"


def test_hahitantsoa_contract_renders_french_event_type_and_parties(
    isolated_document_storage,
) -> None:
    draft = _hahitantsoa_event_draft_with_line()
    draft.event_type = "wedding"
    draft.event_name = "Jean & Jeanne"
    draft.save()

    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract.v1",
    )
    result = generate_document_instance_html(document_instance=instance)
    assert (
        "Pour le Mariage de : Jean &amp; Jeanne" in result.html_content
        or "Pour le Mariage de : Jean & Jeanne" in result.html_content
    )

    # Fallback to customer name if event_name is empty or identical to event_type
    draft.event_name = "Mariage"
    draft.save()
    instance2 = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract.v1",
    )
    result2 = generate_document_instance_html(document_instance=instance2)
    assert f"Pour le Mariage de : {draft.customer.display_name}" in result2.html_content


def test_proforma_reference_preserves_prefix_and_does_not_truncate_to_h_pf(
    isolated_document_storage,
) -> None:
    draft = _hahitantsoa_event_draft_with_line()
    draft.public_reference = "H-001/2026"
    draft.save()

    instance = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract.v1",
    )
    result = generate_document_instance_html(document_instance=instance)
    assert "N° Proforma : H-001/2026-PF" in result.html_content
    assert "H-PF" not in result.html_content


def test_titan_contract_renders_destination_notes(isolated_document_storage) -> None:
    draft = _draft_with_line()
    draft.notes = "Réception privée au Domaine des Fleurs"
    draft.save()

    instance = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.material_contract.v1",
    )
    result = generate_document_instance_html(document_instance=instance)
    assert "Destination / Précision :" in result.html_content
    assert "Réception privée au Domaine des Fleurs" in result.html_content


def test_hahitantsoa_draft_serializer_update_cascades_public_reference_to_documents(
    django_user_model,
) -> None:
    from apps.hahitantsoa.serializers import HahitantsoaEventDraftSerializer

    actor = django_user_model.objects.create_user(username="cascade-actor", password="password")
    draft = _hahitantsoa_event_draft_with_line()
    draft.public_reference = "H-INIT/2026"
    draft.updated_by = actor
    draft.save()

    doc = create_document_instance_from_hahitantsoa_event_draft(
        event_draft=draft,
        template_key="hahitantsoa.contract.v1",
    )
    assert doc.reservation_public_reference == "H-INIT/2026"
    assert doc.document_reference == "H-INIT/2026-CT"

    factory = RequestFactory()
    request = factory.patch("/")
    request.user = actor

    serializer = HahitantsoaEventDraftSerializer(
        instance=draft,
        data={"public_reference": "H-NEW42/2026"},
        partial=True,
        context={"request": request},
    )
    serializer.is_valid(raise_exception=True)
    serializer.save()

    doc.refresh_from_db()
    assert doc.reservation_public_reference == "H-NEW42/2026"
    assert doc.document_reference == "H-NEW42/2026-CT"


def test_titan_draft_serializer_update_cascades_public_reference_to_documents(
    django_user_model,
) -> None:
    from apps.reservations.serializers import ReservationDraftSerializer

    actor = django_user_model.objects.create_user(username="titan-actor", password="password")
    draft = _draft_with_line()
    draft.public_reference = "001/2026"
    draft.updated_by = actor
    draft.save()

    doc = create_document_instance_from_reservation_draft(
        reservation_draft=draft,
        template_key="titan.material_contract.v1",
    )
    assert doc.reservation_public_reference == "001/2026"
    assert doc.document_reference == "001/2026-CT"

    factory = RequestFactory()
    request = factory.patch("/")
    request.user = actor

    serializer = ReservationDraftSerializer(
        instance=draft,
        data={"public_reference": "042/2026"},
        partial=True,
        context={"request": request},
    )
    serializer.is_valid(raise_exception=True)
    serializer.save()

    doc.refresh_from_db()
    assert doc.reservation_public_reference == "042/2026"
    assert doc.document_reference == "042/2026-CT"
