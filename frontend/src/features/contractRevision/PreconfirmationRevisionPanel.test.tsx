import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import {
  abandonPreconfirmationProposal,
  createPreconfirmationProposal,
  getPreconfirmationRevision,
  type PreconfirmationProposal,
} from "../../api";
import { PreconfirmationRevisionPanel } from "./PreconfirmationRevisionPanel";

vi.mock("../../api", () => ({
  getPreconfirmationRevision: vi.fn(),
  createPreconfirmationProposal: vi.fn(),
  abandonPreconfirmationProposal: vi.fn(),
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
