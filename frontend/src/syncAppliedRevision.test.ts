import { describe, expect, it } from "vitest";
import { hasAppliedRevision } from "./syncAppliedRevision";
import type { DocumentInstance } from "./types";

describe.each(["titan", "hahitantsoa"] as const)("applied revision %s", (scope) => {
  const expected = { proposal_id: "p2", revision: 2 };
  const doc = (revision = 2, state = "effective", proposal_id = `p${revision}`, applied_at: string | null = "2026-12-10T12:00:00Z") => ({
    business_scope: scope,
    reservation_draft: scope === "titan" ? "d" : null,
    hahitantsoa_event_draft: scope === "hahitantsoa" ? "d" : null,
    contract_revision: { revision, state, proposal_id, applied_at },
  }) as unknown as DocumentInstance;
  it("accepts the exact applied version and a verified supersession", () => {
    expect(hasAppliedRevision([doc()], scope, "d", expected, 2, 2)).toBe(true);
    expect(hasAppliedRevision([doc(2, "superseded"), doc(3)], scope, "d", expected, 3, 3)).toBe(true);
  });
  it("rejects mixed, missing, or unverifiable evidence", () => {
    for (const documents of [[], [doc(1)], [doc(), doc()], [doc(2, "effective", "other")], [doc(2, "effective", "p2", null)], [doc(2, "proposed")]]) {
      expect(hasAppliedRevision(documents, scope, "d", expected, 2, 2)).toBe(false);
    }
    expect(hasAppliedRevision([doc()], scope, "d", expected, 2, 3)).toBe(false);
    expect(hasAppliedRevision([doc()], scope, "other", expected, 2, 2)).toBe(false);
  });
});
