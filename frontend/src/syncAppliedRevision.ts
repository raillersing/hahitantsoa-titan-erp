import type { DocumentInstance } from "./types";

export type AppliedRevisionExpectation = { proposal_id: string; revision: number };

export function hasAppliedRevision(documents: DocumentInstance[], scope: "titan" | "hahitantsoa", dossierId: string, expected: AppliedRevisionExpectation | undefined, revisionBefore: number | null, revisionAfter: number | null) {
  if (!expected || typeof expected.proposal_id !== "string" || !expected.proposal_id.trim() ||
      !Number.isSafeInteger(expected.revision) || expected.revision < 1 ||
      typeof revisionBefore !== "number" || !Number.isSafeInteger(revisionBefore) || revisionBefore !== revisionAfter ||
      revisionBefore < expected.revision) return false;
  const own = documents.filter((doc) => doc.business_scope === scope &&
    (scope === "titan" ? doc.reservation_draft === dossierId && !doc.hahitantsoa_event_draft :
      scope === "hahitantsoa" && doc.hahitantsoa_event_draft === dossierId && !doc.reservation_draft));
  const revisions = own.flatMap((doc) => doc.contract_revision ? [doc.contract_revision] : []);
  const effective = revisions.filter((entry) => entry.state === "effective");
  const applied = revisions.filter((entry) => entry.proposal_id === expected.proposal_id);
  const validTime = (entry: NonNullable<DocumentInstance["contract_revision"]>) => typeof entry.applied_at === "string" && Number.isFinite(Date.parse(entry.applied_at));
  return effective.length === 1 && effective[0].revision === revisionAfter && validTime(effective[0]) &&
    applied.length === 1 && applied[0].revision === expected.revision && validTime(applied[0]) &&
    applied[0].state === (revisionAfter === expected.revision ? "effective" : "superseded");
}
