import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { ContractScanReviewPanel, projectFinancialDisplay } from "./ContractScanReviewPanel";

const target = { proposal_id: "p1", revision: 1, document_reference: "CT-1" };
const comparison: api.ContractScanComparison = {
  proposal_id: "p1", revision: 1, proposal_sha256: "a".repeat(64),
  unsigned_document_id: "d1", unsigned_pdf_sha256: "b".repeat(64),
  attachment_id: "a1", scan_sha256: "c".repeat(64), scan_size_bytes: 42,
  can_review: true, review_id: null, review_status: "pending",
  can_apply_initial: false, can_apply_amendment: false, application_receipt_id: null,
};

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("ContractScanReviewPanel", () => {
  it("requires exact files and explicit checks for approval; allows motivated rejection", async () => {
    vi.spyOn(api, "getContractScanComparison").mockResolvedValue(comparison);
    const submit = vi.spyOn(api, "submitContractScanReview").mockResolvedValue({
      ...comparison, can_review: false, review_id: "r1", review_status: "rejected",
    });
    render(<ContractScanReviewPanel domain="titan" dossierId="t1" attachmentId="a1" targets={[target]} onClose={() => {}} />);
    fireEvent.change(screen.getByLabelText("Version contractuelle"), { target: { value: "p1" } });
    await screen.findByText("État : En attente de revue");
    const approve = screen.getByRole("button", { name: "Approuver le scan" });
    expect(approve).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Motif de la décision"), { target: { value: "Page manquante" } });
    expect(approve).toBeDisabled();
    expect(screen.getByLabelText("J'ai comparé toutes les pages.")).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Rejeter le scan" }));
    await screen.findByText("État : Rejeté");
    expect(submit).toHaveBeenCalledWith("titan", "t1", comparison, {
      approved: false, compared_all_pages: false, signer_identity_checked: false, review_note: "Page manquante",
    }, expect.any(AbortSignal));
  });

  it("rejects a downloaded PDF with different bytes and keeps approval disabled", async () => {
    vi.spyOn(api, "getContractScanComparison").mockResolvedValue(comparison);
    const blob = new Blob(["wrong PDF"], { type: "application/pdf" });
    Object.defineProperty(blob, "arrayBuffer", {
      value: async () => new Uint8Array([1, 2, 3]).buffer,
    });
    vi.spyOn(api, "getDocumentInstancePdfBlob").mockResolvedValue(blob);
    vi.stubGlobal("crypto", { subtle: { digest: vi.fn().mockResolvedValue(new Uint8Array(32).buffer) } });
    render(<ContractScanReviewPanel domain="titan" dossierId="t1" attachmentId="a1" targets={[target]} onClose={() => {}} />);
    fireEvent.change(screen.getByLabelText("Version contractuelle"), { target: { value: "p1" } });
    await screen.findByText("État : En attente de revue");
    fireEvent.click(screen.getByRole("button", { name: /Télécharger le contrat original/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("ne correspond pas");
    expect(screen.getByRole("button", { name: "Approuver le scan" })).toBeDisabled();
    expect(screen.getByLabelText("J'ai comparé toutes les pages.")).toBeDisabled();
  });

  it("applies an approved initial contract explicitly without conflating approval and payment", async () => {
    vi.spyOn(api, "getContractScanComparison").mockResolvedValue({
      ...comparison, can_review: false, review_id: "r1", review_status: "approved", can_apply_initial: true,
    });
    const apply = vi.spyOn(api, "applyInitialPaperContract").mockResolvedValue({
      receipt_id: "receipt1", proposal_id: "p1", revision: 1, status: "contract_applied",
    });
    render(<ContractScanReviewPanel domain="titan" dossierId="t1" attachmentId="a1" targets={[target]} onClose={() => {}} />);
    fireEvent.change(screen.getByLabelText("Version contractuelle"), { target: { value: "p1" } });
    const button = await screen.findByRole("button", { name: "Appliquer le contrat initial" });
    expect(apply).not.toHaveBeenCalled();
    fireEvent.click(button);
    expect(await screen.findByText(/Contrat appliqué\. L'acompte/)).toBeInTheDocument();
    expect(apply).toHaveBeenCalledWith("titan", "t1", "p1", "r1", expect.any(AbortSignal));
    expect(screen.queryByRole("button", { name: "Appliquer le contrat initial" })).not.toBeInTheDocument();
  });

  it("uses the signed amendment application route for V2", async () => {
    const version = { ...target, revision: 2 };
    vi.spyOn(api, "getContractScanComparison").mockResolvedValue({
      ...comparison, revision: 2, can_review: false, review_id: "r2",
      review_status: "approved", can_apply_amendment: true,
    });
    const apply = vi.spyOn(api, "applyPaperAmendment").mockResolvedValue({
      receipt_id: "receipt2", proposal_id: "p1", revision: 2, status: "contract_applied",
    });
    const onApplied = vi.fn();
    render(<ContractScanReviewPanel domain="hahitantsoa" dossierId="h1" attachmentId="a1" targets={[version]} onClose={() => {}} onApplied={onApplied} />);
    fireEvent.change(screen.getByLabelText("Version contractuelle"), { target: { value: "p1" } });
    fireEvent.click(await screen.findByRole("button", { name: "Appliquer l'avenant signé" }));
    expect(await screen.findByText(/Avenant appliqué/)).toBeInTheDocument();
    await waitFor(() => expect(onApplied).toHaveBeenCalledTimes(1));
    expect(apply).toHaveBeenCalledWith("hahitantsoa", "h1", "p1", "r2", expect.any(AbortSignal));
  });

  it("hides decisions from the uploader and clears previous dossier state", async () => {
    const load = vi.spyOn(api, "getContractScanComparison").mockResolvedValue({ ...comparison, can_review: false });
    const props = { domain: "titan" as const, dossierId: "t1", attachmentId: "a1", targets: [target], onClose: () => {} };
    const { rerender } = render(<ContractScanReviewPanel {...props} />);
    fireEvent.change(screen.getByLabelText("Version contractuelle"), { target: { value: "p1" } });
    await screen.findByText("Une autre personne autorisée doit examiner ce scan.");
    expect(screen.queryByRole("button", { name: "Approuver le scan" })).not.toBeInTheDocument();
    rerender(<ContractScanReviewPanel {...props} domain="hahitantsoa" dossierId="h1" attachmentId="a2" />);
    expect(screen.queryByText("État : En attente de revue")).not.toBeInTheDocument();
    await waitFor(() => expect(load.mock.calls[0][4]?.aborted).toBe(true));
  });

  it.each(["titan", "hahitantsoa"] as const)("keeps the applied receipt when %s refresh fails", async (domain) => {
    vi.spyOn(api, "getContractScanComparison").mockResolvedValue({
      ...comparison, revision: 2, can_review: false, review_id: "r2",
      review_status: "approved", can_apply_amendment: true,
    });
    const apply = vi.spyOn(api, "applyPaperAmendment").mockResolvedValue({
      receipt_id: "receipt2", proposal_id: "p1", revision: 2, status: "contract_applied",
    });
    const refresh = vi.fn().mockRejectedValue(new Error("network failure"));
    render(<ContractScanReviewPanel domain={domain} dossierId="dossier" attachmentId="a1"
      targets={[{ ...target, revision: 2 }]} onClose={() => {}} onApplied={refresh} />);
    fireEvent.change(screen.getByLabelText("Version contractuelle"), { target: { value: "p1" } });
    fireEvent.click(await screen.findByRole("button", { name: "Appliquer l'avenant signé" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Contrat appliqué. Actualisation du dossier incomplète");
    expect(screen.getByText(/Avenant appliqué/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Appliquer l'avenant signé" })).not.toBeInTheDocument();
    expect(apply).toHaveBeenCalledTimes(1);
    expect(refresh).toHaveBeenCalledWith(expect.any(AbortSignal), { proposal_id: "p1", revision: 2 });
  });

  it("uses only a coherent backend projection and does not deduct pending refunds", () => {
    const projection = {"effective_contract_total":"100000.00","live_dossier_total":"100000.00","proposed_total":"125000.00","commercial_received":"110000.00","executed_commercial_refunds":"10000.00","commercial_net":"100000.00","pending_billing_refunds":"5000.00","projected_remaining_due":"25000.00","projected_overpayment":"0.00","caution_received":"20000.00","night_security_received":"10000.00","requires_review":false};
    expect(projectFinancialDisplay(projection)).toMatchObject({ state: "ready", values: { commercial_net: "100000.00", projected_remaining_due: "25000.00" } });
    expect(projectFinancialDisplay({ ...projection, requires_review: true }).state).toBe("review");
    expect(projectFinancialDisplay({ ...projection, projected_remaining_due: "20000.00" }).state).toBe("review");
    expect(projectFinancialDisplay(null).state).toBe("unavailable");
  });

  it("requires a fresh review after an uncertain application outcome", async () => {
    const approved = { ...comparison, revision: 2, can_review: false, review_id: "r2", review_status: "approved" as const, can_apply_amendment: true };
    const load = vi.spyOn(api, "getContractScanComparison").mockResolvedValueOnce(approved)
      .mockResolvedValueOnce({ ...approved, can_apply_amendment: false, application_receipt_id: "receipt2" });
    const apply = vi.spyOn(api, "applyPaperAmendment").mockRejectedValue(new Error("connection lost"));
    render(<ContractScanReviewPanel domain="titan" dossierId="t1" attachmentId="a1" targets={[{ ...target, revision: 2 }]} onClose={() => {}} />);
    fireEvent.change(screen.getByLabelText("Version contractuelle"), { target: { value: "p1" } });
    fireEvent.click(await screen.findByRole("button", { name: "Appliquer l'avenant signé" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Résultat d'application inconnu");
    expect(screen.queryByRole("button", { name: "Appliquer l'avenant signé" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Recharger la revue" }));
    expect(await screen.findByText("Avenant appliqué.")).toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(2);
    expect(apply).toHaveBeenCalledTimes(1);
  });
});
