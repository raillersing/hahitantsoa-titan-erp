import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import * as api from "../api";
import type { UploadedAttachment } from "../types";
import { DossierAttachmentsPanel } from "./DossierAttachmentsPanel";

const attachment: UploadedAttachment = {
  id: "a1", customer_id: "c1", reservation_draft_id: "t1",
  hahitantsoa_event_draft_id: null, category: "CIN", original_name: "client-titan.pdf",
  content_type: "application/pdf", size_bytes: 100, sha256: "checksum",
  created_at: "2026-12-05T10:00:00Z",
};

describe("DossierAttachmentsPanel", () => {
  it("does not display attachments from a previous dossier when the new request fails", async () => {
    const list = vi.spyOn(api, "getDossierAttachments")
      .mockResolvedValueOnce([attachment]).mockRejectedValueOnce(new Error("Unavailable"));
    try {
      const { rerender } = render(<DossierAttachmentsPanel domain="titan" dossierId="t1" customerId="c1" canWrite />);
      fireEvent.click(screen.getByRole("button", { name: /Pièces jointes du dossier/ }));
      expect(await screen.findByText("client-titan.pdf")).toBeInTheDocument();
      rerender(<DossierAttachmentsPanel domain="hahitantsoa" dossierId="h1" customerId="c2" canWrite />);
      expect(screen.queryByText("client-titan.pdf")).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: /Pièces jointes du dossier/ }));
      expect(await screen.findByRole("alert")).toHaveTextContent("Impossible de charger");
      expect(screen.queryByText("client-titan.pdf")).not.toBeInTheDocument();
      expect(list).toHaveBeenLastCalledWith("hahitantsoa", "h1", expect.any(AbortSignal));
    } finally {
      list.mockRestore();
    }
  });

  it("aborts a pending private download when the dossier changes", async () => {
    const list = vi.spyOn(api, "getDossierAttachments").mockResolvedValue([attachment]);
    const download = vi.spyOn(api, "downloadAttachment").mockImplementation(
      (_id, signal) => new Promise<Blob>((_resolve, reject) => {
        signal?.addEventListener("abort", () => reject(new Error("Aborted")));
      }),
    );
    try {
      const { rerender } = render(<DossierAttachmentsPanel domain="titan" dossierId="t1" canWrite={false} />);
      fireEvent.click(screen.getByRole("button", { name: /Pièces jointes du dossier/ }));
      await screen.findByText("client-titan.pdf");
      fireEvent.click(screen.getByRole("button", { name: "Aperçu" }));
      await waitFor(() => expect(download).toHaveBeenCalledTimes(1));
      const signal = download.mock.calls[0][1];
      expect(signal?.aborted).toBe(false);
      rerender(<DossierAttachmentsPanel domain="hahitantsoa" dossierId="h1" canWrite={false} />);
      expect(signal?.aborted).toBe(true);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      expect(screen.queryByText("client-titan.pdf")).not.toBeInTheDocument();
    } finally {
      list.mockRestore();
      download.mockRestore();
    }
  });
});

it.each(["titan", "hahitantsoa"] as const)("replaces the exact unsigned %s proposal with an explicit reason", async (domain) => {
  const list = vi.spyOn(api, "getDossierAttachments").mockResolvedValue([]);
  const targets = vi.spyOn(api, "getContractScanTargets")
    .mockResolvedValueOnce([{ proposal_id: "p1", revision: 1, document_reference: "V1", can_request_initial_replacement: true }])
    .mockResolvedValueOnce([{ proposal_id: "p2", revision: 1, document_reference: "V1-b", can_request_initial_replacement: true }]);
  const replace = vi.spyOn(api, "prepareInitialContractProposal")
    .mockResolvedValue({ proposal_id: "p2", revision: 1, proposal_sha256: "digest" });
  const refresh = vi.fn().mockResolvedValue(undefined);
  try {
    render(<DossierAttachmentsPanel domain={domain} dossierId="draft" canWrite canReplaceInitial onReplaced={refresh} />);
    fireEvent.click(screen.getByRole("button", { name: /Pièces jointes du dossier/ }));
    const button = await screen.findByRole("button", { name: "Remplacer le contrat non signé" });
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Motif de remplacement du contrat V1"), { target: { value: "  Modification demandée  " } });
    fireEvent.click(button);
    expect(await screen.findByText(/Contrat remplacé/)).toBeInTheDocument();
    expect(replace).toHaveBeenCalledExactlyOnceWith(domain, "draft", {
      replace_proposal_id: "p1",
      replacement_reason: "Modification demandée",
    }, expect.any(AbortSignal));
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect(await screen.findByLabelText("Motif de remplacement du contrat V1-b")).toHaveValue("");
  } finally {
    list.mockRestore();
    targets.mockRestore();
    replace.mockRestore();
  }
});

it.each(["titan", "hahitantsoa"] as const)("prepares the %s versioned initial contract from the latest issued proforma", async (domain) => {
  const list = vi.spyOn(api, "getDossierAttachments").mockResolvedValue([]);
  const targets = vi.spyOn(api, "getContractScanTargets").mockResolvedValue([]);
  const workflow = vi.spyOn(api, "getContractWorkflow").mockResolvedValue({
    amendment_mode: "legacy", initial_proposal_enabled: true, has_bound_contract: false, effective_revision: null,
  });
  const prepare = vi.spyOn(api, "prepareInitialContractProposal").mockResolvedValue({
    proposal_id: "p1", revision: 1, proposal_sha256: "digest",
  });
  const proforma = (id: string, created_at: string) => ({
    id, document_reference: id, created_at, status: "issued",
    template_key: `${domain}.proforma.v1`, valid_until: "2099-01-01T00:00:00Z",
  } as import("../types").DocumentInstance);
  try {
    render(<DossierAttachmentsPanel domain={domain} dossierId="draft" canWrite canReplaceInitial
      documents={[proforma("PF-courant", "2026-12-02T00:00:00Z"), proforma("PF-ancien", "2026-12-01T00:00:00Z")]} />);
    fireEvent.click(screen.getByRole("button", { name: /Pièces jointes du dossier/ }));
    fireEvent.click(await screen.findByRole("button", { name: /Préparer le contrat initial.*PF-courant/ }));
    expect(await screen.findByText(/Contrat initial préparé/)).toBeInTheDocument();
    expect(prepare).toHaveBeenCalledExactlyOnceWith(domain, "draft", { proforma_id: "PF-courant" }, expect.any(AbortSignal));
  } finally {
    list.mockRestore();
    targets.mockRestore();
    workflow.mockRestore();
    prepare.mockRestore();
  }
});

it("recharges les révisions sans fermer la revue du scan en cours", async () => {
  const list = vi.spyOn(api, "getDossierAttachments").mockResolvedValue([attachment]);
  const first = { proposal_id: "p1", revision: 1, document_reference: "V1" };
  const second = { proposal_id: "p2", revision: 2, document_reference: "V2" };
  const targets = vi.spyOn(api, "getContractScanTargets")
    .mockResolvedValueOnce([first])
    .mockResolvedValueOnce([first, second]);
  const pending = {
    id: "amendment",
    contract_revision: { proposal_id: "p2", state: "proposed" },
  } as import("../types").DocumentInstance;
  try {
    const { rerender } = render(<DossierAttachmentsPanel domain="titan" dossierId="draft" canWrite documents={[]} />);
    fireEvent.click(screen.getByRole("button", { name: /Pièces jointes du dossier/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Examiner comme contrat signé" }));
    expect(screen.getByRole("heading", { name: "Revue du contrat signé sur papier" })).toBeInTheDocument();
    rerender(<DossierAttachmentsPanel domain="titan" dossierId="draft" canWrite documents={[pending]} />);
    expect(await screen.findByRole("option", { name: "V2 — V2" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Revue du contrat signé sur papier" })).toBeInTheDocument();
  } finally {
    list.mockRestore();
    targets.mockRestore();
  }
});
