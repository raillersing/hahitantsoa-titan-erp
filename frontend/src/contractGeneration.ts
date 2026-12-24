import { getContractWorkflow, prepareInitialContractProposal } from "./api";
import type { DocumentInstance } from "./types";

export type ContractWorkflowScope = "titan" | "hahitantsoa";

export type InitialContractGenerationResult =
  | { mode: "versioned"; proposalId: string; revision: number }
  | { mode: "legacy"; document: DocumentInstance };

function selectLatestIssuedProforma(scope: ContractWorkflowScope, documents: DocumentInstance[]) {
  return documents
    .filter(
      (doc) =>
        doc.template_key === `${scope}.proforma.v1` &&
        doc.status === "issued" &&
        !doc.amendment_sequence,
    )
    .sort(
      (a, b) =>
        Date.parse(b.created_at || "") - Date.parse(a.created_at || "") ||
        b.id.localeCompare(a.id),
    )[0];
}

/**
 * Generate an initial contract while respecting the backend versioned-contract gate.
 *
 * When `initial_proposal_enabled` is true on the dossier workflow, calls
 * `prepareInitialContractProposal` (bound V1 PDF + immutable proposal) instead of the
 * legacy `/generate/` route so no orphaned `prepared` rows are created.
 */
export async function generateInitialContractRespectingWorkflow(params: {
  scope: ContractWorkflowScope;
  dossierId: string;
  documents: DocumentInstance[];
  preferredProformaId?: string;
  legacyGenerate: () => Promise<DocumentInstance>;
}): Promise<InitialContractGenerationResult> {
  const { scope, dossierId, documents, preferredProformaId, legacyGenerate } = params;
  const workflow = await getContractWorkflow(scope, dossierId).catch(() => null);

  if (workflow?.initial_proposal_enabled) {
    const latestIssuedProforma = selectLatestIssuedProforma(scope, documents);
    const preferredProforma = preferredProformaId
      ? documents.find((doc) => doc.id === preferredProformaId)
      : undefined;
    const sourceProforma =
      preferredProforma &&
      preferredProforma.template_key === `${scope}.proforma.v1` &&
      preferredProforma.status === "issued" &&
      !preferredProforma.amendment_sequence
        ? preferredProforma
        : latestIssuedProforma;

    if (sourceProforma?.valid_until && Date.parse(sourceProforma.valid_until) <= Date.now()) {
      throw new Error(
        "Le proforma a expiré. Générez d'abord un nouveau proforma valide avant de générer le contrat.",
      );
    }

    const proposal = await prepareInitialContractProposal(
      scope,
      dossierId,
      sourceProforma ? { proforma_id: sourceProforma.id } : {},
    );
    return {
      mode: "versioned",
      proposalId: proposal.proposal_id,
      revision: proposal.revision,
    };
  }

  if (workflow?.has_bound_contract && !workflow.effective_revision) {
    throw new Error(
      "Un contrat versionné non signé existe déjà sur ce dossier. Utilisez « Remplacer le contrat non signé » dans la section Pièces jointes du dossier pour émettre une nouvelle révision.",
    );
  }

  const document = await legacyGenerate();
  return { mode: "legacy", document };
}
