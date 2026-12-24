import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import { generateInitialContractRespectingWorkflow } from "./contractGeneration";
import type { DocumentInstance } from "./types";

function makeDoc(overrides: Partial<DocumentInstance>): DocumentInstance {
  return {
    id: "doc-1",
    template_key: "hahitantsoa.proforma.v1",
    status: "issued",
    created_at: "2026-12-24T12:00:00Z",
    valid_until: "2099-01-01T00:00:00Z",
    ...overrides,
  } as DocumentInstance;
}

describe("generateInitialContractRespectingWorkflow", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("uses prepareInitialContractProposal with the latest valid issued proforma when enabled", async () => {
    vi.spyOn(api, "getContractWorkflow").mockResolvedValue({
      amendment_mode: "legacy",
      initial_proposal_enabled: true,
      has_bound_contract: false,
      effective_revision: null,
    });
    const prepare = vi.spyOn(api, "prepareInitialContractProposal").mockResolvedValue({
      proposal_id: "prop-1",
      revision: 1,
      proposal_sha256: "a".repeat(64),
    });
    const legacyGenerate = vi.fn();

    const result = await generateInitialContractRespectingWorkflow({
      scope: "hahitantsoa",
      dossierId: "h-1",
      documents: [
        makeDoc({ id: "pf-old", created_at: "2026-12-20T10:00:00Z" }),
        makeDoc({ id: "pf-new", created_at: "2026-12-24T12:00:00Z" }),
      ],
      legacyGenerate,
    });

    expect(prepare).toHaveBeenCalledWith("hahitantsoa", "h-1", { proforma_id: "pf-new" });
    expect(legacyGenerate).not.toHaveBeenCalled();
    expect(result).toEqual({ mode: "versioned", proposalId: "prop-1", revision: 1 });
  });

  it("blocks with a clear error when the source proforma is expired", async () => {
    vi.spyOn(api, "getContractWorkflow").mockResolvedValue({
      amendment_mode: "legacy",
      initial_proposal_enabled: true,
      has_bound_contract: false,
      effective_revision: null,
    });
    const prepare = vi.spyOn(api, "prepareInitialContractProposal");
    const legacyGenerate = vi.fn();

    await expect(
      generateInitialContractRespectingWorkflow({
        scope: "titan",
        dossierId: "t-1",
        documents: [
          makeDoc({
            id: "pf-expired",
            template_key: "titan.proforma.v1",
            valid_until: "2020-01-01T00:00:00Z",
          }),
        ],
        legacyGenerate,
      }),
    ).rejects.toThrow("proforma a expiré");
    expect(prepare).not.toHaveBeenCalled();
    expect(legacyGenerate).not.toHaveBeenCalled();
  });

  it("calls prepareInitialContractProposal without proforma_id when no issued proforma exists", async () => {
    vi.spyOn(api, "getContractWorkflow").mockResolvedValue({
      amendment_mode: "legacy",
      initial_proposal_enabled: true,
      has_bound_contract: false,
      effective_revision: null,
    });
    const prepare = vi.spyOn(api, "prepareInitialContractProposal").mockResolvedValue({
      proposal_id: "prop-2",
      revision: 1,
      proposal_sha256: "b".repeat(64),
    });
    const legacyGenerate = vi.fn();

    await generateInitialContractRespectingWorkflow({
      scope: "titan",
      dossierId: "t-2",
      documents: [],
      legacyGenerate,
    });

    expect(prepare).toHaveBeenCalledWith("titan", "t-2", {});
    expect(legacyGenerate).not.toHaveBeenCalled();
  });

  it("refuses legacy generation when an unsigned bound contract proposal already exists", async () => {
    vi.spyOn(api, "getContractWorkflow").mockResolvedValue({
      amendment_mode: "blocked",
      initial_proposal_enabled: false,
      has_bound_contract: true,
      effective_revision: null,
    });
    const legacyGenerate = vi.fn();

    await expect(
      generateInitialContractRespectingWorkflow({
        scope: "hahitantsoa",
        dossierId: "h-2",
        documents: [],
        legacyGenerate,
      }),
    ).rejects.toThrow("Remplacer le contrat non signé");
    expect(legacyGenerate).not.toHaveBeenCalled();
  });

  it("falls back to legacyGenerate when initial proposal workflow is disabled", async () => {
    vi.spyOn(api, "getContractWorkflow").mockResolvedValue({
      amendment_mode: "legacy",
      initial_proposal_enabled: false,
      has_bound_contract: false,
      effective_revision: null,
    });
    const legacyDoc = makeDoc({ id: "ct-legacy", template_key: "titan.material_contract.v1" });
    const legacyGenerate = vi.fn().mockResolvedValue(legacyDoc);

    const result = await generateInitialContractRespectingWorkflow({
      scope: "titan",
      dossierId: "t-3",
      documents: [],
      legacyGenerate,
    });

    expect(legacyGenerate).toHaveBeenCalledTimes(1);
    expect(result).toEqual({ mode: "legacy", document: legacyDoc });
  });
});
