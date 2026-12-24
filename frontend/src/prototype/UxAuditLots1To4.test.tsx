import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import * as api from "../api";
import * as AuthContext from "../AuthContext";
import CommercialOpsPage from "./CommercialOpsPage";
import DashboardPage from "./DashboardPage";
import LifecycleTimeline from "./LifecycleTimeline";
import ReservationDetailPage from "./ReservationDetailPage";
import HahitantsoaEventDraftDetailPage from "./HahitantsoaEventDraftDetailPage";
import AppShell from "./AppShell";
import CustomersPage from "./CustomersPage";
import StockPreparationPage from "./StockPreparationPage";
import ReportsDashboard from "./ReportsDashboard";
import type { BillingInvoice, Payment, LifecycleSummary } from "../types";

function makeInvoice(overrides: Partial<BillingInvoice> = {}): BillingInvoice {
  return {
    id: "inv-test-1",
    amount: "3000000.00",
    invoice_status: "open",
    issued_at: "2026-11-01T10:00:00Z",
    document_instance: {
      id: "doc-1",
      reservation_draft: "draft-1",
      customer: "cust-1",
      template_key: "titan.invoice.v1",
      template_version: "1.0",
      template_label: "Facture Titan",
      business_scope: "titan",
      document_type: "facture",
      template_status: "active",
      template_source_kind: "file",
      template_source_reference: "T-001/2026",
      template_path: "",
      template_preview_path: "",
      template_validated_by_client: true,
      template_notes: "",
      reservation_public_reference: "T-001/2026",
      reservation_status: "draft",
      customer_display_name: "Client Test",
      customer_email: "test@example.com",
      customer_phone: "0340000000",
      customer_address: "Antananarivo",
    } as any,
    settlement: null,
    refund_obligation: null,
    installments: [],
    excess_receivable: null,
    reservation_draft: "draft-1",
    hahitantsoa_event_draft: null,
    source_kind: "manual",
    settled_at: null,
    settled_by: null,
    notes: "",
    installment_lifecycle: "none",
    suggested_due_dates: null,
    closeout_status: "open",
    amount_settled: "0",
    amount_refunded: "0",
    remaining_balance: "3000000.00",
    created_at: "2026-11-01T10:00:00Z",
    updated_at: "2026-11-01T10:00:00Z",
    ...overrides,
  };
}

function makePayment(amount: string, status: Payment["payment_status"] = "confirmed"): Payment {
  return {
    id: `pay-${amount}`,
    reservation_draft: "draft-1",
    hahitantsoa_event_draft: null,
    receipt_document: null,
    refund_obligation: null,
    billing_refund_obligation: null,
    payment_kind: "deposit",
    payment_method: "cash",
    payment_status: status,
    amount,
    paid_at: "2026-11-02T10:00:00Z",
    external_reference: "REF-1",
    source_label: "T-001/2026",
    notes: "Acompte test",
    confirmed_at: "2026-11-02T10:00:00Z",
    confirmed_by: null,
    created_at: "2026-11-02T10:00:00Z",
    updated_at: "2026-11-02T10:00:00Z",
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Lot 1 — Financial indicators (UX-01, UX-08)", () => {
  beforeEach(() => {
    vi.spyOn(api, "getReservationDrafts").mockResolvedValue([]);
    vi.spyOn(api, "getHahitantsoaEventDrafts").mockResolvedValue([]);
    vi.spyOn(api, "getCashboxSessions").mockResolvedValue([]);
  });

  it("displays 'Non calculable — aucune facture émise' and never 100% when no invoices exist, even with confirmed payments", async () => {
    vi.spyOn(api, "getBillingInvoices").mockResolvedValue([]);
    vi.spyOn(api, "getPayments").mockResolvedValue([makePayment("750000.00")]);

    render(<CommercialOpsPage onNavigate={vi.fn()} />);

    expect(await screen.findByText(/Non calculable — aucune facture émise/i)).toBeInTheDocument();
    expect(screen.getByText(/encaissements reçus hors factures émises/i)).toBeInTheDocument();
    expect(screen.queryByText(/100%/)).not.toBeInTheDocument();
    expect(screen.queryByText(/✓ Soldé/i)).not.toBeInTheDocument();
  });

  it("computes recovery rate accurately for unpaid (0%), partially settled (50%), and settled (100%) invoices", async () => {
    const inv = makeInvoice({ amount: "2000000.00", remaining_balance: "2000000.00" });

    // 0% unpaid
    vi.spyOn(api, "getBillingInvoices").mockResolvedValue([inv]);
    vi.spyOn(api, "getPayments").mockResolvedValue([]);
    const { unmount: u1 } = render(<CommercialOpsPage onNavigate={vi.fn()} />);
    expect(await screen.findByText("0%")).toBeInTheDocument();
    u1();

    // 50% partially allocated to this invoice (not merely collected elsewhere)
    vi.spyOn(api, "getBillingInvoices").mockResolvedValue([{ ...inv, remaining_balance: "1000000.00" }]);
    vi.spyOn(api, "getPayments").mockResolvedValue([makePayment("1000000.00")]);
    const { unmount: u2 } = render(<CommercialOpsPage onNavigate={vi.fn()} />);
    expect(await screen.findByText("50%")).toBeInTheDocument();
    u2();

    // 100% settled
    vi.spyOn(api, "getBillingInvoices").mockResolvedValue([
      makeInvoice({ amount: "2000000.00", invoice_status: "settled", remaining_balance: "0" }),
    ]);
    vi.spyOn(api, "getPayments").mockResolvedValue([makePayment("2000000.00")]);
    render(<CommercialOpsPage onNavigate={vi.fn()} />);
    expect(await screen.findByText("100%")).toBeInTheDocument();
  });

  it("distinguishes 'Aucune facture émise' from '✓ Factures soldées' on DashboardPage", async () => {
    vi.spyOn(api, "getInventoryItems").mockResolvedValue([]);
    vi.spyOn(api, "getNotifications").mockResolvedValue([]);
    vi.spyOn(api, "getReturnOperations").mockResolvedValue([]);
    vi.spyOn(api, "getBillingInvoices").mockResolvedValue([]);

    const { unmount } = render(<DashboardPage onNavigate={vi.fn()} />);
    expect(await screen.findByText("Aucune facture émise")).toBeInTheDocument();
    expect(screen.queryByText("✓ Soldé")).not.toBeInTheDocument();
    unmount();

    vi.spyOn(api, "getBillingInvoices").mockResolvedValue([
      makeInvoice({ invoice_status: "settled", remaining_balance: "0" }),
    ]);
    const { unmount: unmount2 } = render(<DashboardPage onNavigate={vi.fn()} />);
    expect(await screen.findByText("✓ Factures soldées")).toBeInTheDocument();
    unmount2();

    // Unavailable billing API must show "Facturation indisponible" and "—", never "Aucune facture émise" or "0 Ar"
    vi.spyOn(api, "getBillingInvoices").mockRejectedValue(new Error("403"));
    render(<DashboardPage onNavigate={vi.fn()} />);
    expect(await screen.findByText("Facturation indisponible")).toBeInTheDocument();
    expect(screen.queryByText("Aucune facture émise")).not.toBeInTheDocument();
  });

  it("distinguishes unavailable payments/invoices data from zero on CommercialOpsPage", async () => {
    vi.spyOn(api, "getBillingInvoices").mockResolvedValue([makeInvoice()]);
    vi.spyOn(api, "getPayments").mockRejectedValue(new Error("Paiements indisponibles"));

    const { unmount } = render(<CommercialOpsPage onNavigate={vi.fn()} />);
    expect(await screen.findByText("Indisponible")).toBeInTheDocument();
    expect(screen.getByText(/Indisponible — données de facturation ou paiements indisponibles/i)).toBeInTheDocument();
    expect(screen.queryByText("0%")).not.toBeInTheDocument();
    unmount();

    // Invoices API failure also keeps KPI 3 Indisponible and omits "(0)" on the open-invoices link
    vi.spyOn(api, "getBillingInvoices").mockRejectedValue(new Error("Factures indisponibles"));
    vi.spyOn(api, "getPayments").mockResolvedValue([makePayment("500000.00")]);
    render(<CommercialOpsPage onNavigate={vi.fn()} />);
    expect(await screen.findByText(/Indisponible — données de facturation ou paiements indisponibles/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Voir les factures ouvertes →" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Voir les factures ouvertes \(0\)/i })).not.toBeInTheDocument();
  });

  it("clarifies 'Écart entre facturation et encaissements' when an unpaid 3M invoice coexists with a 1.5M uninvoiced deposit", async () => {
    const invoiceA = makeInvoice({
      id: "inv-dossier-a",
      amount: "3000000.00",
      invoice_status: "open",
      remaining_balance: "3000000.00",
      reservation_draft: "draft-a",
      document_instance: {
        ...makeInvoice().document_instance,
        reservation_draft: "draft-a",
        reservation_public_reference: "T-DOSSIER-A/2026",
        customer_display_name: "Client Synthétique A",
      } as any,
    });
    const depositB: Payment = {
      ...makePayment("1500000.00", "confirmed"),
      id: "pay-dossier-b",
      reservation_draft: "draft-b-sans-facture",
      source_label: "T-DOSSIER-B/2026",
      notes: "Acompte dossier B sans facture",
    };

    vi.spyOn(api, "getBillingInvoices").mockResolvedValue([invoiceA]);
    vi.spyOn(api, "getPayments").mockResolvedValue([depositB]);

    render(<CommercialOpsPage onNavigate={vi.fn()} />);

    expect(await screen.findByText("Écart entre facturation et encaissements")).toBeInTheDocument();
    expect(screen.queryByText(/Reste à Recouvrer/i)).not.toBeInTheDocument();

    const kpiBanner = document.querySelector('[data-tutorial="commercial-ops-kpis"]') as HTMLElement;
    expect(kpiBanner).toBeTruthy();
    // Global difference: 3 000 000 - 1 500 000 = 1 500 000 Ar
    expect(kpiBanner.textContent).toMatch(/1[\s\u00a0\u202f]500[\s\u00a0\u202f]000/);
    expect(kpiBanner.textContent).toMatch(/pouvant inclure des dossiers sans facture/i);
    expect(kpiBanner.textContent).toMatch(/Distinct des soldes individuels par facture/i);

    // Click "Voir les factures ouvertes (1) →" and verify invoice A preserves its 3 000 000 Ar balance
    const openInvoicesBtn = screen.getByRole("button", { name: /Voir les factures ouvertes \(1\)/i });
    fireEvent.click(openInvoicesBtn);
    expect(screen.getByText("T-DOSSIER-A/2026")).toBeInTheDocument();
    expect(screen.getByText(/Solde facture\s*:\s*3[\s\u00a0\u202f]000[\s\u00a0\u202f]000 Ar/i)).toBeInTheDocument();
  });
});

describe("Lot 2 — Dossier lifecycle guidance & business reference (UX-02, UX-05)", () => {
  const baseSummary: LifecycleSummary = {
    domain: "titan",
    dossier_id: "draft-1",
    public_reference: "T-001/2026",
    status: "draft",
    owner_id: null,
    next_action: "sign_contract",
    blockers: ["contract_signature_required"],
    steps: [
      { key: "created", label: "Créé", status: "done", occurred_at: "2026-11-01T08:00:00Z" },
      { key: "contract_signed", label: "Contrat signé", status: "pending", occurred_at: null },
      { key: "deposit_received", label: "Acompte reçu", status: "pending", occurred_at: null },
      { key: "confirmed", label: "Confirmé", status: "pending", occurred_at: null },
    ],
  };

  it("guides authorized commercial users through contract absent -> generated -> signed awaiting deposit -> confirmed", () => {
    const onAction = vi.fn();

    // 1. Contract absent
    const { rerender } = render(
      <LifecycleTimeline
        summary={baseSummary}
        guidance={{
          hasGeneratedContract: false,
          contractSigned: false,
          depositReceived: false,
          draftStatus: "draft",
          canSensitiveWrite: true,
          domainLabel: "Titan",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Générer le contrat officiel \(préalable à la signature\)/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Accéder à la génération du contrat/i }));
    expect(onAction).toHaveBeenCalledWith("generate_contract");

    // 2. Contract generated, unsigned
    rerender(
      <LifecycleTimeline
        summary={baseSummary}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: false,
          depositReceived: false,
          draftStatus: "draft",
          canSensitiveWrite: true,
          domainLabel: "Titan",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Faire signer le contrat/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Accéder à la signature du contrat/i }));
    expect(onAction).toHaveBeenCalledWith("sign_contract");

    // 3. Contract signed, deposit expected
    rerender(
      <LifecycleTimeline
        summary={{ ...baseSummary, next_action: "record_deposit", blockers: ["deposit_required"] }}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: true,
          depositReceived: false,
          draftStatus: "draft",
          canSensitiveWrite: true,
          domainLabel: "Titan",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Enregistrer l’acompte/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Accéder à l’encaissement/i }));
    expect(onAction).toHaveBeenCalledWith("record_deposit");

    // 3b. Signed + deposit received, confirmation ready -> CTA for commercial
    rerender(
      <LifecycleTimeline
        summary={{ ...baseSummary, next_action: "confirm_reservation", blockers: ["confirmation_required"] }}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: true,
          depositReceived: true,
          confirmationState: "ready",
          draftStatus: "draft",
          canSensitiveWrite: true,
          domainLabel: "Titan",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Confirmer la réservation/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Accéder à la confirmation/i }));
    expect(onAction).toHaveBeenCalledWith("confirm_draft");

    // 3c. Signed + deposit received, known business blocker -> no dead CTA
    rerender(
      <LifecycleTimeline
        summary={{ ...baseSummary, next_action: "confirm_reservation", blockers: ["confirmation_required"] }}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: true,
          depositReceived: true,
          confirmationState: "blocked",
          confirmationBlockers: ["active_availability_conflict"],
          confirmationBlockerDetail: "1 article(s) indisponible(s) sur ce créneau.",
          draftStatus: "draft",
          canSensitiveWrite: true,
          domainLabel: "Titan",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Confirmation bloquée — conflit de disponibilité matériel/i)).toBeInTheDocument();
    expect(screen.getByText(/1 article\(s\) indisponible\(s\) sur ce créneau/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Accéder à la confirmation/i })).not.toBeInTheDocument();

    // 4. Confirmed
    rerender(
      <LifecycleTimeline
        summary={{ ...baseSummary, next_action: "complete_operations", blockers: [] }}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: true,
          depositReceived: true,
          draftStatus: "confirmed",
          canSensitiveWrite: true,
          domainLabel: "Titan",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Finaliser les opérations en attente/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Accéder à/i })).not.toBeInTheDocument();
  });

  it("distinguishes ready-for-colleague, known business blocker, and unknown/403 confirmation states across Commercial and Comptable", () => {
    const onAction = vi.fn();

    // Case 1: Established ready -> Comptable (summary=null / lifecycle 403) sees 'Prérequis réunis' + who must act, 0 buttons
    const { rerender } = render(
      <LifecycleTimeline
        summary={null}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: true,
          depositReceived: true,
          confirmationState: "ready",
          draftStatus: "draft",
          canSensitiveWrite: false,
          canWriteFinancials: true,
          domainLabel: "Hahitantsoa",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Prérequis réunis — confirmation en attente d’un collègue habilité/i)).toBeInTheDocument();
    expect(screen.getByText(/pôle commercial ou de la direction/i)).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();

    // Case 2: Known business blocker (venue conflict) -> Comptable sees SAME blocker meaning, NEVER 'Prérequis réunis', 0 buttons
    rerender(
      <LifecycleTimeline
        summary={null}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: true,
          depositReceived: true,
          confirmationState: "blocked",
          confirmationBlockers: ["venue_availability_conflict"],
          confirmationBlockerDetail: "La salle « Salle principale » est déjà occupée sur ce créneau par le dossier confirmé H-CONF-001/2026.",
          draftStatus: "draft",
          canSensitiveWrite: false,
          canWriteFinancials: true,
          domainLabel: "Hahitantsoa",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Confirmation bloquée — conflit de disponibilité de la salle/i)).toBeInTheDocument();
    expect(screen.getByText(/H-CONF-001\/2026/)).toBeInTheDocument();
    expect(screen.queryByText(/Prérequis réunis/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();

    // Same blocker for Commercial -> identical meaning, no confirm button
    rerender(
      <LifecycleTimeline
        summary={{ ...baseSummary, domain: "hahitantsoa", next_action: "confirm_event", blockers: ["confirmation_required"] }}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: true,
          depositReceived: true,
          confirmationState: "blocked",
          confirmationBlockers: ["venue_availability_conflict"],
          confirmationBlockerDetail: "La salle « Salle principale » est déjà occupée sur ce créneau par le dossier confirmé H-CONF-001/2026.",
          draftStatus: "draft",
          canSensitiveWrite: true,
          canWriteFinancials: true,
          domainLabel: "Hahitantsoa",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Confirmation bloquée — conflit de disponibilité de la salle/i)).toBeInTheDocument();
    expect(screen.queryByText(/Prérequis réunis/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();

    // Case 3a: Unknown state (e.g. lifecycle 403 & no preflight) for Comptable -> neutral message, NEVER 'Prérequis réunis', 0 buttons
    rerender(
      <LifecycleTimeline
        summary={null}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: true,
          depositReceived: true,
          confirmationState: "unknown",
          draftStatus: "draft",
          canSensitiveWrite: false,
          canWriteFinancials: true,
          domainLabel: "Titan",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Confirmation en attente — vérification nécessaire/i)).toBeInTheDocument();
    expect(screen.queryByText(/Prérequis réunis/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();

    // Case 3b: Omitted confirmationState (absence of information) MUST default to unknown, NEVER ready
    rerender(
      <LifecycleTimeline
        summary={null}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: true,
          depositReceived: true,
          draftStatus: "draft",
          canSensitiveWrite: false,
          canWriteFinancials: true,
          domainLabel: "Titan",
          onActionClick: onAction,
        }}
      />,
    );
    expect(screen.getByText(/Confirmation en attente — vérification nécessaire/i)).toBeInTheDocument();
    expect(screen.queryByText(/Prérequis réunis/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("wires ReservationDetailPage (Titan) and HahitantsoaEventDraftDetailPage guidance accurately for restricted Comptable when /lifecycle/ returns 403", async () => {
    const comptableAuth: any = {
      state: {
        status: "authenticated",
        user: {
          id: "u-comp",
          username: "comptable_test",
          display_name: "Comptable Test",
          is_staff: false,
          roles: ["accountant"],
          capabilities: {
            canManageFinance: true,
            canSensitiveWrite: false,
            canViewAudit: false,
            canManageIdentity: false,
            canSuperAdminDelete: false,
          },
          reportCategories: ["sales_billing", "payments"],
        },
        error: null,
      },
      isSubmitting: false,
      isOnline: true,
      refreshSession: vi.fn(),
      login: vi.fn(),
      logout: vi.fn(),
    };
    vi.spyOn(AuthContext, "useOptionalAuth").mockReturnValue(comptableAuth);

    // 1. Titan signed+paid draft with /lifecycle/ 403 -> neutral "Confirmation en attente — vérification nécessaire"
    vi.spyOn(api, "getReservationDraft").mockResolvedValue({
      id: "draft-titan-403",
      public_reference: "T-403/2026",
      status: "draft",
      customer_id: "c1",
      customer_display_name: "Client Synthétique",
      start_at: "2026-12-10T08:00:00Z",
      end_at: "2026-12-11T18:00:00Z",
      notes: "",
      total_amount: "500000.00",
      required_deposit_amount: "125000.00",
      contract_signed_at: "2026-11-28T10:00:00Z",
      contract_signed_by_id: "u-comm",
      required_deposit_received_at: "2026-11-28T11:00:00Z",
      required_deposit_received_by_id: "u-comm",
      confirmed_at: null,
      confirmed_by_id: null,
      cancelled_at: null,
      cancelled_by_id: null,
      lines: [
        {
          id: "l1",
          inventory_item_id: "i1",
          inventory_item_name: "Chaise",
          inventory_item_kind: "article",
          quantity: 10,
          unit_rental_price: "5000.00",
          notes: "",
        },
      ],
      created_at: "2026-11-28T09:00:00Z",
      updated_at: "2026-11-28T11:00:00Z",
    });
    vi.spyOn(api, "getCustomer").mockResolvedValue({ id: "c1", display_name: "Client Synthétique" } as any);
    vi.spyOn(api, "getReservationDraftDocumentInstances").mockResolvedValue([
      { id: "d1", template_key: "titan.material_contract.v1", status: "generated" } as any,
    ]);
    vi.spyOn(api, "getPayments").mockResolvedValue([]);
    vi.spyOn(api, "getReservationDraftCloseoutSummary").mockRejectedValue(new Error("403"));
    vi.spyOn(api, "getReservationDraftLifecycle").mockRejectedValue(new Error("403"));
    vi.spyOn(api, "getReturnOperations").mockResolvedValue([]);
    vi.spyOn(api, "getDamageLossSettlements").mockResolvedValue([]);
    vi.spyOn(api, "getDamageLossSettlementExecutions").mockResolvedValue([]);
    vi.spyOn(api, "getInventoryItems").mockResolvedValue([]);

    const { unmount: unmountTitan } = render(
      <ReservationDetailPage param="draft-titan-403" onNavigate={vi.fn()} />,
    );
    const titanTl = await screen.findByTestId("lifecycle-timeline");
    expect(titanTl).toHaveTextContent(/Confirmation en attente — vérification nécessaire/i);
    expect(titanTl).not.toHaveTextContent(/Prérequis réunis/i);
    expect(within(titanTl).queryAllByRole("button")).toHaveLength(0);
    unmountTitan();

    // 2. Hahitantsoa Comptable with /lifecycle/ 403 across ready / blocked / failed preflight
    const baseHahiDraft: any = {
      id: "draft-hahi-403",
      public_reference: "H-403/2026",
      status: "draft",
      customer_id: "c1",
      customer_display_name: "Client Synthétique",
      event_name: "Mariage Synthétique",
      event_type: "wedding",
      rental_type: "bare",
      venue_name: "Salle principale",
      location_details: "",
      service_notes: "",
      space_rental_amount: "2500000.00",
      required_deposit_amount: "1000000.00",
      start_at: "2026-12-20T08:00:00Z",
      end_at: "2026-12-20T20:00:00Z",
      notes: "",
      lines: [],
      prerequisite_status: {
        contract: { truth_present: true, marker_present: true },
        deposit: { truth_present: true, marker_present: true },
      },
      created_at: "2026-11-28T09:00:00Z",
      updated_at: "2026-11-28T11:00:00Z",
    };
    vi.spyOn(api, "getHahitantsoaEventDraft").mockResolvedValue(baseHahiDraft);
    vi.spyOn(api, "getHahitantsoaEventDraftDocumentInstances").mockResolvedValue([
      { id: "hd1", template_key: "hahitantsoa.contract.v1", status: "generated" } as any,
    ]);
    vi.spyOn(api, "getHahitantsoaEventDraftPayments").mockResolvedValue([
      makePayment("1000000.00", "confirmed"),
    ]);
    vi.spyOn(api, "getHahitantsoaEventDrafts").mockResolvedValue([baseHahiDraft]);
    vi.spyOn(api, "getHahitantsoaCommercialTerms").mockResolvedValue(null as any);
    vi.spyOn(api, "getHahitantsoaEventDraftAmendmentRequests").mockResolvedValue([]);
    vi.spyOn(api, "getHahitantsoaEventDraftLifecycle").mockRejectedValue(new Error("403"));

    // 2a. Preflight ready -> "Prérequis réunis", 0 write buttons
    vi.spyOn(api, "getHahitantsoaEventDraftConfirmationPreflight").mockResolvedValue({
      event_draft_id: "draft-hahi-403",
      public_reference: "H-403/2026",
      status: "draft",
      can_confirm: true,
      blockers: [],
      active_line_count: 0,
      unavailable_line_count: 0,
      prerequisite_status: {
        contract: { status: "done", label: "Signé", truth_present: true, marker_present: true, source_id: "hd1", recorded_at: "2026-11-28T10:00:00Z" },
        deposit: { status: "done", label: "Reçu", truth_present: true, marker_present: true, source_id: "p1", recorded_at: "2026-11-28T11:00:00Z" },
        ready_for_confirmation: true,
      },
    });
    const { unmount: uHahiReady } = render(
      <HahitantsoaEventDraftDetailPage param="draft-hahi-403" onNavigate={vi.fn()} />,
    );
    const hahiReadyTl = await screen.findByTestId("lifecycle-timeline");
    expect(hahiReadyTl).toHaveTextContent(/Prérequis réunis — confirmation en attente d’un collègue habilité/i);
    expect(within(hahiReadyTl).queryAllByRole("button")).toHaveLength(0);
    uHahiReady();

    // 2b. Preflight blocked (venue conflict) -> same blocker, never "Prérequis réunis", 0 write buttons
    vi.spyOn(api, "getHahitantsoaEventDraftConfirmationPreflight").mockResolvedValue({
      event_draft_id: "draft-hahi-403",
      public_reference: "H-403/2026",
      status: "draft",
      can_confirm: false,
      blockers: ["venue_availability_conflict"],
      active_line_count: 0,
      unavailable_line_count: 0,
      prerequisite_status: {
        contract: { status: "done", label: "Signé", truth_present: true, marker_present: true, source_id: "hd1", recorded_at: "2026-11-28T10:00:00Z" },
        deposit: { status: "done", label: "Reçu", truth_present: true, marker_present: true, source_id: "p1", recorded_at: "2026-11-28T11:00:00Z" },
        ready_for_confirmation: true,
      },
    });
    const { unmount: uHahiBlocked } = render(
      <HahitantsoaEventDraftDetailPage param="draft-hahi-403" onNavigate={vi.fn()} />,
    );
    const hahiBlockedTl = await screen.findByTestId("lifecycle-timeline");
    expect(hahiBlockedTl).toHaveTextContent(/Confirmation bloquée — conflit de disponibilité de la salle/i);
    expect(hahiBlockedTl).not.toHaveTextContent(/Prérequis réunis/i);
    expect(within(hahiBlockedTl).queryAllByRole("button")).toHaveLength(0);
    uHahiBlocked();

    // 2c. Preflight rejected (null) + /lifecycle/ 403 -> neutral "Confirmation en attente — vérification nécessaire"
    vi.spyOn(api, "getHahitantsoaEventDraftConfirmationPreflight").mockRejectedValue(new Error("403"));
    render(<HahitantsoaEventDraftDetailPage param="draft-hahi-403" onNavigate={vi.fn()} />);
    const hahiUnknownTl = await screen.findByTestId("lifecycle-timeline");
    expect(hahiUnknownTl).toHaveTextContent(/Confirmation en attente — vérification nécessaire/i);
    expect(hahiUnknownTl).not.toHaveTextContent(/Prérequis réunis/i);
    expect(within(hahiUnknownTl).queryAllByRole("button")).toHaveLength(0);
  });

  it("explains waiting state cleanly for restricted profiles without write buttons even when lifecycle API returns null", () => {
    const { rerender } = render(
      <LifecycleTimeline
        summary={null}
        guidance={{
          hasGeneratedContract: false,
          contractSigned: false,
          depositReceived: false,
          draftStatus: "draft",
          canSensitiveWrite: false,
          canWriteFinancials: true,
          domainLabel: "Hahitantsoa",
        }}
      />,
    );
    expect(screen.getByText(/En attente de génération du contrat officiel/i)).toBeInTheDocument();
    expect(screen.getByText(/réservée à un collègue habilité du pôle commercial/i)).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();

    rerender(
      <LifecycleTimeline
        summary={null}
        guidance={{
          hasGeneratedContract: true,
          contractSigned: true,
          depositReceived: false,
          draftStatus: "draft",
          canSensitiveWrite: false,
          canWriteFinancials: true,
          domainLabel: "Hahitantsoa",
        }}
      />,
    );
    expect(screen.getByText(/Contrat signé — versement contractuel attendu/i)).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("uses generic loading title for UUID routes and resolves business reference once loaded (UX-05)", () => {
    const uuid = "f47ac10b-58cc-4372-a567-0e02b2c3d479";
    const { rerender } = render(
      <AppShell activeScope="reservation-detail" activeParam={`hahitantsoa:${uuid}`} onNavigate={vi.fn()}>
        <div>Dossier</div>
      </AppShell>,
    );
    const banner = screen.getByRole("banner");
    expect(banner).toHaveTextContent("Dossier Hahitantsoa en cours de chargement…");
    expect(banner).not.toHaveTextContent(uuid);

    rerender(
      <AppShell
        activeScope="reservation-detail"
        activeParam={`hahitantsoa:${uuid}`}
        routeHeaderOverride={{ title: "H-042/2026", breadcrumbLabel: "H-042/2026" }}
        onNavigate={vi.fn()}
      >
        <div>Dossier</div>
      </AppShell>,
    );
    expect(banner).toHaveTextContent("H-042/2026");
    expect(banner).not.toHaveTextContent(uuid);
  });
});

describe("Lot 3 — Input & form accessibility (UX-03 & secondary points)", () => {
  it("provides accessible search, clear button, full keyboard focus flow, labeled inputs, KYC explanation, and Continuer hint in CustomersPage", async () => {
    vi.spyOn(api, "getCustomers").mockResolvedValue([]);
    vi.spyOn(api, "getReservationDrafts").mockResolvedValue([]);
    vi.spyOn(api, "getHahitantsoaEventDrafts").mockResolvedValue([]);

    render(<CustomersPage onNavigate={vi.fn()} canSensitiveWrite />);

    // Search + accessible clear button
    const searchInput = await screen.findByLabelText(/Rechercher un client par nom, téléphone ou identifiant/i);
    fireEvent.change(searchInput, { target: { value: "Rakoto" } });
    const clearBtn = screen.getByRole("button", { name: "Effacer la recherche" });
    fireEvent.click(clearBtn);
    expect(searchInput).toHaveValue("");

    // Mobile table scroll region & hint (UX-06)
    const tableRegion = screen.getByRole("region", { name: /Tableau des clients et prospects — défilement horizontal disponible/i });
    expect(tableRegion).toHaveAttribute("tabindex", "0");
    expect(screen.getByTestId("customers-table-scroll-hint")).toBeInTheDocument();

    // Open client wizard -> focus moves to Step 1 heading, KYC is explained, all 5 steps visible
    const newClientBtn = screen.getByRole("button", { name: /Nouveau client/i });
    fireEvent.click(newClientBtn);
    const step1Heading = await screen.findByRole("heading", { name: /Étape 1 : Sélectionnez le type de client/i });
    expect(document.activeElement).toBe(step1Heading);
    expect(screen.getByText(/vérification d'identité et pièces contractuelles obligatoires/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Résumé/i })).toBeInTheDocument();

    // Advance to Step 2 -> focus moves to Step 2 heading, all inputs labeled, Continuer disabled with explanation
    fireEvent.click(screen.getByRole("button", { name: "Continuer" }));
    const step2Heading = await screen.findByRole("heading", { name: /Étape 2 : Identité \/ Coordonnées/i });
    expect(document.activeElement).toBe(step2Heading);

    const nameInput = screen.getByLabelText(/Nom complet/i);
    expect(nameInput).toHaveAttribute("aria-required", "true");
    expect(screen.getByLabelText(/Civilité/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Téléphone/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Email/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Adresse/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Date de naissance/i)).toBeInTheDocument();

    const continueBtn = screen.getByRole("button", { name: "Continuer" });
    expect(continueBtn).toBeDisabled();
    expect(continueBtn).toHaveAttribute("aria-describedby", "wizard-step2-required-hint");
    expect(screen.getByText(/Renseignez le champ obligatoire « Nom complet »/i)).toBeInTheDocument();

    fireEvent.change(nameInput, { target: { value: "Rakoto Test" } });
    expect(continueBtn).not.toBeDisabled();

    // Return to list -> focus restores to Nouveau client button
    fireEvent.click(screen.getByRole("button", { name: /Retour à la liste des clients/i }));
    await waitFor(() => {
      expect(document.activeElement).toBe(screen.getByRole("button", { name: /Nouveau client/i }));
    });
  });

  it("gives distinct contextual accessible names to preparation quantity inputs (UX-03)", async () => {
    vi.spyOn(api, "getReservationDrafts").mockResolvedValue([
      {
        id: "draft-prep-1",
        public_reference: "T-099/2026",
        status: "confirmed",
        customer_id: "cust-1",
        customer_display_name: "Client Prep",
        start_at: "2026-12-01T08:00:00Z",
        end_at: "2026-12-01T18:00:00Z",
        notes: "",
        lines: [
          {
            id: "line-1",
            inventory_item_id: "art-1",
            inventory_item_name: "Chaise Chiavari",
            inventory_item_kind: "article",
            quantity: 50,
            unit_rental_price: "5000",
            notes: "",
          },
          {
            id: "line-2",
            inventory_item_id: "art-2",
            inventory_item_name: "Table ronde 10p",
            inventory_item_kind: "material",
            quantity: 10,
            unit_rental_price: "20000",
            notes: "",
          },
        ],
        contract_signed_at: "2026-11-20T10:00:00Z",
        contract_signed_by_id: "u1",
        required_deposit_received_at: "2026-11-20T11:00:00Z",
        required_deposit_received_by_id: "u1",
        confirmed_at: "2026-11-20T12:00:00Z",
        confirmed_by_id: "u1",
        cancelled_at: null,
        cancelled_by_id: null,
        created_at: "2026-11-20T09:00:00Z",
        updated_at: "2026-11-20T12:00:00Z",
      },
    ]);
    vi.spyOn(api, "getInventoryItems").mockResolvedValue([
      { id: "art-1", name: "Chaise Chiavari", stock_summary: { available_stock: 40 } } as any,
      { id: "art-2", name: "Table ronde 10p", stock_summary: { available_stock: 15 } } as any,
    ]);
    vi.spyOn(api, "getLogisticsEvents").mockResolvedValue([]);

    render(<StockPreparationPage onNavigate={vi.fn()} />);

    const chairInput = await screen.findByLabelText(/Quantité préparée pour Chaise Chiavari — dossier T-099\/2026 \(demandé : 50, disponible : 40\)/i);
    const tableInput = screen.getByLabelText(/Quantité préparée pour Table ronde 10p — dossier T-099\/2026 \(demandé : 10, disponible : 15\)/i);
    expect(chairInput).not.toBe(tableInput);
    expect(screen.getByRole("button", { name: /Remplacer l’article Chaise Chiavari/i })).toBeInTheDocument();
  });
});

describe("Lot 4 — Mobile report categories & navigation landmarks (UX-04, UX-07)", () => {
  it("renders visible mobile labels, explicit aria-labels, and aria-pressed state on report categories", async () => {
    vi.spyOn(api, "getReportCategory").mockResolvedValue({
      category: "reservations",
      period: "month",
      kpis: [],
      series: [],
      breakdown: [],
    } as any);

    render(<ReportsDashboard onNavigate={vi.fn()} />);

    const reservationsBtn = await screen.findByRole("button", { name: "Réservations" });
    const paymentsBtn = screen.getByRole("button", { name: "Paiements" });
    const salesBtn = screen.getByRole("button", { name: "Ventes & Facturation" });

    expect(reservationsBtn).toHaveAttribute("aria-pressed", "true");
    expect(paymentsBtn).toHaveAttribute("aria-pressed", "false");
    // Mobile short label exists without hidden class blocking <640px
    expect(salesBtn.querySelector("span.sm\\:hidden")).toHaveTextContent("Ventes");
    expect(paymentsBtn.querySelector("span.sm\\:hidden")).toHaveTextContent("Paiements");
  });

  it("exposes accessible topbar controls and clear disabled state on header Nouvelle réservation outside dashboard", () => {
    render(
      <AppShell activeScope="reservations" onNavigate={vi.fn()}>
        <div>Content</div>
      </AppShell>,
    );

    expect(screen.getByRole("button", { name: /Activer le thème sombre/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Notifications/i })).toBeInTheDocument();

    const disabledShortcut = screen.getByRole("button", { name: /Nouvelle réservation/i });
    expect(disabledShortcut).toBeDisabled();
    expect(disabledShortcut).toHaveAttribute("aria-disabled", "true");
    expect(disabledShortcut.getAttribute("title")).toMatch(/Tableau de bord/i);
  });
});
