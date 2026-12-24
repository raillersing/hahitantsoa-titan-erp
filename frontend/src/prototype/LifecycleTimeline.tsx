import type { LifecycleSummary } from "../types";

export type LifecycleGuideActionKey =
  | "generate_contract"
  | "renew_contract"
  | "sign_contract"
  | "record_deposit"
  | "confirm_draft";

export type ConfirmationReadinessState = "ready" | "blocked" | "unknown";

export interface LifecycleGuidanceContext {
  hasGeneratedContract: boolean;
  isContractExpired?: boolean;
  contractSigned: boolean;
  depositReceived: boolean;
  /**
   * Authoritative confirmation readiness independent of the current user's write role.
   * Absence of information defaults to "unknown" and never implies confirmation is possible.
   */
  confirmationState?: ConfirmationReadinessState;
  /** Known business blocker codes (e.g. venue_availability_conflict, active_availability_conflict). */
  confirmationBlockers?: string[];
  /** Optional contextual description of the known business blocker (e.g. conflicting dossier ref). */
  confirmationBlockerDetail?: string | null;
  draftStatus?: string;
  canSensitiveWrite: boolean;
  canWriteFinancials?: boolean;
  domainLabel?: "Titan" | "Hahitantsoa";
  onActionClick?: (action: LifecycleGuideActionKey) => void;
}

const nextActionLabels: Record<string, string> = {
  generate_contract: "Générer le contrat officiel (préalable à la signature)",
  renew_contract: "Renouveler le contrat officiel expiré avant signature",
  sign_contract: "Faire signer le contrat",
  record_deposit: "Enregistrer l’acompte",
  confirm_reservation: "Confirmer la réservation",
  confirm_event: "Confirmer l’événement",
  complete_operations: "Finaliser les opérations en attente",
  close_dossier: "Clôturer le dossier",
  closed: "Aucune action requise : dossier clôturé",
  cancelled: "Aucune action requise : dossier annulé",
  archived: "Aucune action requise — archivage actif",
};

const blockerLabels: Record<string, string> = {
  contract_document_required: "Contrat officiel non généré",
  contract_expired: "Contrat officiel expiré",
  contract_signature_required: "Signature du contrat requise",
  deposit_required: "Acompte requis",
  confirmation_required: "Confirmation requise",
  confirmation_blocked: "Blocage métier empêchant la confirmation",
  confirmation_verification_required: "Vérification des conditions de confirmation requise",
  venue_availability_conflict: "Conflit de disponibilité de la salle sur ce créneau",
  active_availability_conflict: "Conflit de disponibilité matériel sur ce créneau",
  missing_required_data: "Données obligatoires incomplètes pour la confirmation",
  missing_signed_contract: "Signature du contrat requise",
  missing_required_deposit: "Acompte requis",
  draft_without_lines: "Aucun article sélectionné dans la réservation",
  waitlist_hold: "Dossier placé en liste d’attente",
};

function resolveBlockedConfirmationLabel(blockers: string[]): string {
  if (blockers.includes("venue_availability_conflict")) {
    return "Confirmation bloquée — conflit de disponibilité de la salle";
  }
  if (blockers.includes("active_availability_conflict")) {
    return "Confirmation bloquée — conflit de disponibilité matériel";
  }
  if (blockers.includes("draft_without_lines")) {
    return "Confirmation bloquée — aucun article dans la réservation";
  }
  if (blockers.includes("waitlist_hold")) {
    return "Confirmation bloquée — dossier en liste d’attente";
  }
  if (blockers.includes("missing_required_data")) {
    return "Confirmation bloquée — données obligatoires incomplètes";
  }
  return "Confirmation bloquée — contrôle préalable non satisfait";
}

const actionCtaLabels: Record<LifecycleGuideActionKey, string> = {
  generate_contract: "Accéder à la génération du contrat",
  renew_contract: "Accéder au renouvellement du contrat",
  sign_contract: "Accéder à la signature du contrat",
  record_deposit: "Accéder à l’encaissement",
  confirm_draft: "Accéder à la confirmation",
};

function formatDate(value: string | null): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? null
    : date.toLocaleDateString("fr-FR", { day: "2-digit", month: "short", year: "numeric" });
}

interface ResolvedGuidance {
  nextActionLabel: string;
  waitingNote: string | null;
  actionKey: LifecycleGuideActionKey | null;
  blockers: string[];
  isClosed: boolean;
}

function resolveGuidance(
  summary: LifecycleSummary | null,
  guidance?: LifecycleGuidanceContext,
): ResolvedGuidance {
  const status = guidance?.draftStatus ?? (summary?.next_action === "cancelled" ? "cancelled" : summary?.next_action === "closed" ? "closed" : undefined);

  if (summary?.next_action === "cancelled" || status === "cancelled") {
    return {
      nextActionLabel: nextActionLabels.cancelled,
      waitingNote: null,
      actionKey: null,
      blockers: [],
      isClosed: true,
    };
  }
  if (summary?.next_action === "closed" || status === "closed") {
    return {
      nextActionLabel: nextActionLabels.closed,
      waitingNote: null,
      actionKey: null,
      blockers: [],
      isClosed: true,
    };
  }
  if (status === "archived") {
    return {
      nextActionLabel: nextActionLabels.archived,
      waitingNote: null,
      actionKey: null,
      blockers: [],
      isClosed: true,
    };
  }

  if (guidance) {
    const isHahi = guidance.domainLabel === "Hahitantsoa";
    const isConfirmed = status === "confirmed";
    if (!isConfirmed) {
      if (!guidance.contractSigned) {
        if (!guidance.hasGeneratedContract) {
          const blockers = [
            "contract_document_required",
            ...(summary?.blockers ?? ["contract_signature_required"]).filter((b) => b !== "contract_document_required"),
          ];
          return {
            nextActionLabel: guidance.canSensitiveWrite
              ? nextActionLabels.generate_contract
              : "En attente de génération du contrat officiel",
            waitingNote: guidance.canSensitiveWrite
              ? null
              : "Action réservée à un collègue habilité du pôle commercial. La signature et le versement ne pourront intervenir qu’une fois le contrat généré.",
            actionKey: guidance.canSensitiveWrite ? "generate_contract" : null,
            blockers,
            isClosed: false,
          };
        }

        if (guidance.isContractExpired) {
          const blockers = [
            "contract_expired",
            ...(summary?.blockers ?? ["contract_signature_required"]).filter((b) => b !== "contract_expired"),
          ];
          return {
            nextActionLabel: guidance.canSensitiveWrite
              ? nextActionLabels.renew_contract
              : "Contrat officiel expiré — renouvellement attendu",
            waitingNote: guidance.canSensitiveWrite
              ? null
              : "Action réservée à un collègue habilité du pôle commercial avant toute signature ou encaissement.",
            actionKey: guidance.canSensitiveWrite ? "renew_contract" : null,
            blockers,
            isClosed: false,
          };
        }

        return {
          nextActionLabel: guidance.canSensitiveWrite
            ? nextActionLabels.sign_contract
            : "En attente de signature du contrat officiel",
          waitingNote: guidance.canSensitiveWrite
            ? null
            : "Le contrat est généré. La validation de sa signature est réservée à un collègue habilité du pôle commercial.",
          actionKey: guidance.canSensitiveWrite ? "sign_contract" : null,
          blockers: summary?.blockers?.length ? summary.blockers : ["contract_signature_required"],
          isClosed: false,
        };
      }

      if (!guidance.depositReceived) {
        return {
          nextActionLabel: guidance.canSensitiveWrite
            ? isHahi
              ? "Enregistrer le versement contractuel"
              : nextActionLabels.record_deposit
            : isHahi
              ? "Contrat signé — versement contractuel attendu"
              : "Contrat signé — versement d’acompte attendu",
          waitingNote: guidance.canSensitiveWrite
            ? null
            : guidance.canWriteFinancials
              ? isHahi
                ? "L’enregistrement du versement contractuel depuis la fiche dossier est réservé au pôle commercial (règle D01). Le suivi des factures et règlements reste accessible dans Facturation & Paiements."
                : "L’enregistrement d’acompte depuis la fiche dossier est réservé au pôle commercial (règle D01). Le suivi des factures et règlements reste accessible dans Facturation & Paiements."
              : isHahi
                ? "En attente d’enregistrement du versement contractuel par un collègue habilité (pôle commercial / finance)."
                : "En attente d’enregistrement de l’acompte par un collègue habilité (pôle commercial / finance).",
          actionKey: guidance.canSensitiveWrite ? "record_deposit" : null,
          blockers: summary?.blockers?.length ? summary.blockers : ["deposit_required"],
          isClosed: false,
        };
      }

      const confirmLabel =
        guidance.domainLabel === "Hahitantsoa"
          ? nextActionLabels.confirm_event
          : nextActionLabels.confirm_reservation;
      const confirmationState: ConfirmationReadinessState = guidance.confirmationState ?? "unknown";

      if (confirmationState === "blocked") {
        const nonBusinessBlockers = new Set([
          "confirmation_required",
          "contract_signature_required",
          "deposit_required",
          "permission_denied",
        ]);
        const businessBlockers = (guidance.confirmationBlockers ?? []).filter(
          (b) => b && !nonBusinessBlockers.has(b),
        );
        const summaryBusinessBlockers = (summary?.blockers ?? []).filter(
          (b) => b && !nonBusinessBlockers.has(b),
        );
        const effectiveBlockers =
          businessBlockers.length > 0
            ? businessBlockers
            : summaryBusinessBlockers.length > 0
              ? summaryBusinessBlockers
              : ["confirmation_blocked"];
        const baseDetail =
          guidance.confirmationBlockerDetail ||
          (isHahi
            ? "Le contrat est signé et le versement contractuel est reçu, mais la confirmation définitive est empêchée par un blocage métier (disponibilité ou prérequis serveur)."
            : "Le contrat est signé et l’acompte est reçu, mais la confirmation définitive est empêchée par un blocage métier (disponibilité ou prérequis serveur).");
        return {
          nextActionLabel: resolveBlockedConfirmationLabel(effectiveBlockers),
          waitingNote: guidance.canSensitiveWrite
            ? baseDetail
            : `${baseDetail} La levée du blocage et la confirmation relèvent d’un collègue habilité du pôle commercial.`,
          actionKey: null,
          blockers: effectiveBlockers,
          isClosed: false,
        };
      }

      if (confirmationState === "ready") {
        return {
          nextActionLabel: guidance.canSensitiveWrite
            ? confirmLabel
            : "Prérequis réunis — confirmation en attente d’un collègue habilité",
          waitingNote: guidance.canSensitiveWrite
            ? null
            : isHahi
              ? "Le contrat est signé, le versement contractuel est reçu et aucun blocage métier n’est signalé. La confirmation définitive doit être effectuée par un collègue habilité du pôle commercial ou de la direction."
              : "Le contrat est signé, l’acompte est reçu et aucun blocage métier n’est signalé. La confirmation définitive doit être effectuée par un collègue habilité du pôle commercial ou de la direction.",
          actionKey: guidance.canSensitiveWrite ? "confirm_draft" : null,
          blockers: summary?.blockers?.length ? summary.blockers : ["confirmation_required"],
          isClosed: false,
        };
      }

      // confirmationState === "unknown": never assume confirmation is possible when status/reason is unknown
      return {
        nextActionLabel: "Confirmation en attente — vérification nécessaire",
        waitingNote: guidance.canSensitiveWrite
          ? isHahi
            ? "Le contrat est signé et le versement contractuel est reçu, mais l’éligibilité complète (disponibilités ou contrôles préalables serveur) n’est pas établie sur cette vue. Vérifiez les disponibilités avant confirmation."
            : "Le contrat est signé et l’acompte est reçu, mais l’éligibilité complète (disponibilités ou contrôles préalables serveur) n’est pas établie sur cette vue. Vérifiez les disponibilités avant confirmation."
          : isHahi
            ? "Le contrat est signé et le versement contractuel est reçu, mais la disponibilité et les conditions de confirmation ne sont pas établies sur cette vue. Un collègue habilité du pôle commercial doit vérifier le dossier avant confirmation."
            : "Le contrat est signé et l’acompte est reçu, mais la disponibilité et les conditions de confirmation ne sont pas établies sur cette vue. Un collègue habilité du pôle commercial doit vérifier le dossier avant confirmation.",
        actionKey: null,
        blockers: ["confirmation_verification_required"],
        isClosed: false,
      };
    }

    if (!summary) {
      return {
        nextActionLabel: "Dossier confirmé — suivi opérationnel en cours",
        waitingNote: guidance.canSensitiveWrite
          ? null
          : "Consultation en lecture seule : les transitions de clôture sont réservées au pôle commercial.",
        actionKey: null,
        blockers: [],
        isClosed: false,
      };
    }
  }

  const nextAction = summary?.next_action ?? "complete_operations";
  return {
    nextActionLabel: nextActionLabels[nextAction] || nextAction,
    waitingNote: null,
    actionKey: null,
    blockers: summary?.blockers ?? [],
    isClosed: nextAction === "closed" || nextAction === "cancelled",
  };
}

export default function LifecycleTimeline({
  summary,
  guidance,
}: {
  summary: LifecycleSummary | null;
  guidance?: LifecycleGuidanceContext;
}) {
  const isHahiLabel = guidance?.domainLabel === "Hahitantsoa";
  const resolved = resolveGuidance(summary, guidance);
  const effectiveBlockerLabel = (code: string) => {
    if (isHahiLabel && (code === "deposit_required" || code === "missing_required_deposit")) {
      return "Versement contractuel requis";
    }
    return blockerLabels[code] || code;
  };
  const steps = summary?.steps ?? (guidance
    ? [
        {
          key: "contract_generated",
          label: "Contrat généré",
          status:
            (guidance.hasGeneratedContract && !guidance.isContractExpired) ||
            guidance.contractSigned ||
            guidance.draftStatus === "confirmed"
              ? "done"
              : "pending",
          occurred_at: null,
        },
        {
          key: "contract_signed",
          label: "Contrat signé",
          status: guidance.contractSigned ? "done" : "pending",
          occurred_at: null,
        },
        {
          key: "deposit_received",
          label:
            guidance.domainLabel === "Hahitantsoa"
              ? "Versement contractuel reçu"
              : "Acompte reçu",
          status: guidance.depositReceived ? "done" : "pending",
          occurred_at: null,
        },
        {
          key: "confirmed",
          label: "Confirmé",
          status: guidance.draftStatus === "confirmed" ? "done" : "pending",
          occurred_at: null,
        },
      ]
    : []);

  return (
    <section
      className="rounded-2xl border border-indigo-100 bg-indigo-50/50 p-5"
      aria-labelledby="lifecycle-heading"
      data-testid="lifecycle-timeline"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 id="lifecycle-heading" className="font-bold text-slate-800">Parcours opérationnel</h2>
          <p className="mt-1 text-sm text-slate-700">
            Prochaine action : <strong className="text-slate-900">{resolved.nextActionLabel}</strong>
          </p>
          {resolved.waitingNote && (
            <p className="mt-1 text-xs text-slate-600" role="note">
              {resolved.waitingNote}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {resolved.actionKey && guidance?.onActionClick && (
            <button
              type="button"
              onClick={() => guidance.onActionClick?.(resolved.actionKey!)}
              className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-bold text-white shadow-xs hover:bg-indigo-700 transition cursor-pointer"
            >
              {actionCtaLabels[resolved.actionKey]} →
            </button>
          )}
          <span
            className={`rounded-full px-3 py-1 text-xs font-bold ${
              resolved.isClosed ? "bg-emerald-100 text-emerald-800" : "bg-indigo-100 text-indigo-800"
            }`}
          >
            {resolved.isClosed ? "Terminé" : "En cours"}
          </span>
        </div>
      </div>

      {steps.length > 0 && (
        <ol className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {steps.map((step, index) => {
            const done = step.status === "done";
            const occurredAt = formatDate(step.occurred_at);
            return (
              <li
                key={step.key}
                className={`rounded-xl border p-3 ${done ? "border-emerald-200 bg-white" : "border-slate-200 bg-white/70"}`}
              >
                <div className="flex items-center gap-2">
                  <span
                    aria-hidden="true"
                    className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                      done ? "bg-emerald-600 text-white" : "bg-slate-200 text-slate-700"
                    }`}
                  >
                    {done ? "✓" : index + 1}
                  </span>
                  <span className="text-sm font-semibold text-slate-800">{step.label}</span>
                </div>
                <p className={`mt-2 text-xs ${done ? "text-emerald-700" : "text-slate-600"}`}>
                  {done ? (occurredAt ? `Réalisé le ${occurredAt}` : "Réalisé") : "En attente"}
                </p>
              </li>
            );
          })}
        </ol>
      )}

      {resolved.blockers.length > 0 && (
        <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-950" role="status">
          <span className="font-semibold">À résoudre : </span>
          {resolved.blockers.map((blocker) => effectiveBlockerLabel(blocker)).join(" · ")}
        </div>
      )}
    </section>
  );
}
