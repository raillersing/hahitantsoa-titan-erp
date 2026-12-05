import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import * as api from "../api";
import AttachmentLibrary from "./AttachmentLibrary";

describe("AttachmentLibrary", () => {
  it("loads only when opened and filters by business scope", async () => {
    const fetchLibrary = vi.spyOn(api, "getAttachmentLibrary").mockResolvedValue({
      count: 1,
      results: [{
        id: "attachment-1", customer_id: "customer-1", customer_name: "Client test",
        dossier_reference: "T-123", reservation_draft_id: "draft-1",
        hahitantsoa_event_draft_id: null, category: "Autre", label: "",
        original_name: "annexe.pdf", content_type: "application/pdf",
        size_bytes: 1024, sha256: "checksum", created_at: "2026-12-05T10:00:00Z",
      }],
    });
    const navigate = vi.fn();
    try {
      render(<AttachmentLibrary onNavigate={navigate} />);
      expect(fetchLibrary).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: /Bibliothèque des pièces jointes/ }));
      expect(await screen.findByText("annexe.pdf")).toBeInTheDocument();
      fireEvent.change(screen.getByLabelText("Origine de la pièce jointe"), { target: { value: "titan" } });
      await waitFor(() => expect(fetchLibrary).toHaveBeenLastCalledWith(
        { scope: "titan", category: "", search: "", offset: 0 }, expect.any(AbortSignal),
      ));
      fireEvent.click(await screen.findByRole("button", { name: "Voir le dossier" }));
      expect(navigate).toHaveBeenCalledWith("reservation-detail", "titan:draft-1");
    } finally {
      fetchLibrary.mockRestore();
    }
  });
});
