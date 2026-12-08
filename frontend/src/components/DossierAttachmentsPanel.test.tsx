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
    const targets = vi.spyOn(api, "getContractScanTargets").mockResolvedValue([]);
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
      targets.mockRestore();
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
