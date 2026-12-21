import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import AuditPage from "./AuditPage";

vi.mock("../api", () => ({
  getAuditEventsPage: vi.fn(),
}));

import { getAuditEventsPage } from "../api";

const mockGetAuditEventsPage = vi.mocked(getAuditEventsPage);

describe("AuditPage", () => {
  it("presents paginated events with readable author, severity, and detail dialog", async () => {
    mockGetAuditEventsPage.mockResolvedValue({
      count: 60,
      page: 1,
      page_size: 50,
      total_pages: 2,
      results: [
        {
          id: "audit-1",
          actor_id: "1",
          actor_username: "ando",
          actor_display_name: "Ando R.",
          action: "document.instance_pdf_generated",
          target_type: "document_instance",
          target_id: "document-1",
          metadata: { outcome: "Succès", severity: "high", public_reference: "H-013/2026" },
          created_at: "2026-07-22T08:00:00Z",
        },
      ],
    });

    render(<AuditPage onNavigate={vi.fn()} />);

    await waitFor(() => expect(screen.getByText("PDF généré")).toBeInTheDocument());

    expect(screen.getByText("Ando R.")).toBeInTheDocument();
    expect(screen.getByText("Succès")).toBeInTheDocument();
    expect(screen.getByText("Élevée")).toBeInTheDocument();
    expect(screen.getByText("document_instance · H-013/2026")).toBeInTheDocument();
    expect(screen.getByText("60 événement(s) — Page 1 / 2")).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Événements du journal d'audit" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Voir" }));
    expect(screen.getByRole("dialog", { name: "Détails de l'événement d'audit" })).toBeInTheDocument();
    expect(screen.getByText("document.instance_pdf_generated")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Fermer" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Suivant" }));
    await waitFor(() =>
      expect(mockGetAuditEventsPage).toHaveBeenLastCalledWith(
        expect.objectContaining({ page: 2, page_size: 50 }),
        expect.anything(),
      ),
    );
  });

  it("falls back to Système when actor is null and keeps loading accessible", async () => {
    mockGetAuditEventsPage.mockReturnValueOnce(new Promise(() => {}));
    const { unmount } = render(<AuditPage onNavigate={vi.fn()} />);
    expect(screen.getByText("Chargement des événements d'audit...")).toBeInTheDocument();
    unmount();

    mockGetAuditEventsPage.mockResolvedValueOnce({
      count: 1,
      page: 1,
      page_size: 50,
      total_pages: 1,
      results: [
        {
          id: "audit-sys",
          actor_id: null,
          action: "identity.role_assigned",
          target_type: "user",
          target_id: "user-1",
          metadata: {},
          created_at: "2026-07-22T08:00:00Z",
        },
      ],
    });
    render(<AuditPage onNavigate={vi.fn()} />);
    await waitFor(() => expect(screen.getByText("Système")).toBeInTheDocument());
  });
});
