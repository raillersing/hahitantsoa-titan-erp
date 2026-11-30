import React from "react";
import type { ApplicationRole, User } from "../types";
import type { SessionUser } from "../api";
import { AdminDialog } from "./AdminDialog";
import {
  CAPABILITY_DEFINITIONS,
  computeRightsDelta,
  getRolePresentation,
  groupAndSortRoles,
  resolveEffectiveRights,
  type EffectiveRightsResolution,
  type RightSource,
  type SavedRightsVerification,
} from "./rolePresentation";

export interface AccountProtectionInfo {
  canEdit: boolean;
  canResetPassword: boolean;
  canSuspend: boolean;
  canReactivate: boolean;
  isSelf: boolean;
  reason: string | null;
  selfAdminLockReason: string | null;
}

/**
 * Reproduit côté UI les règles de protection serveur de backend/apps/identity/services.py.
 * Le backend reste l'autorité finale ; ce helper évite les erreurs silencieuses ou confuses.
 */
export function getAccountProtection(
  actor: SessionUser | null,
  target: User,
): AccountProtectionInfo {
  if (!actor) {
    return {
      canEdit: true,
      canResetPassword: true,
      canSuspend: true,
      canReactivate: true,
      isSelf: false,
      reason: null,
      selfAdminLockReason: null,
    };
  }

  const isSelf = String(actor.id) === String(target.id) || actor.username === target.username;
  const actorIsStaff = Boolean(actor.is_staff);
  const actorIsOwnerManager = (actor.roles ?? []).includes("owner_manager");
  const targetRoleSlugs = target.role_slugs ?? target.assigned_role_slugs ?? [];
  const targetIsIdentityAdmin =
    Boolean(target.capabilities?.canManageIdentity) ||
    targetRoleSlugs.includes("identity_admin") ||
    targetRoleSlugs.includes("owner_manager");

  // 1. Target is_staff protected unless actor is_staff
  if (target.is_staff && !actorIsStaff) {
    return {
      canEdit: false,
      canResetPassword: false,
      canSuspend: false,
      canReactivate: false,
      isSelf,
      reason:
        "Compte technique protégé (is_staff) : seul un administrateur technique (is_staff) peut modifier, suspendre ou réinitialiser ce compte.",
      selfAdminLockReason: null,
    };
  }

  // 2. Peer identity_admin target protected unless actor is_staff or owner_manager
  if (!isSelf && targetIsIdentityAdmin && !actorIsStaff && !actorIsOwnerManager) {
    return {
      canEdit: false,
      canResetPassword: false,
      canSuspend: false,
      canReactivate: false,
      isSelf,
      reason:
        "Compte administrateur protégé : seul un Gérant Métier (owner_manager) ou un administrateur technique (is_staff) peut gérer ce compte.",
      selfAdminLockReason: null,
    };
  }

  // 3. Self protections
  const selfAdminLockReason =
    isSelf && !actorIsStaff
      ? "Protection serveur : vous ne pouvez pas retirer votre propre accès d’administration (owner_manager / identity_admin)."
      : null;

  return {
    canEdit: true,
    canResetPassword: true,
    canSuspend: !isSelf,
    canReactivate: true,
    isSelf,
    reason: isSelf
      ? "Vous ne pouvez pas suspendre votre propre compte actif."
      : null,
    selfAdminLockReason,
  };
}

function formatSourceBadge(source: RightSource): string {
  if (source.kind === "group_role") return `Groupe hérité : ${source.label}`;
  return source.label;
}

export function AccessSummary({
  slugs,
  groupSlugs = [],
  catalog,
  base = {},
  active = true,
  isStaff = false,
  mode = "preview",
  baseline,
  savedCapabilities,
  verification,
}: {
  slugs: string[];
  groupSlugs?: string[];
  catalog: ApplicationRole[];
  base?: Record<string, boolean>;
  active?: boolean;
  isStaff?: boolean;
  mode?: "preview" | "verified";
  baseline?: EffectiveRightsResolution | null;
  savedCapabilities?: Record<string, boolean>;
  verification?: SavedRightsVerification | null;
}) {
  const resolution = resolveEffectiveRights({
    selectedRoleSlugs: slugs,
    groupRoleSlugs: groupSlugs,
    catalog,
    baseCapabilities: base,
    isStaff,
    isActive: active,
  });

  // In verified mode, if the server explicitly returned `user.capabilities`, use it as authoritative truth
  // while keeping provenance strictly from established sources.
  const hasAuthoritativeSavedCaps = Boolean(mode === "verified" && savedCapabilities && active);
  const effectiveCapabilities = hasAuthoritativeSavedCaps
    ? CAPABILITY_DEFINITIONS.reduce(
        (acc, def) => {
          acc[def.key] = Boolean(savedCapabilities![def.key]);
          return acc;
        },
        {} as Record<string, boolean>,
      )
    : resolution.capabilities;
  const effectiveIsComplete = hasAuthoritativeSavedCaps || resolution.isComplete;
  const effectiveHasCollaboratorManagement = active && Boolean(effectiveCapabilities.canManageIdentity);

  const delta = baseline ? computeRightsDelta(baseline, resolution) : null;
  const hasDelta = Boolean(
    delta &&
      (delta.added.length > 0 ||
        delta.removed.length > 0 ||
        delta.retainedViaOtherSource.length > 0),
  );

  const contributingRoleNames = resolution.contributingRoles.map((r) =>
    r.kind === "group_role" ? `${r.label} (groupe hérité)` : r.label,
  );
  const effectiveSlugs = Array.from(new Set([...slugs, ...groupSlugs]));
  const hasAccountantWithoutSensitive =
    active &&
    effectiveSlugs.includes("accountant") &&
    !effectiveCapabilities.canSensitiveWrite;
  const hasLabelOnlyRole =
    active &&
    effectiveSlugs.some((s) => s === "delivery_driver" || s === "cleaner") &&
    CAPABILITY_DEFINITIONS.every((def) => !effectiveCapabilities[def.key]);

  if (!active) {
    return (
      <section
        aria-label="Résumé des droits"
        className="rounded-xl border border-amber-200 bg-amber-50/70 p-4 text-xs space-y-2"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h4 className="font-bold text-amber-900 flex items-center gap-1.5">
            <i className="fas fa-user-slash text-amber-600" aria-hidden="true"></i>
            Compte suspendu : aucun accès autorisé
          </h4>
          <span className="text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-amber-200/80 text-amber-900">
            {mode === "verified" ? "État vérifié" : "Aperçu"}
          </span>
        </div>
        <p className="text-slate-700">
          Les profils affichés sont conservés. Réactivez le compte pour consulter ses droits effectifs et lui restituer ses accès.
        </p>
        {contributingRoleNames.length > 0 && (
          <p className="text-slate-600">
            <strong>Profils conservés pendant la suspension :</strong> {contributingRoleNames.join(", ")}.
          </p>
        )}
      </section>
    );
  }

  const sensitiveActive = CAPABILITY_DEFINITIONS.filter(
    (def) => def.sensitive && effectiveCapabilities[def.key],
  );

  return (
    <section
      aria-label="Résumé des droits"
      aria-live="polite"
      className="rounded-xl border border-indigo-200 bg-indigo-50/50 p-4 text-xs space-y-3"
    >
      {/* En-tête Aperçu vs Droits vérifiés */}
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-indigo-100">
        <h4 className="font-bold text-indigo-950 flex items-center gap-1.5">
          <i className="fas fa-shield-halved text-indigo-600" aria-hidden="true"></i>
          Droits d'accès effectifs (Français simple)
        </h4>
        <span
          className={`text-[10px] px-2 py-0.5 rounded font-bold uppercase tracking-wider border ${
            mode === "verified"
              ? "bg-emerald-100 text-emerald-900 border-emerald-300"
              : "bg-indigo-100 text-indigo-800 border-indigo-200"
          }`}
        >
          {mode === "verified"
            ? "Droits vérifiés après enregistrement"
            : "Aperçu avant enregistrement"}
        </span>
      </div>

      {/* Vérification post-enregistrement (si fournie) */}
      {verification && (
        <div
          role={verification.status === "mismatch" ? "alert" : "status"}
          className={`rounded-lg border p-2.5 space-y-1 ${
            verification.status === "verified"
              ? "bg-emerald-50 border-emerald-300 text-emerald-900"
              : verification.status === "mismatch"
                ? "bg-red-50 border-red-300 text-red-900"
                : "bg-amber-50 border-amber-300 text-amber-900"
          }`}
        >
          <p className="font-bold flex items-center gap-1.5">
            <i
              className={`fas ${
                verification.status === "verified"
                  ? "fa-circle-check text-emerald-600"
                  : verification.status === "mismatch"
                    ? "fa-triangle-exclamation text-red-600"
                    : "fa-circle-info text-amber-600"
              }`}
              aria-hidden="true"
            ></i>
            {verification.status === "verified"
              ? "Vérification serveur réussie : les profils et les 13 capacités enregistrés correspondent à l’aperçu."
              : verification.status === "mismatch"
                ? "Écart détecté entre l’aperçu et les droits réellement enregistrés par le serveur !"
                : "Enregistrement confirmé — vérification partielle selon les données renvoyées par le serveur."}
          </p>
          {verification.missingRoleSlugs.length > 0 && (
            <p>Profils attendus mais absents après rechargement : {verification.missingRoleSlugs.join(", ")}.</p>
          )}
          {verification.unexpectedRoleSlugs.length > 0 && (
            <p>Profils présents côté serveur en plus de la sélection : {verification.unexpectedRoleSlugs.join(", ")}.</p>
          )}
          {verification.missingCapabilities.length > 0 && (
            <p>
              Capacités attendues mais non accordées :{" "}
              {verification.missingCapabilities.map((c) => c.label).join(" ; ")}.
            </p>
          )}
          {verification.unexpectedCapabilities.length > 0 && (
            <p>
              Capacités accordées côté serveur hors aperçu :{" "}
              {verification.unexpectedCapabilities.map((c) => c.label).join(" ; ")}.
            </p>
          )}
          {verification.unverifiedContractNotes.map((note, idx) => (
            <p key={idx} className="text-[11px] opacity-90">
              {note}
            </p>
          ))}
        </div>
      )}

      {/* Origine et cumul des droits */}
      <div className="rounded-lg bg-white/95 border border-indigo-100 p-2.5 space-y-1.5 text-slate-700 leading-relaxed">
        <p className="font-semibold text-slate-900 flex items-center gap-1.5">
          <i className="fas fa-layer-group text-indigo-500" aria-hidden="true"></i>
          Origine des droits & Règle de cumul :
        </p>
        <p>
          {contributingRoleNames.length > 0 ? (
            <>
              Les droits de ce collaborateur proviennent du cumul de ses profils actifs :{" "}
              <strong>{contributingRoleNames.join(", ")}</strong>. Chaque profil enrichit les capacités accordées ; un droit accordé par plusieurs sources reste actif tant qu’au moins une source est conservée.
            </>
          ) : (
            <>
              Sans profil métier attribué, le compte ne dispose d'aucune habilitation opérationnelle spécifique.
            </>
          )}
        </p>
        <p>
          <strong>Dossiers partagés de l'entreprise :</strong> tout collaborateur actif accède en consultation (clients, catalogue, planning) et peut reprendre les brouillons partagés créés par ses collègues, sans action sensible.
        </p>
        <p className="text-slate-500 text-[11px] italic">
          Aucune réaffectation automatique : l'enregistrement n'impacte que ce collaborateur sans modifier les autres comptes.
        </p>
      </div>

      {/* Synthèse droits sensibles & limites clés */}
      <div
        className={`rounded-lg border p-2.5 space-y-1 ${
          sensitiveActive.length > 0
            ? "bg-amber-50/80 border-amber-200 text-amber-950"
            : "bg-slate-50 border-slate-200 text-slate-700"
        }`}
      >
        <p className="font-bold flex items-center gap-1.5">
          <i
            className={`fas ${
              sensitiveActive.length > 0 ? "fa-triangle-exclamation text-amber-600" : "fa-circle-check text-slate-500"
            }`}
            aria-hidden="true"
          ></i>
          Droits sensibles actifs ({sensitiveActive.length}) :
        </p>
        {sensitiveActive.length > 0 ? (
          <p className="leading-snug">
            {sensitiveActive.map((d) => d.label).join(" • ")}
          </p>
        ) : (
          <p className="text-slate-600">
            Aucun droit sensible (pas de signature de contrat, pas de confirmation, pas de caisse, pas de facturation définitive, pas d’administration des comptes).
          </p>
        )}
        {hasAccountantWithoutSensitive && (
          <p className="text-[11px] font-semibold text-amber-900 pt-1">
            Limite clé du profil Comptable : peut facturer et valider la paie, mais ne peut ni signer un contrat, ni confirmer une réservation, ni encaisser en caisse.
          </p>
        )}
        {hasLabelOnlyRole && (
          <p className="text-[11px] font-semibold text-slate-700 pt-1">
            Limite clé : les profils Livreur / Agent d’entretien servent d’étiquettes opérationnelles et n’ajoutent aucune capacité serveur sensible aux accès de base.
          </p>
        )}
      </div>

      {/* Delta des droits lors d'une modification ou d'un ajout/retrait */}
      {hasDelta && delta && (
        <div
          aria-label="Impact des changements de rôles"
          className="rounded-lg border border-sky-200 bg-sky-50/70 p-2.5 space-y-1.5 text-slate-800"
        >
          <p className="font-bold text-sky-950 flex items-center gap-1.5">
            <i className="fas fa-code-compare text-sky-600" aria-hidden="true"></i>
            Impact de cette sélection sur les droits :
          </p>
          {delta.added.length > 0 && (
            <div className="text-emerald-900">
              <span className="font-bold">Droits ajoutés ({delta.added.length}) :</span>{" "}
              {delta.added.map((item) => item.def.label).join(" ; ")}.
            </div>
          )}
          {delta.removed.length > 0 && (
            <div className="text-red-900">
              <span className="font-bold">Droits retirés ({delta.removed.length}) :</span>{" "}
              {delta.removed.map((item) => item.def.label).join(" ; ")}.
            </div>
          )}
          {delta.retainedViaOtherSource.length > 0 && (
            <div className="text-indigo-950 space-y-0.5">
              <span className="font-bold">
                Droits conservés via une autre source ({delta.retainedViaOtherSource.length}) :
              </span>
              <ul className="list-disc pl-4 space-y-0.5">
                {delta.retainedViaOtherSource.map((item) => (
                  <li key={item.def.key}>
                    <strong>{item.def.label}</strong> — retiré de{" "}
                    {item.removedSources.map(formatSourceBadge).join(", ")}, mais{" "}
                    <strong>conservé via {item.remainingSources.map(formatSourceBadge).join(", ")}</strong>.
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {/* Distinction explicite en 4 niveaux : Gérance métier / Gestion collaborateurs / Statut technique is_staff / Plateforme */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
        <div
          className={`p-2.5 rounded-lg border text-[11px] transition-colors ${
            resolution.governance.hasBusinessManagement
              ? "bg-amber-50/90 border-amber-300 text-amber-950"
              : "bg-slate-50/80 border-slate-200 text-slate-500"
          }`}
        >
          <div className="font-bold flex items-center gap-1.5 mb-1 text-slate-800">
            <i className="fas fa-crown text-amber-600" aria-hidden="true"></i>
            <span>Gérant Métier (owner_manager)</span>
            {resolution.governance.hasBusinessManagement && (
              <span className="ml-auto text-[10px] bg-amber-200 text-amber-900 px-1.5 py-0.5 rounded font-bold">
                Actif
              </span>
            )}
          </div>
          <p className="leading-snug">
            <strong>Direction opérationnelle :</strong> 12 capacités métier, conditions commerciales et attribution de tous les rôles applicatifs (y compris protégés). Distinct du statut technique <code>is_staff</code>.
          </p>
        </div>

        <div
          className={`p-2.5 rounded-lg border text-[11px] transition-colors ${
            effectiveHasCollaboratorManagement
              ? "bg-purple-50/90 border-purple-300 text-purple-950"
              : "bg-slate-50/80 border-slate-200 text-slate-500"
          }`}
        >
          <div className="font-bold flex items-center gap-1.5 mb-1 text-slate-800">
            <i className="fas fa-user-shield text-purple-600" aria-hidden="true"></i>
            <span>Gestion des collaborateurs (identity_admin)</span>
            {effectiveHasCollaboratorManagement && (
              <span className="ml-auto text-[10px] bg-purple-200 text-purple-900 px-1.5 py-0.5 rounded font-bold">
                Actif
              </span>
            )}
          </div>
          <p className="leading-snug">
            {effectiveHasCollaboratorManagement && !resolution.governance.canAssignProtectedRoles ? (
              <>
                <strong>Rôle seul (sans Gérant ni is_staff) :</strong> gestion des comptes standards et rôles non protégés uniquement. Ne donne pas <code>is_staff</code> ni aucun droit commercial, financier, logistique ou paie.
              </>
            ) : (
              <>
                <strong>Gestion des comptes :</strong> création, édition, suspension et réinitialisation de mots de passe. Attribuer des rôles protégés exige en plus Gérant Métier ou <code>is_staff</code>.
              </>
            )}
          </p>
        </div>

        <div
          className={`p-2.5 rounded-lg border text-[11px] transition-colors ${
            resolution.governance.isTechnicalStaff
              ? "bg-rose-50/90 border-rose-300 text-rose-950"
              : "bg-slate-50/80 border-slate-200 text-slate-500"
          }`}
        >
          <div className="font-bold flex items-center gap-1.5 mb-1 text-slate-800">
            <i className="fas fa-screwdriver-wrench text-rose-600" aria-hidden="true"></i>
            <span>Statut technique (is_staff)</span>
            {resolution.governance.isTechnicalStaff ? (
              <span className="ml-auto text-[10px] bg-rose-200 text-rose-900 px-1.5 py-0.5 rounded font-bold">
                Actif
              </span>
            ) : (
              <span className="ml-auto text-[10px] bg-slate-200 text-slate-600 px-1.5 py-0.5 rounded font-semibold">
                Inactif
              </span>
            )}
          </div>
          <p className="leading-snug">
            <strong>Non attribuable depuis cet écran :</strong> accorde 11 capacités de base (y compris suppression super-admin) et la gestion des comptes techniques, mais pas Superviseur caisse ni Dérogation logistique seuls. Jamais activé par le rôle <code>identity_admin</code>.
          </p>
        </div>

        <div
          className={`p-2.5 rounded-lg border text-[11px] transition-colors ${
            resolution.governance.hasPlatformBasePrivileges
              ? "bg-slate-900 border-slate-700 text-slate-100"
              : "bg-slate-50/80 border-slate-200 text-slate-500"
          }`}
        >
          <div className="font-bold flex items-center gap-1.5 mb-1">
            <i className="fas fa-server text-slate-500" aria-hidden="true"></i>
            <span className={resolution.governance.hasPlatformBasePrivileges ? "text-white" : "text-slate-800"}>
              Privilèges de plateforme (super-administrateur)
            </span>
            {resolution.governance.hasPlatformBasePrivileges ? (
              <span className="ml-auto text-[10px] bg-amber-400 text-slate-950 px-1.5 py-0.5 rounded font-bold">
                Actifs (détectés)
              </span>
            ) : (
              <span className="ml-auto text-[10px] bg-slate-200 text-slate-600 px-1.5 py-0.5 rounded font-semibold">
                Non détectés
              </span>
            )}
          </div>
          <p className="leading-snug">
            {resolution.governance.hasPlatformBasePrivileges ? (
              <>
                <strong>Accès plateforme complet détecté (au-delà de <code>is_staff</code>) :</strong> toutes les capacités serveur sont actives (y compris supervision caisse, dérogation logistique et gestion des comptes techniques). Non attribuable ni révocable depuis cet écran.
              </>
            ) : (
              <>
                <strong>Non attribuable depuis cet écran :</strong> réservé à l’exploitation serveur (super-administrateur / <code>is_superuser</code>, tous droits sans restriction). Aucun privilège plateforme supplémentaire détecté sur ce compte (le serveur n’expose pas séparément le booléen <code>is_superuser</code>).
              </>
            )}
          </p>
        </div>
      </div>

      {!effectiveIsComplete && (
        <p role="status" className="text-amber-800 bg-amber-50 p-2 rounded border border-amber-200">
          Le serveur ne fournit pas encore le détail de certains profils ({resolution.unknownCatalogSlugs.join(", ")}). Vérifiez leurs autorisations après enregistrement.
        </p>
      )}

      {/* Liste complète des 13 capacités serveur avec provenance établie */}
      <ul className="space-y-1.5">
        {CAPABILITY_DEFINITIONS.map((def) => {
          const isGranted = Boolean(effectiveCapabilities[def.key]);
          const sources = resolution.sourcesByCapability[def.key];
          return (
            <li
              key={def.key}
              className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 leading-snug"
            >
              <span
                className={`inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-bold shrink-0 ${
                  isGranted
                    ? "bg-emerald-100 text-emerald-800 border border-emerald-300"
                    : effectiveIsComplete
                      ? "bg-slate-100 text-slate-600 border border-slate-200"
                      : "bg-amber-100 text-amber-800 border border-amber-200"
                }`}
              >
                {isGranted ? "Autorisé" : effectiveIsComplete ? "Non autorisé" : "À vérifier"}
              </span>{" "}
              <span className="text-slate-800">: {def.label}.</span>
              {def.sensitive && isGranted && (
                <span className="text-[10px] font-bold px-1.5 py-0.2 rounded bg-amber-100 text-amber-900 border border-amber-300">
                  Sensible
                </span>
              )}
              {isGranted && sources.length > 0 && (
                <span className="text-[10px] text-indigo-700 bg-white/90 border border-indigo-100 px-1.5 py-0.2 rounded">
                  Source{sources.length > 1 ? "s" : ""} : {sources.map(formatSourceBadge).join(" + ")}
                </span>
              )}
            </li>
          );
        })}
      </ul>

      {!effectiveSlugs.length && (
        <p className="font-semibold text-slate-700 bg-white/80 p-2 rounded border border-slate-200">
          État « Aucun rôle » : le compte reste actif avec les accès de base (connexion, consultation et brouillons partagés). Pour bloquer toute connexion, suspendez le compte.
        </p>
      )}

      <p className="text-[11px] text-slate-500">
        Toute confirmation de réservation reste soumise au contrat signé, à l’acompte reçu et à la disponibilité revalidée côté serveur.
      </p>
    </section>
  );
}

export function RoleSelectionList({
  roles,
  users,
  selectedSlugs,
  onToggleSlug,
  rolesLoading,
  rolesError,
  onRetryRoles,
  disabledAll = false,
  lockedSlugs = [],
  lockedReason,
}: {
  roles: ApplicationRole[];
  users: User[];
  selectedSlugs: string[];
  onToggleSlug: (slug: string) => void;
  rolesLoading: boolean;
  rolesError: string | null;
  onRetryRoles: () => void;
  disabledAll?: boolean;
  lockedSlugs?: string[];
  lockedReason?: string | null;
}) {
  const grouped = groupAndSortRoles(roles);

  if (rolesLoading) {
    return (
      <p role="status" className="text-xs text-slate-500 py-3">
        Chargement des profils…
      </p>
    );
  }

  if (rolesError) {
    return (
      <div
        role="alert"
        className="rounded-xl border border-red-200 bg-red-50 p-3.5 text-xs text-red-800 space-y-2"
      >
        <p className="font-semibold">
          Impossible de charger les profils ({rolesError}). Votre saisie est conservée.
        </p>
        <button
          type="button"
          className="px-3 py-2 min-h-11 rounded-lg bg-white border border-red-300 font-semibold text-red-800 hover:bg-red-100 underline"
          onClick={onRetryRoles}
        >
          Réessayer le chargement des profils
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {grouped.map((section) => (
        <fieldset key={section.group} className="space-y-2 min-w-0">
          <legend className="text-[11px] font-bold text-slate-700 dark:text-slate-200 uppercase tracking-wider">
            {section.label}
          </legend>
          <p className="text-[11px] text-slate-500 -mt-1">{section.description}</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            {section.roles.map((r) => {
              const info = getRolePresentation(r, users);
              const isSelected = selectedSlugs.includes(r.slug);
              const isUnassignable = r.assignable === false;
              const isLockedSelf = isSelected && lockedSlugs.includes(r.slug);
              const isDisabled = disabledAll || isUnassignable || isLockedSelf;

              return (
                <label
                  key={r.slug}
                  className={`p-3 rounded-xl border transition-all flex items-start gap-3 select-none ${
                    isDisabled ? "opacity-75 cursor-not-allowed" : "cursor-pointer"
                  } ${
                    isSelected
                      ? "border-indigo-600 bg-indigo-50/50 dark:bg-indigo-950/30 ring-1 ring-indigo-600"
                      : "border-slate-200 dark:border-slate-700 hover:border-slate-300 dark:hover:border-slate-600 bg-white dark:bg-slate-700/50"
                  }`}
                >
                  <input
                    type="checkbox"
                    disabled={isDisabled}
                    checked={isSelected}
                    onChange={() => onToggleSlug(r.slug)}
                    className="mt-1 h-4 w-4 rounded text-indigo-600 focus:ring-2 focus:ring-indigo-500 border-slate-300 shrink-0"
                  />
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <span
                        className={`w-5 h-5 rounded-md flex items-center justify-center text-[10px] shrink-0 ${info.iconBgClass} border`}
                      >
                        <i className={`fas ${info.iconClass}`} aria-hidden="true"></i>
                      </span>
                      <span className="text-xs font-bold text-slate-900 dark:text-white leading-snug">
                        {info.title}
                      </span>
                    </div>
                    <p className="text-[11px] text-slate-600 dark:text-slate-300 leading-snug">
                      {info.actionExamples[0] || info.summary}
                    </p>
                    <p className="text-[10px] text-slate-500 dark:text-slate-400 leading-snug">
                      {info.keyLimit}
                    </p>
                    {isUnassignable && (
                      <p className="text-[11px] font-medium text-amber-800 bg-amber-50 border border-amber-200 rounded px-2 py-1">
                        Indisponible avec votre habilitation : profil protégé réservé à un Gérant Métier (owner_manager) ou un administrateur technique (is_staff).
                      </p>
                    )}
                    {isLockedSelf && lockedReason && (
                      <p className="text-[11px] font-medium text-amber-800 bg-amber-50 border border-amber-200 rounded px-2 py-1">
                        {lockedReason}
                      </p>
                    )}
                  </div>
                </label>
              );
            })}
          </div>
        </fieldset>
      ))}
    </div>
  );
}

export function CollaboratorDetailSheet({
  user,
  roles,
  allUsers,
  protection,
  verification,
  togglingActive = false,
  onClose,
  onEdit,
  onResetPassword,
  onToggleActive,
}: {
  user: User;
  roles: ApplicationRole[];
  allUsers: User[];
  protection: AccountProtectionInfo;
  verification?: SavedRightsVerification | null;
  togglingActive?: boolean;
  onClose: () => void;
  onEdit: (u: User) => void;
  onResetPassword: (u: User) => void;
  onToggleActive: (u: User) => void;
}) {
  const groupSlugs = user.group_role_slugs ?? [];
  const assignedSlugs =
    user.assigned_role_slugs ??
    (user.role_slugs ?? []).filter((slug) => !groupSlugs.includes(slug));
  const fullName = [user.first_name, user.last_name].filter(Boolean).join(" ");

  return (
    <AdminDialog
      className="fixed inset-0 z-50 flex items-center justify-center p-2 sm:p-4 bg-slate-900/60 backdrop-blur-xs overflow-y-auto"
      titleId="collaborator-sheet-title"
      onClose={onClose}
    >
      <div className="bg-white dark:bg-slate-800 rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700 max-w-2xl w-full overflow-hidden my-4 sm:my-8">
        {/* En-tête fiche */}
        <div className="px-4 sm:px-6 py-4 border-b border-slate-100 dark:border-slate-700 flex justify-between items-start gap-3 bg-gradient-to-r from-indigo-50/70 to-transparent">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 id="collaborator-sheet-title" className="text-base sm:text-lg font-bold text-slate-900 dark:text-white truncate">
                Fiche collaborateur — {user.display_name}
              </h3>
              {user.is_active ? (
                <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 bg-emerald-50 text-emerald-700 border border-emerald-200 rounded-full text-xs font-bold">
                  <span className="w-1.5 h-1.5 rounded-full bg-emerald-500"></span>
                  Actif
                </span>
              ) : (
                <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 bg-red-50 text-red-700 border border-red-200 rounded-full text-xs font-bold">
                  <span className="w-1.5 h-1.5 rounded-full bg-red-500"></span>
                  Suspendu
                </span>
              )}
            </div>
            <p className="text-xs text-slate-500 mt-0.5">
              Identifiant de connexion : <strong className="font-mono text-slate-700">@{user.username}</strong>
              {fullName && fullName !== user.display_name ? ` — ${fullName}` : ""}
            </p>
          </div>
          <button
            type="button"
            aria-label="Fermer la fiche"
            onClick={onClose}
            className="text-slate-400 hover:text-slate-600 p-2 rounded-lg hover:bg-slate-100 min-h-11 min-w-11 flex items-center justify-center"
          >
            <i className="fas fa-times text-base" aria-hidden="true"></i>
          </button>
        </div>

        <div className="p-4 sm:p-6 space-y-5 max-h-[calc(90vh-140px)] overflow-y-auto">
          {/* Section 1 : Identité & Statut */}
          <section aria-label="Identité et statut du compte" className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-2 text-xs">
            <h4 className="font-bold text-slate-800 uppercase tracking-wider text-[11px] flex items-center gap-1.5">
              <i className="fas fa-id-card text-indigo-500" aria-hidden="true"></i>
              1. Identité & Statut du compte
            </h4>
            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 pt-1">
              <div>
                <dt className="text-slate-500">Identifiant</dt>
                <dd className="font-mono font-semibold text-slate-800">@{user.username}</dd>
              </div>
              <div>
                <dt className="text-slate-500">Adresse email</dt>
                <dd className="font-medium text-slate-800">{user.email || "Non renseignée"}</dd>
              </div>
              <div>
                <dt className="text-slate-500">Statut technique Django (is_staff)</dt>
                <dd className="font-semibold text-slate-800">
                  {user.is_staff ? "Oui — Compte technique protégé (is_staff)" : "Non — Compte applicatif standard"}
                </dd>
              </div>
              <div>
                <dt className="text-slate-500">Dernière connexion</dt>
                <dd className="font-medium text-slate-800">
                  {user.last_login
                    ? new Date(user.last_login).toLocaleString("fr-FR")
                    : "Jamais connecté"}
                </dd>
              </div>
            </dl>
          </section>

          {/* Section 2 : Profils enregistrés par source */}
          <section aria-label="Profils enregistrés" className="rounded-xl border border-slate-200 bg-white p-4 space-y-2.5 text-xs">
            <h4 className="font-bold text-slate-800 uppercase tracking-wider text-[11px] flex items-center gap-1.5">
              <i className="fas fa-tags text-indigo-500" aria-hidden="true"></i>
              2. Profils enregistrés (sources distinctes)
            </h4>
            <div className="space-y-2">
              <div>
                <span className="font-semibold text-slate-600">Rôles applicatifs directs : </span>
                {assignedSlugs.length > 0 ? (
                  <span className="inline-flex flex-wrap gap-1.5 ml-1">
                    {assignedSlugs.map((slug) => {
                      const matched = roles.find((r) => r.slug === slug);
                      const info = getRolePresentation(
                        matched ?? {
                          id: "",
                          name: slug,
                          slug,
                          description: "",
                          is_system_managed: false,
                          is_active: true,
                          created_at: "",
                          updated_at: "",
                        },
                        allUsers,
                      );
                      return (
                        <span
                          key={slug}
                          className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs font-medium border ${info.badgeClass}`}
                        >
                          {info.title}
                        </span>
                      );
                    })}
                  </span>
                ) : (
                  <span className="text-slate-500 italic">Aucun rôle direct</span>
                )}
              </div>
              {groupSlugs.length > 0 && (
                <div>
                  <span className="font-semibold text-slate-600">Rôles hérités par groupe Django : </span>
                  <span className="inline-flex flex-wrap gap-1.5 ml-1">
                    {groupSlugs.map((slug) => (
                      <span
                        key={slug}
                        className="inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border border-slate-300 bg-slate-100 text-slate-700"
                      >
                        {roles.find((r) => r.slug === slug)?.name ?? slug}
                      </span>
                    ))}
                  </span>
                </div>
              )}
            </div>
          </section>

          {/* Section 3 : Droits vérifiés */}
          <AccessSummary
            slugs={assignedSlugs}
            groupSlugs={groupSlugs}
            catalog={roles}
            base={user.base_capabilities}
            active={user.is_active}
            isStaff={user.is_staff}
            mode="verified"
            savedCapabilities={user.capabilities}
            verification={verification}
          />

          {/* Section 4 : Effets réels & protections */}
          {protection.reason && (
            <div role="status" className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
              <i className="fas fa-lock mr-1.5" aria-hidden="true"></i>
              {protection.reason}
            </div>
          )}

          <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-[11px] text-slate-600 leading-relaxed">
            {user.is_active ? (
              <p>
                <strong>Effet d’une suspension :</strong> bloque immédiatement toute connexion et invalide aussitôt les sessions actives de ce collaborateur. Ses profils sont conservés et seront rétablis si vous réactivez le compte.
              </p>
            ) : (
              <p>
                <strong>Effet d’une réactivation :</strong> autorise immédiatement la connexion et rétablit automatiquement les profils conservés ci-dessus.
              </p>
            )}
          </div>
        </div>

        {/* Actions pied de fiche */}
        <div className="px-4 sm:px-6 py-4 border-t border-slate-100 dark:border-slate-700 bg-slate-50/70 flex flex-wrap justify-between items-center gap-2">
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={!protection.canEdit}
              onClick={() => {
                onClose();
                onEdit(user);
              }}
              className="px-3.5 py-2 min-h-11 bg-indigo-600 hover:bg-indigo-700 text-white font-bold rounded-xl text-xs inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              <i className="fas fa-user-pen" aria-hidden="true"></i>
              Modifier profil & droits
            </button>
            <button
              type="button"
              disabled={!protection.canResetPassword}
              onClick={() => {
                onClose();
                onResetPassword(user);
              }}
              className="px-3.5 py-2 min-h-11 bg-white hover:bg-amber-50 text-amber-800 border border-amber-300 font-semibold rounded-xl text-xs inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              <i className="fas fa-key" aria-hidden="true"></i>
              Réinitialiser mot de passe
            </button>
            <button
              type="button"
              disabled={togglingActive || (user.is_active ? !protection.canSuspend : !protection.canReactivate)}
              onClick={() => onToggleActive(user)}
              className={`px-3.5 py-2 min-h-11 font-semibold rounded-xl text-xs inline-flex items-center gap-1.5 border disabled:opacity-50 ${
                user.is_active
                  ? "bg-white hover:bg-red-50 text-red-700 border-red-300"
                  : "bg-emerald-600 hover:bg-emerald-700 text-white border-emerald-600"
              }`}
            >
              <i className={`fas ${user.is_active ? "fa-user-slash" : "fa-user-check"}`} aria-hidden="true"></i>
              {user.is_active ? "Suspendre le compte" : "Réactiver le compte"}
            </button>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-2 min-h-11 text-xs font-semibold text-slate-600 hover:text-slate-900"
          >
            Fermer
          </button>
        </div>
      </div>
    </AdminDialog>
  );
}
