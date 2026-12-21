import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import {
  abandonPreconfirmationProposal,
  createPreconfirmationProposal,
  createPreconfirmationTitanSignRequest,
  getPreconfirmationRevision,
  issuePreconfirmationProposal,
  type PreconfirmationProposal,
} from "../../api";
import { PreconfirmationRevisionPanel } from "./PreconfirmationRevisionPanel";

vi.mock("../../api", () => ({
  getPreconfirmationRevision: vi.fn(),
  createPreconfirmationProposal: vi.fn(),
  abandonPreconfirmationProposal: vi.fn(),
  issuePreconfirmationProposal: vi.fn(),
  createPreconfirmationTitanSignRequest: vi.fn(),
  preconfirmationPreviewUrl: (scope: string, dossier: string, id: string) =>
    `/api/v1/documents/preconfirmation/${scope}/${dossier}/${id}/preview.pdf`,
  preconfirmationIssuedPdfUrl: (scope: string, dossier: string, id: string) =>
    `/api/v1/documents/preconfirmation/${scope}/${dossier}/${id}/issued.pdf`,
  ApiError: class ApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
    }
  },
}));

afterEach(() => vi.resetAllMocks());

it.each(["titan", "hahitantsoa"] as const)("prepares and abandons a proposal from %s", async (scope) => {
  const existing = {
    eligible: true,
    previous_document_id: "contract",
    lines: [{ item_id: "item", name: "Couverts", quantity: 301 }],
    proposals: [],
  };
  const active: PreconfirmationProposal = {
    id: "proposal", previous_document_id: "contract", reason: "Stock actualisé",
    state: "active", replacement_id: null, requested_lines: { item: 300 },
  };
  const abandoned: PreconfirmationProposal = { ...active, state: "abandoned" };
  vi.mocked(getPreconfirmationRevision)
    .mockResolvedValueOnce(existing)
    .mockResolvedValueOnce({ ...existing, proposals: [active] })
    .mockResolvedValueOnce({ ...existing, proposals: [abandoned] });
  vi.mocked(createPreconfirmationProposal).mockResolvedValue(active);
  vi.mocked(abandonPreconfirmationProposal).mockResolvedValue(abandoned);
  render(<PreconfirmationRevisionPanel scope={scope} dossierId="dossier" />);
  fireEvent.click(await screen.findByRole("button", { name: "Réviser le contrat" }));
  fireEvent.change(screen.getByRole("spinbutton", { name: /Couverts/ }), { target: { value: "300" } });
  fireEvent.change(screen.getByRole("textbox", { name: "Motif" }), { target: { value: active.reason } });
  fireEvent.click(screen.getByRole("button", { name: "Enregistrer la proposition" }));
  expect(await screen.findByText("En préparation · Stock actualisé")).toBeVisible();
  expect(createPreconfirmationProposal).toHaveBeenCalledWith(scope, "dossier", expect.objectContaining({
    previous_document_id: "contract", lines: [{ item_id: "item", quantity: 300 }],
  }));
  fireEvent.click(screen.getByRole("button", { name: "Réviser le contrat" }));
  expect(screen.getByRole("spinbutton", { name: /Couverts/ })).toHaveValue(300);
  fireEvent.change(screen.getByRole("textbox", { name: "Motif" }), { target: { value: "Abandon" } });
  fireEvent.click(screen.getByRole("button", { name: "Abandonner la proposition" }));
  await waitFor(() => expect(screen.getByText("Abandonnée · Stock actualisé")).toBeVisible());
  expect(abandonPreconfirmationProposal).toHaveBeenCalledWith(scope, "dossier", "proposal", "Abandon");
});

it.each(["titan", "hahitantsoa"] as const)("issues definitive PDF, creates TitanSign request, and reflects applied revision from %s", async (scope) => {
  const onTarget = vi.fn();
  const onApplied = vi.fn();
  const base = {
    eligible: true,
    titansign_enabled: true,
    previous_document_id: "contract",
    lines: [{ item_id: "item", name: "Couverts", quantity: 301 }],
  };
  const active: PreconfirmationProposal = {
    id: "proposal",
    previous_document_id: "contract",
    reason: "Capacité 300",
    state: "active",
    replacement_id: null,
    requested_lines: { item: 300 },
    has_preview: true,
    proposed_terms: { total_amount: "3000.00", required_deposit_amount: scope === "titan" ? "750.00" : "3000.00" },
    previous_terms: { total_amount: "3010.00", required_deposit_amount: scope === "titan" ? "752.50" : "3010.00" },
  };
  const issued: PreconfirmationProposal = {
    ...active,
    state: "issued",
    issuance: {
      id: "issuance-1",
      document_id: "doc-rev-1",
      document_reference: "CT-REV-1",
      pdf_sha256: "a".repeat(64),
      snapshot_sha256: "b".repeat(64),
      pdf_size_bytes: 12345,
      valid_until: "2026-12-28T00:00:00Z",
      issued_at: "2026-12-21T10:00:00Z",
      titansign_request: null,
    },
  };
  const issuedWithReq: PreconfirmationProposal = {
    ...issued,
    issuance: {
      ...issued.issuance!,
      titansign_request: {
        request_id: "req-1",
        revision_id: "rev-1",
        state: "ready",
        expires_at: "2026-12-28T00:00:00Z",
      },
    },
  };
  const applied: PreconfirmationProposal = {
    ...issuedWithReq,
    state: "applied",
    application: {
      id: "app-1",
      operation_id: "op-1",
      provider: "titansign_native_visual",
      proof_id: "proof-1",
      signed_pdf_sha256: "c".repeat(64),
      previous_contract_sha256: "d".repeat(64),
      titansign_request_id: "req-1",
      titansign_outbox_event_id: "proof-1",
      applied_at: "2026-12-21T10:05:00Z",
    },
  };

  vi.mocked(getPreconfirmationRevision)
    .mockResolvedValueOnce({ ...base, proposals: [active] })
    .mockResolvedValueOnce({ ...base, proposals: [issued] })
    .mockResolvedValueOnce({ ...base, proposals: [issuedWithReq] })
    .mockResolvedValueOnce({ ...base, proposals: [applied] });
  vi.mocked(issuePreconfirmationProposal).mockResolvedValue(issued);
  vi.mocked(createPreconfirmationTitanSignRequest).mockResolvedValue({
    request_id: "req-1",
    revision_id: "rev-1",
    state: "ready",
    expires_at: "2026-12-28T00:00:00Z",
  });

  render(
    <PreconfirmationRevisionPanel
      scope={scope}
      dossierId="dossier"
      onSignatureTargetChanged={onTarget}
      onRevisionApplied={onApplied}
    />,
  );

  fireEvent.click(await screen.findByRole("button", { name: "Émettre le contrat définitif" }));
  await waitFor(() => expect(issuePreconfirmationProposal).toHaveBeenCalledWith(scope, "dossier", "proposal"));
  expect(await screen.findByText(/Contrat révisé émis — signature requise/)).toBeVisible();
  expect(screen.getByRole("link", { name: "Télécharger le contrat révisé (PDF)" })).toHaveAttribute(
    "href",
    `/api/v1/documents/preconfirmation/${scope}/dossier/proposal/issued.pdf`,
  );
  expect(onTarget).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole("button", { name: "Créer la demande TitanSign" }));
  await waitFor(() => expect(createPreconfirmationTitanSignRequest).toHaveBeenCalledWith(scope, "dossier", "proposal"));
  expect(await screen.findByText("Demande TitanSign : ready")).toBeVisible();
  expect(onTarget).toHaveBeenCalledTimes(2);

  fireEvent.click(screen.getByRole("button", { name: "Actualiser le statut" }));
  expect(await screen.findByText(/Signé et appliqué \(titansign_native_visual\)/)).toBeVisible();
  expect(onApplied).toHaveBeenCalledTimes(1);
});
