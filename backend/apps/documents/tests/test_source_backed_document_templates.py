import pytest
from django.template.loader import render_to_string

from apps.documents.registry import (
    get_document_template_definition,
    list_document_template_definitions,
)
from apps.documents.runtime import format_ariary_amount_in_words
from apps.documents.views import (
    _build_mock_preview_context,
    _build_preview_bank,
    _resolve_preview_template_path,
)

SOURCE_BACKED_DOCUMENTS = (
    ("hahitantsoa.payment_receipt.v1", "80mm", "Reçu de paiement"),
    ("titan.payment_receipt.v1", "80mm", "Reçu de paiement"),
    ("hahitantsoa.liability_release.v1", "A4", "DECHARGE DE RESPONSABILITE"),
    ("hahitantsoa.delivery_note.v1", "A4", "BON DE LIVRAISON"),
    ("hahitantsoa.invoice.v1", "A4", "FACTURE"),
    ("titan.delivery_note.v1", "A4", "BON DE LIVRAISON"),
    ("titan.invoice.v1", "A4", "FACTURE"),
    ("hahitantsoa.breakage_repair_invoice.v1", "A4", "DETAILS DE CASSE"),
    ("titan.breakage_repair_invoice.v1", "A4", "DETAILS DE CASSE"),
    ("hahitantsoa.preparation_sheet.v1", "A4", "Checking de passation"),
)

CONSTRUCTED_DOCUMENTS = (
    ("titan.material_amendment.v1", "AVENANT DE CONTRAT"),
    ("shared.payment_refund_receipt.v1", "REÇU DE REMBOURSEMENT"),
    ("shared.return_note.v1", "BON DE RETOUR"),
    ("shared.internal_release_note.v1", "BON DE SORTIE"),
    ("shared.supplier_purchase_order.v1", "BON DE COMMANDE"),
    ("shared.preparation_sheet.v1", "BON DE PRÉPARATION"),
)


def test_hahitantsoa_contract_uses_canonical_html_css_pages_and_preserves_annex_scope() -> None:
    definition = get_document_template_definition("hahitantsoa.contract.v1")
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(definition.key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": False,
        },
    )

    assert "size: A4 portrait" in html
    assert html.count('class="contract-page') == 8
    assert "CONTRAT DE LOCATION « HAHITANTSOA »" in html
    assert "Conditions d’annulation, de report et de remboursement" in html
    assert "Carte Nationale d’Identité/Passeport" in html
    assert "Prix de casse" in html
    assert "Annexe 2 : Plan de masse et évacuation incendie" in html
    assert "Annexe 4 : Liste des intervenants non autorisés" in html
    assert "Cette liste a été vu avant le proforma." in html
    assert "total des préjudices" not in html.lower()
    assert "@media print" in html
    assert "break-inside: avoid" in html
    assert "text-align: justify" in html
    assert "text-align-last: left" in html
    assert "dash-list" in html


@pytest.mark.parametrize(
    "key",
    (
        "hahitantsoa.proforma.v1",
        "titan.proforma.v1",
        "hahitantsoa.invoice.v1",
        "titan.invoice.v1",
        "hahitantsoa.breakage_repair_invoice.v1",
        "titan.breakage_repair_invoice.v1",
    ),
)
def test_proforma_and_invoice_item_tables_have_flexible_compact_tbody(key: str) -> None:
    definition = get_document_template_definition(key)
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(definition.key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": False,
        },
    )
    assert "132mm" not in html
    assert ".items" in html


def test_hahitantsoa_proforma_uses_its_official_template_and_total_in_words() -> None:
    definition = get_document_template_definition("hahitantsoa.proforma.v1")
    assert definition is not None
    context = _build_mock_preview_context(definition)
    context["event_draft"]["total_amount"] = "12500000.00"
    context["event_draft"]["total_amount_in_words"] = format_ariary_amount_in_words(
        context["event_draft"]["total_amount"]
    )

    html = render_to_string(
        _resolve_preview_template_path(definition.key),
        {"context": context, "bank": _build_preview_bank(definition), "show_variables": False},
    )

    assert "PROFORMA Hahitantsoa" in html
    assert "Douze millions cinq cent mille Ariary" in html


@pytest.mark.parametrize(
    ("amount", "expected"),
    (
        ("0", "Zéro Ariary"),
        ("1000000", "Un million Ariary"),
        ("12500000.00", "Douze millions cinq cent mille Ariary"),
        ("81.25", "Quatre-vingt-un Ariary et vingt-cinq centièmes d'Ariary"),
    ),
)
def test_format_ariary_amount_in_words(amount: str, expected: str) -> None:
    assert format_ariary_amount_in_words(amount) == expected


def test_titan_material_contract_uses_canonical_html_css_pages() -> None:
    definition = get_document_template_definition("titan.material_contract.v1")
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(definition.key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": False,
        },
    )

    assert "size: A4 portrait" in html
    assert html.count('class="contract-page') == 3
    assert "CONTRAT DE LOCATION DE MATERIELS EVENEMENTIELS" in html
    assert "« TITAN RENTAL »" in html
    assert "D’UNE PART," in html
    assert "D’AUTRE PART," in html
    assert "Carte Nationale d’Identité/Passeport" in html
    assert 'class="dash-list"' in html
    for i in range(1, 13):
        assert f"Article {i} :" in html
    assert "Article 12 : Transport" in html
    assert "titan-rental-logo.png" in html


def test_titan_material_contract_variable_preview_mode() -> None:
    definition = get_document_template_definition("titan.material_contract.v1")
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(definition.key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": True,
        },
    )

    assert "{{ caution.amount }}" in html
    assert "{{ finance.totalAmount }}" in html
    assert "{{ dossier.ref }}" in html
    assert "{{ lines.quantity }}" in html
    assert "{{ lines.designation }}" in html
    assert "{{ document.date }}" in html
    assert "Le Client," in html


def test_titan_material_amendment_uses_canonical_html_css_amendment_page() -> None:
    definition = get_document_template_definition("titan.material_amendment.v1")
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(definition.key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": False,
        },
    )

    assert "size: A4 portrait" in html
    assert html.count('class="contract-page contract-page--amendment') == 1
    assert "AVENANT DE CONTRAT" in html
    assert "titan-rental-logo.png" in html


def test_titan_material_contract_distinguishes_individual_and_company() -> None:
    definition = get_document_template_definition("titan.material_contract.v1")
    assert definition is not None
    template_path = _resolve_preview_template_path(definition.key)
    bank = _build_preview_bank(definition)

    # Individual variant
    html_indiv = render_to_string(
        template_path,
        {
            "context": _build_mock_preview_context(definition, party_type="individual"),
            "bank": bank,
            "show_variables": False,
        },
    )
    assert "Madame/Monsieur" in html_indiv
    assert "Carte Nationale d’Identité/Passeport" in html_indiv
    assert "NIF :" not in html_indiv
    assert "STAT :" not in html_indiv
    assert "RCS :" not in html_indiv
    assert "Le Client," in html_indiv

    # Company variant
    html_company = render_to_string(
        template_path,
        {
            "context": _build_mock_preview_context(definition, party_type="company"),
            "bank": bank,
            "show_variables": False,
        },
    )
    assert "La société" in html_company
    assert "NIF :" in html_company
    assert "STAT :" in html_company
    assert "RCS :" in html_company
    assert "Pour la société" in html_company


def test_titan_material_amendment_distinguishes_individual_and_company() -> None:
    definition = get_document_template_definition("titan.material_amendment.v1")
    assert definition is not None
    template_path = _resolve_preview_template_path(definition.key)
    bank = _build_preview_bank(definition)

    # Individual variant
    html_indiv = render_to_string(
        template_path,
        {
            "context": _build_mock_preview_context(definition, party_type="individual"),
            "bank": bank,
            "show_variables": False,
        },
    )
    assert "Madame/Monsieur" in html_indiv
    assert "demeurant au" in html_indiv
    assert "Le Client," in html_indiv

    # Company variant
    html_company = render_to_string(
        template_path,
        {
            "context": _build_mock_preview_context(definition, party_type="company"),
            "bank": bank,
            "show_variables": False,
        },
    )
    assert "La société" in html_company
    assert "dont le siège social est situé" in html_company
    assert "Pour la société" in html_company


@pytest.mark.parametrize("template_key,paper_size,title", SOURCE_BACKED_DOCUMENTS)
def test_source_backed_template_contains_source_geometry_and_title(
    template_key: str, paper_size: str, title: str
) -> None:
    definition = get_document_template_definition(template_key)
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(template_key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": False,
        },
    )
    assert f"size: {paper_size}" in html
    assert title in html


@pytest.mark.parametrize("template_key,_,__", SOURCE_BACKED_DOCUMENTS)
def test_source_backed_template_preview_renders_with_variables(template_key: str, _, __) -> None:
    definition = get_document_template_definition(template_key)
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(template_key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": True,
        },
    )
    if template_key in {"hahitantsoa.payment_receipt.v1", "titan.payment_receipt.v1"}:
        assert "................" in html
        assert "size: 80mm 104mm" in html
    else:
        assert "{{" in html
        assert "}}" in html


@pytest.mark.parametrize("template_key,title", CONSTRUCTED_DOCUMENTS)
def test_constructed_documents_share_the_a4_family_shell(template_key: str, title: str) -> None:
    definition = get_document_template_definition(template_key)
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(template_key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": False,
        },
    )

    assert "size: A4" in html
    assert title.lower() in html.lower()


def test_breakage_preview_does_not_expose_placeholder_bank_tokens() -> None:
    definition = get_document_template_definition("hahitantsoa.breakage_repair_invoice.v1")
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(definition.key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": False,
        },
    )

    assert "00004 00009 03319320103 30" in html
    assert "{{rib}}" not in html
    assert "{{iban}}" not in html


def test_hahitantsoa_and_titan_breakage_invoices_expose_brand_and_bank() -> None:
    hahi_def = get_document_template_definition("hahitantsoa.breakage_repair_invoice.v1")
    assert hahi_def is not None
    hahi_html = render_to_string(
        _resolve_preview_template_path(hahi_def.key),
        {
            "context": _build_mock_preview_context(hahi_def),
            "bank": _build_preview_bank(hahi_def),
            "show_variables": False,
        },
    )
    assert "hahitantsoa-logo.png" in hahi_html
    assert "00004 00009 03319320103 30" in hahi_html
    assert "hahitantsoa@ergon.mg" in hahi_html
    assert "DETAILS DE CASSE" in hahi_html

    titan_def = get_document_template_definition("titan.breakage_repair_invoice.v1")
    assert titan_def is not None
    titan_html = render_to_string(
        _resolve_preview_template_path(titan_def.key),
        {
            "context": _build_mock_preview_context(titan_def),
            "bank": _build_preview_bank(titan_def),
            "show_variables": False,
        },
    )
    assert "titan-rental-logo.png" in titan_html
    assert "00004 00009 03319320102 33" in titan_html
    assert "titan@ergon.mg" in titan_html
    assert "DETAILS DE CASSE" in titan_html


def test_checking_preview_exposes_two_source_pages_without_internal_overflow() -> None:
    definition = get_document_template_definition("hahitantsoa.preparation_sheet.v1")
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(definition.key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": False,
        },
    )

    assert html.count('class="page document-page"') == 2


def test_checking_passation_matches_official_source_model() -> None:
    definition = get_document_template_definition("hahitantsoa.preparation_sheet.v1")
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(definition.key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": False,
        },
    )

    # 1. Official categories in exact order from checking passation.docx
    expected_categories = [
        "Cuisine",
        "Toilettes prestataires",
        "Groupe",
        "Salle",
        "Jardin",
        "Toilettes invités",
        "Petit salon",
        "Salle d’eau mariés",
    ]
    for category in expected_categories:
        assert f'<div class="category">{category}</div>' in html

    # Verify Porte/serrure is inside Cuisine, not a separate category
    assert '<div class="category">Porte/serrure</div>' not in html

    # Verify category positions respect exact source sequence
    positions = [html.index(f'<div class="category">{c}</div>') for c in expected_categories]
    assert positions == sorted(positions)

    # 2. Source fidelity of specific items
    assert "Porte/serrure" in html
    assert "Carburant :" in html
    assert "4 cuvettes femmes (mihetsika ny lunettes)" in html
    assert "5 Pissoirs" in html
    assert "2 cuvettes hommes (mihetsika ny lunettes)" in html
    assert "Portes/serrure" in html
    assert "1 table d’appoint" in html
    assert "Colonne de douche" in html

    # 3. Contradictory passation signatures on Page 2
    assert "Passation contradictoire" in html
    assert "Remise des clés (Entrée)" in html
    assert "Restitution des lieux (Sortie)" in html
    assert "Le Responsable Domaine" in html
    assert "Le Client" in html

    # 4. Variable rendering mode
    html_vars = render_to_string(
        _resolve_preview_template_path(definition.key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": True,
        },
    )
    assert "{{ checklist.fuelLevel }}" in html_vars
    assert "{{ dossier.ref }}" in html_vars
    assert "{{ client.name }}" in html_vars
    assert "{{ event.date }}" in html_vars


def test_catalog_preview_context_is_blank_and_supports_party_variants() -> None:
    definition = get_document_template_definition("hahitantsoa.contract_amendment.v1")
    assert definition is not None

    individual = _build_mock_preview_context(definition, party_type="individual")
    company = _build_mock_preview_context(definition, party_type="company")

    assert individual["blank_preview"] is True
    assert company["blank_preview"] is True
    assert individual["event_draft"]["party_type"] == "individual"
    assert company["event_draft"]["party_type"] == "company"
    assert individual["event_draft"]["lines"] == []
    assert individual["event_draft"]["customer_display_name"].startswith(".")
    assert company["event_draft"]["customer_display_name"].startswith(".")


def test_titan_catalog_preview_context_supplies_contract_proforma_reference() -> None:
    definition = get_document_template_definition("titan.material_contract.v1")
    assert definition is not None

    context = _build_mock_preview_context(definition)

    assert context["reservation_draft"]["proforma_reference"] == "................"


def test_catalog_previews_do_not_contain_seeded_demo_customer_data() -> None:
    demo_markers = (
        "ETS Ravinala",
        "Chaise chiavari dorée",
        "Table rectangulaire GM",
        "LOC-2026-DEMO",
        "EVT-2026-DEMO",
        "Rakotomalala Jean",
        "Mariage de Rakotomalala",
    )

    for definition in list_document_template_definitions():
        if definition.key == "hahitantsoa.house_rules.v1":
            continue
        template_path = _resolve_preview_template_path(definition.key)
        assert template_path is not None
        html = render_to_string(
            template_path,
            {
                "context": _build_mock_preview_context(definition),
                "bank": _build_preview_bank(definition),
                "show_variables": False,
                "blank_preview": True,
            },
        )
        assert not any(marker in html for marker in demo_markers), definition.key


def test_shared_preparation_sheet_uses_proforma_format_and_columns() -> None:
    definition = get_document_template_definition("shared.preparation_sheet.v1")
    assert definition is not None
    html = render_to_string(
        _resolve_preview_template_path(definition.key),
        {
            "context": _build_mock_preview_context(definition),
            "bank": _build_preview_bank(definition),
            "show_variables": False,
        },
    )

    assert "size: A4" in html
    assert "BON DE PRÉPARATION" in html
    assert ">DESIGNATION<" in html
    assert ">QTE<" in html
    assert ">OBSERVATIONS<" in html
    assert "Le Préparateur" in html
    assert "Contrôle Départ" in html
    assert "ergon-logo.png" in html


def test_shared_return_and_release_notes_use_designation_column() -> None:
    for key in ("shared.return_note.v1", "shared.internal_release_note.v1"):
        definition = get_document_template_definition(key)
        assert definition is not None
        html = render_to_string(
            _resolve_preview_template_path(definition.key),
            {
                "context": _build_mock_preview_context(definition),
                "bank": _build_preview_bank(definition),
                "show_variables": False,
            },
        )
        assert "<th>DESIGNATION</th>" in html


def test_delivery_notes_use_qte_and_designation_columns() -> None:
    for key in ("titan.delivery_note.v1", "hahitantsoa.delivery_note.v1"):
        definition = get_document_template_definition(key)
        assert definition is not None
        html = render_to_string(
            _resolve_preview_template_path(definition.key),
            {
                "context": _build_mock_preview_context(definition),
                "bank": _build_preview_bank(definition),
                "show_variables": False,
            },
        )
        assert "<th>QTE</th>" in html
        assert "<th>DESIGNATION</th>" in html


def test_delivery_notes_keep_handover_checklist_separate() -> None:
    hahitantsoa = get_document_template_definition("hahitantsoa.delivery_note.v1")
    titan = get_document_template_definition("titan.delivery_note.v1")
    checklist = get_document_template_definition("hahitantsoa.preparation_sheet.v1")
    assert hahitantsoa is not None and titan is not None and checklist is not None

    def render(definition):
        return render_to_string(
            _resolve_preview_template_path(definition.key),
            {
                "context": _build_mock_preview_context(definition),
                "bank": _build_preview_bank(definition),
                "show_variables": False,
            },
        )

    assert "PASSATION (Mettre les remarques à droite)" not in render(hahitantsoa)
    assert "PASSATION" not in render(titan)
    assert "Checking de passation" in render(checklist)


def test_refund_receipt_and_supplier_po_use_uppercase_columns() -> None:
    receipt_def = get_document_template_definition("shared.payment_refund_receipt.v1")
    assert receipt_def is not None
    receipt_html = render_to_string(
        _resolve_preview_template_path(receipt_def.key),
        {
            "context": _build_mock_preview_context(receipt_def),
            "bank": _build_preview_bank(receipt_def),
            "show_variables": False,
        },
    )
    assert "<th>DESIGNATION / MOTIF</th>" in receipt_html
    assert "<th>MONTANT</th>" in receipt_html
    assert "TOTAL REMBOURSÉ" in receipt_html
    assert "OBSERVATIONS" not in receipt_html

    po_def = get_document_template_definition("shared.supplier_purchase_order.v1")
    assert po_def is not None
    po_html = render_to_string(
        _resolve_preview_template_path(po_def.key),
        {
            "context": _build_mock_preview_context(po_def),
            "bank": _build_preview_bank(po_def),
            "show_variables": False,
        },
    )
    assert "<th>DESIGNATION</th>" in po_html
    assert "<th>QTE</th>" in po_html
    assert "<th>P.U.</th>" in po_html
    assert "<th>MONTANT</th>" in po_html
    assert "TOTAL COMMANDE" in po_html
    assert "OBSERVATIONS" not in po_html


def test_contracts_render_smart_civilite_gender_and_identity_document_choice() -> None:
    import datetime

    for template_key in ("hahitantsoa.contract.v1", "titan.material_contract.v1"):
        definition = get_document_template_definition(template_key)
        assert definition is not None
        template_path = _resolve_preview_template_path(definition.key)
        bank = _build_preview_bank(definition)

        # 1. Test Monsieur + né + CIN
        context_m_cin = _build_mock_preview_context(definition, party_type="individual")
        target_dict = (
            context_m_cin["reservation_draft"]["customer"]
            if "reservation_draft" in context_m_cin
            else context_m_cin["event_draft"]
        )
        civ_key = "customer_civilite" if "customer_civilite" in target_dict else "civilite"
        id_type_key = "customer_id_type" if "customer_id_type" in target_dict else "id_type"
        dup_date_key = (
            "customer_id_duplicata_date"
            if "customer_id_duplicata_date" in target_dict
            else "id_duplicata_date"
        )
        dup_place_key = (
            "customer_id_duplicata_place"
            if "customer_id_duplicata_place" in target_dict
            else "id_duplicata_place"
        )
        target_dict[civ_key] = "Monsieur"
        target_dict[id_type_key] = "CIN"
        target_dict[dup_date_key] = datetime.date(2023, 5, 12)
        target_dict[dup_place_key] = "Antananarivo"

        html_m = render_to_string(
            template_path,
            {"context": context_m_cin, "bank": bank, "show_variables": False},
        )
        assert "Monsieur " in html_m
        assert " né le " in html_m
        assert "titulaire de la Carte Nationale d’Identité" in html_m
        assert "duplicata du 12/05/2023 à Antananarivo" in html_m

        # 2. Test Madame + née + Passeport
        context_f_pass = _build_mock_preview_context(definition, party_type="individual")
        target_dict_f = (
            context_f_pass["reservation_draft"]["customer"]
            if "reservation_draft" in context_f_pass
            else context_f_pass["event_draft"]
        )
        civ_f_key = "customer_civilite" if "customer_civilite" in target_dict_f else "civilite"
        id_f_key = "customer_id_type" if "customer_id_type" in target_dict_f else "id_type"
        target_dict_f[civ_f_key] = "Madame"
        target_dict_f[id_f_key] = "Passeport"

        html_f = render_to_string(
            template_path,
            {"context": context_f_pass, "bank": bank, "show_variables": False},
        )
        assert "Madame " in html_f
        assert " née le " in html_f
        assert "titulaire du Passeport" in html_f


def test_hahitantsoa_contract_smart_rental_type_and_deposit() -> None:
    definition = get_document_template_definition("hahitantsoa.contract.v1")
    assert definition is not None
    template_path = _resolve_preview_template_path(definition.key)
    bank = _build_preview_bank(definition)

    # 1. Bare rental test: exclusively 1 000 000 Ar deposit, no 1 500 000 Ar mention
    context_bare = _build_mock_preview_context(definition)
    context_bare["event_draft"]["rental_type"] = "bare"
    context_bare["event_draft"]["access_schedule"] = "same_day"
    context_bare["event_draft"]["duration_option"] = "day"

    html_bare = render_to_string(
        template_path,
        {"context": context_bare, "bank": bank, "show_variables": False},
    )
    assert "Type de location : Location nue<br>" in html_bare
    assert "versement de <strong>1 000 000,00 Ariary</strong>" in html_bare
    assert "1 500 000,00 Ariary" not in html_bare
    assert "Les intervenants du client accèderont aux locaux le jour-J à 07 heures." in html_bare
    assert "veuillez rayer" not in html_bare
    assert "Durée : Fête de jour : Sortie J-J à 20:00" in html_bare

    # 2. Logistics rental test: exclusively 1 500 000 Ar deposit, no 1 000 000 Ar mention
    context_logistics = _build_mock_preview_context(definition)
    context_logistics["event_draft"]["rental_type"] = "logistics"
    context_logistics["event_draft"]["access_schedule"] = "day_before"
    context_logistics["event_draft"]["duration_option"] = "night_1"

    html_logistics = render_to_string(
        template_path,
        {"context": context_logistics, "bank": bank, "show_variables": False},
    )
    assert "Type de location : Location nue + logistique<br>" in html_logistics
    assert "versement de <strong>1 500 000,00 Ariary</strong>" in html_logistics
    assert "1 000 000,00 Ariary" not in html_logistics
    assert "accèderont aux locaux la veille à 15 heures 30" in html_logistics
    assert "veuillez rayer" not in html_logistics
    assert "Utilisation de nuit Option 1" in html_logistics


def test_titan_material_contract_smart_caution_amount() -> None:
    definition = get_document_template_definition("titan.material_contract.v1")
    assert definition is not None
    template_path = _resolve_preview_template_path(definition.key)
    bank = _build_preview_bank(definition)

    context = _build_mock_preview_context(definition)
    context["reservation_draft"]["caution_amount"] = "450 000,00"

    html = render_to_string(
        template_path,
        {"context": context, "bank": bank, "show_variables": False},
    )
    assert "dépôt de garantie la somme de <strong>450 000,00 Ariary</strong>." in html
    assert "pour les locations de moins de 200 000,00 Ariary" not in html

    context_zero = _build_mock_preview_context(definition)
    context_zero["reservation_draft"]["caution_amount"] = "0,00"
    html_zero = render_to_string(
        template_path,
        {"context": context_zero, "bank": bank, "show_variables": False},
    )
    assert '<ul class="dash-list">' in html_zero
    assert (
        "100 000,00 Ariary (Cent mille Ariary) pour les locations de moins de 200 000,00 Ariary"
        in html_zero
    )
    assert "50% du montant total pour les locations de plus de 200 000,00 Ariary." in html_zero


def test_hahitantsoa_amendment_smart_options_rendering() -> None:
    html_custom = render_to_string(
        "documents/hahitantsoa_contract_amendment.html",
        {
            "context": {
                "event_draft": {
                    "party_type": "individual",
                    "customer_display_name": "Razafy Pierre",
                    "public_reference": "EVT-2026-DEMO",
                    "proforma_reference": "HAH N°/24.109",
                    "rental_type": "bare",
                    "duration_option": "Nuit Option 1",
                    "access_schedule": "same_day",
                    "service_notes": "Installation estrade et sono",
                }
            },
            "show_variables": False,
        },
    )
    assert "accèderont aux locaux le jour-J à 07 heures." in html_custom
    assert "veuillez rayer" not in html_custom
    assert "Type : Location nue" in html_custom
    assert "Formule horaire : Nuit Option 1" in html_custom
    assert "Installation estrade et sono" in html_custom
    # Generic unselected checkboxes should not appear
    assert "Ciel étoilé" not in html_custom
    assert "Piste lumineuse" not in html_custom


def test_titan_contract_and_amendment_dynamic_material_lines() -> None:
    for key in ("titan.material_contract.v1", "titan.material_amendment.v1"):
        definition = get_document_template_definition(key)
        assert definition is not None
        template_path = _resolve_preview_template_path(definition.key)
        bank = _build_preview_bank(definition)

        # 1. Real custom lines test
        context = _build_mock_preview_context(definition)
        context["reservation_draft"]["lines"] = [
            {"quantity": 10, "inventory_item_name": "TENTE MODULAIRE 10X10", "notes": ""},
            {"quantity": 80, "inventory_item_name": "CHAISES NAPOLEON", "notes": "or"},
        ]

        html_real = render_to_string(
            template_path,
            {"context": context, "bank": bank, "show_variables": False},
        )
        assert "10 x TENTE MODULAIRE 10X10" in html_real
        assert "80 x CHAISES NAPOLEON — or" in html_real
        assert "150 x CHAISES TRANSPARENTES" not in html_real
        assert "150 x COUSSINS" not in html_real

        # 2. Variable inspection mode
        html_vars = render_to_string(
            template_path,
            {"context": context, "bank": bank, "show_variables": True},
        )
        assert "{{ lines.quantity }}" in html_vars
        assert "{{ lines.designation }}" in html_vars
        assert "150 x CHAISES TRANSPARENTES" not in html_vars


def test_hahitantsoa_contract_annexe3_breakage_table() -> None:
    definition = get_document_template_definition("hahitantsoa.contract.v1")
    assert definition is not None
    template_path = _resolve_preview_template_path(definition.key)
    bank = _build_preview_bank(definition)

    context = _build_mock_preview_context(definition)
    context["event_draft"]["lines"] = [
        {
            "inventory_item_name": "Chaise argentée",
            "quantity": 250,
            "breakage_price": "25 000,00",
            "notes": "",
        },
        {
            "inventory_item_name": "Table ronde",
            "quantity": 30,
            "breakage_price": None,
            "notes": "",
        },
    ]

    html = render_to_string(
        template_path,
        {"context": context, "bank": bank, "show_variables": False},
    )

    # 1. Table structure and headers
    assert "<u>Annexe 3 : Prix de casse</u>" in html
    assert '<th class="text-left">Article</th>' in html
    assert '<th class="text-center">Qté commandée</th>' in html
    assert '<th class="text-right">Prix de casse / u</th>' in html
    assert "Total potentiel" not in html
    assert "évaluer selon le constat" not in html
    assert "à évaluer selon constat" not in html

    # 2. Dynamic client lines
    assert "<td>Chaise argentée</td>" in html
    assert '<td class="text-center">250</td>' in html
    assert '<td class="text-right">Ar 25 000,00</td>' in html
    assert "<td>Table ronde</td>" in html
    assert '<td class="text-center">30</td>' in html
    assert '<td class="text-right">—</td>' in html

    # 3. Informative note at the bottom
    assert "Note : le local ou les matériels qui ne figurent pas dans la liste" in html


@pytest.mark.parametrize(
    "template_key,expected_logo,expected_date_label",
    (
        ("hahitantsoa.payment_receipt.v1", "hahitantsoa-logo.png", "Date Evénement"),
        ("titan.payment_receipt.v1", "titan-rental-logo.png", "Date Location"),
    ),
)
def test_payment_receipt_matches_official_source_model(
    template_key: str, expected_logo: str, expected_date_label: str
) -> None:
    definition = get_document_template_definition(template_key)
    assert definition is not None
    template_path = _resolve_preview_template_path(definition.key)
    context = _build_mock_preview_context(definition)

    html = render_to_string(
        template_path,
        {"context": context, "bank": _build_preview_bank(definition), "show_variables": False},
    )

    # 1. Geometry & Logo
    assert "size: 80mm" in html
    assert expected_logo in html

    # 2. Title
    assert "Reçu de versement contractuel" in html

    # 3. Block 1 - General Info
    assert ">Date<" in html
    assert f">{expected_date_label}<" in html
    assert ">Nom Client<" in html

    # 4. Block 2 - Payment Details & Words
    assert ">Montant payé<" in html
    assert ">En lettres<" in html
    assert ">Mode de paiement<" in html
    assert (">Référence<" in html) or (">Réf. Paiement<" in html)

    # 5. Block 3 - History & Totals
    assert "<u>Historique des paiements</u>" in html
    assert "<th>Date</th>" not in html
    assert "TOTAL VERSÉ" in html

    # 6. Block 4 - Proforma & Balance
    assert ">N° Proforma<" in html
    assert ">Montant Proforma<" in html
    assert ">Reste à payer<" in html

    # 7. Clean receipt without unwanted elements
    assert "Document officiel généré" not in html
    assert 'class="rule"' not in html


def test_payment_receipt_handles_solde_balance_kind() -> None:
    definition = get_document_template_definition("hahitantsoa.payment_receipt.v1")
    assert definition is not None
    template_path = _resolve_preview_template_path(definition.key)
    context = _build_mock_preview_context(definition)

    # Balance payment
    context["payment"]["payment_kind"] = "balance"
    html_balance = render_to_string(
        template_path,
        {"context": context, "bank": _build_preview_bank(definition), "show_variables": False},
    )
    assert "Reçu de paiement du solde" in html_balance
    assert "TOTAL RÉGLÉ" in html_balance

    # Deposit payment
    context["payment"]["payment_kind"] = "deposit"
    html_deposit = render_to_string(
        template_path,
        {"context": context, "bank": _build_preview_bank(definition), "show_variables": False},
    )
    assert "Reçu de versement contractuel" in html_deposit
    assert "TOTAL VERSÉ" in html_deposit

    # Night security payment
    context["payment"]["payment_kind"] = "night_security"
    context["payment"]["amount_label"] = "150 000"
    html_night_sec = render_to_string(
        template_path,
        {"context": context, "bank": _build_preview_bank(definition), "show_variables": False},
    )
    assert "Reçu de versement de frais de sécurité nocturne" in html_night_sec
    assert "Frais de sécurité nocturne (Nuit 2)" in html_night_sec
    assert "Non remboursable" in html_night_sec
    assert "Frais de sécurité réglés" in html_night_sec


def test_payment_receipt_source_fidelity_with_official_mamitiana_scenario() -> None:
    """Validate exact layout and values matching official source model
    docs/references/source/templates/recu hahitantsoa.jpeg.
    """
    definition = get_document_template_definition("hahitantsoa.payment_receipt.v1")
    assert definition is not None
    template_path = _resolve_preview_template_path(definition.key)

    context = {
        "template": {
            "label": definition.label,
            "key": definition.key,
            "business_scope": "hahitantsoa",
        },
        "payment": {
            "payment_id": "pay-001",
            "receipt_reference": "HAH-2026-0001-REC-04",
            "payment_kind": "deposit",
            "payment_date_label": "28/07/2026",
            "customer_display_name": "RANDRIANARIMALALA Mamitiana",
            "event_date_label": "01/08/2026",
            "amount_label": "710 000",
            "amount_in_words": format_ariary_amount_in_words("710000"),
            "payment_method_label": "Mvola",
            "transaction_reference": "4485796407",
            "history": [
                {"date_label": "01/09/2025", "amount_label": "1 500 000"},
                {"date_label": "02/07/2026", "amount_label": "3 650 250"},
                {"date_label": "22/07/2026", "amount_label": "3 650 250"},
                {"date_label": "28/07/2026", "amount_label": "710 000"},
            ],
            "total_deposit_label": "9 510 500",
            "proforma_reference": "118/026",
            "proforma_amount_label": "9 510 500",
            "remaining_balance_label": "0",
            "receipt_page_height_mm": 120,
        },
    }

    html = render_to_string(
        template_path,
        {"context": context, "bank": _build_preview_bank(definition), "show_variables": False},
    )

    # Bounded verification of the exact source model
    assert "hahitantsoa-logo.png" in html
    assert "Reçu de versement contractuel" in html
    assert "28/07/2026" in html
    assert "HAH-2026-0001-REC-04" in html
    assert "RANDRIANARIMALALA Mamitiana" in html
    assert "01/08/2026" in html
    assert "710 000 Ar" in html
    assert "Sept cent dix mille Ariary" in html
    assert "Mvola" in html
    assert "4485796407" in html
    assert "<u>Historique des paiements</u>" in html
    assert "01/09/2025" in html
    assert "1 500 000 Ar" in html
    assert "02/07/2026" in html
    assert "3 650 250 Ar" in html
    assert "22/07/2026" in html
    assert "TOTAL VERSÉ" in html
    assert "9 510 500 Ar" in html
    assert "118/026" in html
    assert "Reste à payer" in html
    assert "0 Ar" in html
