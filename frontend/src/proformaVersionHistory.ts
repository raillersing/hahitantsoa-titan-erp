import type { DocumentInstance } from "./types";

export type ProformaVersionStatusCode =
  | "draft"              // Brouillon / devis préliminaire (avant confirmation)
  | "official_contract"  // Version officielle confirmée par contrat initial
  | "pending_amendment"  // Modification post-contrat, en attente de confirmation d'avenant
  | "official_amendment" // Version officielle confirmée par un avenant
  | "archived"           // Version officielle antérieure remplacée par un avenant ultérieur
  | "voided";            // Proforma annulé

export type ProformaVersionItem = {
  id: string;
  versionNumber: number; // 1, 2, 3...
  versionLabel: string;  // "v1", "v2", "v3"...
  reference: string;     // invariant reference, e.g. "HAH-2026-0001-PF"
  statusCode: ProformaVersionStatusCode;
  statusLabel: string;
  isOfficial: boolean;   // true if this is the currently active official version
  createdAt: string;
  preparedBy?: string;
  notes?: string;
  amendmentSequence?: number | null;
  instance: DocumentInstance;
};

export type ProformaHistorySummary = {
  reference: string;
  versions: ProformaVersionItem[]; // chronological: v1, v2, v3...
  currentOfficialVersion: ProformaVersionItem | null;
  latestVersion: ProformaVersionItem | null;
  latestUsableVersion: ProformaVersionItem | null;
  hasPendingAmendment: boolean;
  totalVersionsCount: number;
};

export type AmendmentRecord = {
  amendment_sequence?: number | null;
  applied_at?: string | null;
  created_at?: string;
  status?: string;
};

export type BuildProformaHistoryParams = {
  documentInstances: DocumentInstance[];
  isConfirmed: boolean;
  confirmedAt?: string | null;
  requireKnownConfirmationTime?: boolean;
  amendments?: AmendmentRecord[];
  publicReference?: string;
  defaultReferencePrefix?: string;
};

/**
 * Filter, sort, and classify all proforma instances for a reservation/event draft
 * without changing the proforma reference number across revisions.
 */
export function buildProformaVersionHistory({
  documentInstances,
  isConfirmed,
  confirmedAt,
  requireKnownConfirmationTime = false,
  amendments = [],
  publicReference = "",
  defaultReferencePrefix = "PF",
}: BuildProformaHistoryParams): ProformaHistorySummary {
  // 1. Filter all document instances that represent a proforma
  const proformaDocs = (documentInstances || []).filter(
    (di) =>
      di.document_type?.toLowerCase() === "proforma" ||
      di.template_key?.toLowerCase().includes("proforma"),
  );

  // 2. Sort chronologically (oldest first) to establish stable versions v1, v2, v3...
  proformaDocs.sort((a, b) => {
    const timeA = new Date(a.created_at || a.prepared_at || 0).getTime();
    const timeB = new Date(b.created_at || b.prepared_at || 0).getTime();
    if (timeA !== timeB) return timeA - timeB;
    return a.id.localeCompare(b.id);
  });

  // Base proforma reference (remains invariant across all versions)
  const canonicalReference =
    proformaDocs.find((d) => Boolean(d.document_reference))?.document_reference ||
    (publicReference ? `${publicReference}-${defaultReferencePrefix}` : "PF");

  if (proformaDocs.length === 0) {
    return {
      reference: canonicalReference,
      versions: [],
      currentOfficialVersion: null,
      latestVersion: null,
      latestUsableVersion: null,
      hasPendingAmendment: false,
      totalVersionsCount: 0,
    };
  }

  // Require evidence for the exact sequence; a later application does not prove a missing one.
  const confirmedAmendmentSequences = new Set(
    amendments
      .filter((a) => a.applied_at || a.status === "applied" || a.status === "confirmed")
      .map((a) => a.amendment_sequence)
      .filter((sequence): sequence is number =>
        typeof sequence === "number" && Number.isSafeInteger(sequence) && sequence > 0,
      ),
  );

  // 3. Classify each version
  const items: ProformaVersionItem[] = [];

  // Prefer the conversion source of the accepted initial contract.
  // Older dossiers without a recorded source retain the date-based fallback.
  const initialContracts = documentInstances.filter((doc) =>
    ["titan.material_contract.v1", "hahitantsoa.contract.v1"].includes(doc.template_key)
    && (doc.status === "generated" || doc.status === "issued" || doc.contract_revision?.state === "superseded")
    && (!doc.contract_revision || (doc.contract_revision.revision === 1
      && ["effective", "superseded"].includes(doc.contract_revision.state))),
  );
  const sourceId = initialContracts.length === 1
    ? /^Converted from proforma ([^\s]+)$/.exec(initialContracts[0].notes ?? "")?.[1]
    : undefined;
  const hasBoundInitialContract = initialContracts.some((doc) => Boolean(doc.contract_revision));
  let initialContractProformaIndex = -1;
  if (isConfirmed) {
    const confirmTime = confirmedAt ? new Date(confirmedAt).getTime() : requireKnownConfirmationTime ? Number.NaN : Infinity;
    for (let idx = 0; idx < proformaDocs.length; idx++) {
      const doc = proformaDocs[idx];
      if (doc.status !== "generated" && doc.status !== "issued") continue;
      const docTime = new Date(doc.created_at || doc.prepared_at || 0).getTime();
      if (doc.amendment_sequence) {
        // Explicitly linked to an amendment, not the initial contract
        continue;
      }
      if (sourceId ? doc.id === sourceId : !hasBoundInitialContract && docTime <= confirmTime) {
        initialContractProformaIndex = idx;
      }
    }
  }

  // Find the latest official amendment sequence that has a corresponding proforma
  let latestOfficialIndex = -1;
  let latestOfficialSequence = 0;

  for (let idx = 0; idx < proformaDocs.length; idx++) {
    const doc = proformaDocs[idx];
    const versionNumber = idx + 1;
    const versionLabel = `v${versionNumber}`;
    const ref = doc.document_reference || canonicalReference;
    const notes = doc.notes || "";

    if (doc.status === "voided") {
      items.push({
        id: doc.id,
        versionNumber,
        versionLabel,
        reference: ref,
        statusCode: "voided",
        statusLabel: "Annulé",
        isOfficial: false,
        createdAt: doc.prepared_at || doc.created_at,
        preparedBy: doc.prepared_by,
        notes,
        amendmentSequence: doc.amendment_sequence,
        instance: doc,
      });
      continue;
    }

    if (!isConfirmed) {
      // Reservation is not confirmed yet: all non-voided versions are draft proposals
      const isLatestDraft = idx === proformaDocs.length - 1;
      items.push({
        id: doc.id,
        versionNumber,
        versionLabel,
        reference: ref,
        statusCode: "draft",
        statusLabel: isLatestDraft ? "Brouillon actif (Devis préliminaire)" : "Brouillon antérieur",
        isOfficial: false,
        createdAt: doc.prepared_at || doc.created_at,
        preparedBy: doc.prepared_by,
        notes,
        amendmentSequence: doc.amendment_sequence,
        instance: doc,
      });
      continue;
    }

    // Reservation is confirmed: check whether this version corresponds to:
    // - Initial contract
    // - A confirmed amendment
    // - A pending amendment (modification request waiting for an amendment)
    const docAmendmentSeq = doc.amendment_sequence ?? null;

    if (docAmendmentSeq !== null && docAmendmentSeq > 0) {
      if (confirmedAmendmentSequences.has(docAmendmentSeq) && (doc.status === "issued" || doc.status === "generated")) {
        // Confirmed via amendment
        items.push({
          id: doc.id,
          versionNumber,
          versionLabel,
          reference: ref,
          statusCode: "official_amendment",
          statusLabel: `Officiel (Avenant N°${docAmendmentSeq})`,
          isOfficial: false, // Will resolve below to mark only the latest as currently active official
          createdAt: doc.prepared_at || doc.created_at,
          preparedBy: doc.prepared_by,
          notes: notes || `Confirmé par l'Avenant N°${docAmendmentSeq}`,
          amendmentSequence: docAmendmentSeq,
          instance: doc,
        });
        // Prefer the highest applied sequence, even when an older document was regenerated later.
        if (docAmendmentSeq >= latestOfficialSequence) {
          latestOfficialSequence = docAmendmentSeq;
          latestOfficialIndex = idx;
        }
      } else {
        // Has an amendment sequence that is not yet confirmed
        items.push({
          id: doc.id,
          versionNumber,
          versionLabel,
          reference: ref,
          statusCode: "pending_amendment",
          statusLabel: `Brouillon de modification (En attente d'avenant N°${docAmendmentSeq})`,
          isOfficial: false,
          createdAt: doc.prepared_at || doc.created_at,
          preparedBy: doc.prepared_by,
          notes: notes || `En attente de confirmation de l'Avenant N°${docAmendmentSeq}`,
          amendmentSequence: docAmendmentSeq,
          instance: doc,
        });
      }
    } else if (idx === initialContractProformaIndex) {
      // Confirmed by initial contract
      items.push({
        id: doc.id,
        versionNumber,
        versionLabel,
        reference: ref,
        statusCode: "official_contract",
        statusLabel: "Officiel (Contrat initial)",
        isOfficial: false, // Will resolve below
        createdAt: doc.prepared_at || doc.created_at,
        preparedBy: doc.prepared_by,
        notes: notes || "Validé par le contrat initial et le versement de l'acompte",
        amendmentSequence: null,
        instance: doc,
      });
      if (latestOfficialIndex === -1) {
        latestOfficialIndex = idx;
      }
    } else if (idx > initialContractProformaIndex) {
      // Created after contract confirmation without explicit amendment sequence yet
      // This is a proforma modification draft waiting for an amendment
      items.push({
        id: doc.id,
        versionNumber,
        versionLabel,
        reference: ref,
        statusCode: "pending_amendment",
        statusLabel: "Brouillon de modification (En attente d'avenant)",
        isOfficial: false,
        createdAt: doc.prepared_at || doc.created_at,
        preparedBy: doc.prepared_by,
        notes: notes || "Proforma de modification après contrat, en attente d'avenant",
        amendmentSequence: null,
        instance: doc,
      });
    } else {
      // Created before the confirmed version -> historical draft prior to confirmation
      items.push({
        id: doc.id,
        versionNumber,
        versionLabel,
        reference: ref,
        statusCode: "draft",
        statusLabel: "Brouillon antérieur (Pré-confirmation)",
        isOfficial: false,
        createdAt: doc.prepared_at || doc.created_at,
        preparedBy: doc.prepared_by,
        notes,
        amendmentSequence: null,
        instance: doc,
      });
    }
  }

  // 4. Resolve the single active official version (if confirmed)
  // If an amendment was confirmed, the proforma for that latest confirmed amendment is official,
  // and any previous official versions (like initial contract or older amendments) are archived.
  let currentOfficial: ProformaVersionItem | null = null;
  if (latestOfficialIndex >= 0 && latestOfficialIndex < items.length) {
    // Archive all other official candidates, including late regenerations of older sequences.
    for (let i = 0; i < items.length; i++) {
      if (i === latestOfficialIndex) continue;
      if (
        items[i].statusCode === "official_contract" ||
        items[i].statusCode === "official_amendment"
      ) {
        const supersededBy = items[latestOfficialIndex].amendmentSequence
          ? `Avenant N°${items[latestOfficialIndex].amendmentSequence}`
          : "dernière version officielle";
        items[i].statusCode = "archived";
        items[i].statusLabel = `Archivé (Remplacé par ${supersededBy})`;
        items[i].isOfficial = false;
      }
    }

    items[latestOfficialIndex].isOfficial = true;
    currentOfficial = items[latestOfficialIndex];
  }

  const latest = items.length > 0 ? items[items.length - 1] : null;
  const latestUsable = [...items].reverse().find((item) => item.instance.status === "issued" || item.instance.status === "generated") ?? null;
  const hasPending = items.some((item) => item.statusCode === "pending_amendment");

  return {
    reference: canonicalReference,
    versions: items,
    currentOfficialVersion: currentOfficial,
    latestVersion: latest,
    latestUsableVersion: latestUsable,
    hasPendingAmendment: hasPending,
    totalVersionsCount: items.length,
  };
}
