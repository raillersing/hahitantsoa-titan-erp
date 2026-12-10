import type { DocumentInstance } from "./types";

export function hasContractSignature(
  status: string | undefined,
  signedAt: string | null | undefined,
  prerequisiteTruth = false,
) {
  return status === "confirmed" || prerequisiteTruth === true ||
    (typeof signedAt === "string" && Number.isFinite(Date.parse(signedAt)));
}

export function getAppliedTitanAmendments(documents: DocumentInstance[]) {
  return documents.flatMap((doc) => {
    const revision = doc.contract_revision;
    if (doc.template_key !== "titan.material_amendment.v1" ||
        !revision || !["effective", "superseded"].includes(revision.state) ||
        !Number.isSafeInteger(revision.revision) || revision.revision < 2 ||
        !revision.applied_at || !Number.isFinite(Date.parse(revision.applied_at))) return [];
    const sequence = revision.revision - 1;
    if (doc.amendment_sequence != null && doc.amendment_sequence !== sequence) return [];
    return [{ amendment_sequence: sequence, applied_at: revision.applied_at, status: "applied" }];
  });
}
