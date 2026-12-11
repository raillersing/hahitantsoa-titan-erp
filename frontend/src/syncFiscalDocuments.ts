import type { DocumentInstance } from "./types";

export function listFiscalDocuments(documents: DocumentInstance[], scope: "titan" | "hahitantsoa", dossierId?: string) {
  if (!dossierId) return [];
  const timestamp = (doc: DocumentInstance) => {
    const value = Date.parse(doc.issued_at || doc.created_at || doc.prepared_at || "");
    return Number.isFinite(value) ? value : 0;
  };
  return documents.filter((doc) =>
    doc.business_scope === scope &&
    (scope === "titan" ? doc.reservation_draft === dossierId && !doc.hahitantsoa_event_draft :
      doc.hahitantsoa_event_draft === dossierId && !doc.reservation_draft) &&
    ((doc.template_key === `${scope}.invoice.v1` && ["invoice", "credit_note"].includes(doc.document_type)) ||
      (doc.template_key === `${scope}.delivery_note.v1` && doc.document_type === "delivery_note"))
  ).sort((a, b) => timestamp(b) - timestamp(a) || a.id.localeCompare(b.id));
}

export function selectFiscalArtifact(documents: DocumentInstance[], type: "invoice" | "delivery_note") {
  const candidates = documents.filter(doc => doc.document_type === type && ["prepared", "generated", "issued"].includes(doc.status));
  const rank = (doc: DocumentInstance) => doc.status === "issued" || (doc.status === "generated" && doc.pdf_storage_path && doc.pdf_generated_at) ? 2 : doc.status === "generated" ? 1 : 0;
  return candidates.reduce<DocumentInstance | undefined>((best, doc) => !best || rank(doc) > rank(best) ? doc : best, undefined);
}

export function formatOperationalRevision(doc: Pick<DocumentInstance, "operational_contract_binding">): string {
  const binding = doc.operational_contract_binding;
  if (!binding || typeof binding.application_id !== "string" || !binding.application_id.trim() ||
      !Number.isSafeInteger(binding.revision) || binding.revision < 1) {
    return "Rattachement non renseigné";
  }
  return `Révision liée V${binding.revision}`;
}
