import React, { useEffect, useState } from "react";
import { getAuditEventsPage } from "../api";
import type { AuditEvent, AuditEventPage } from "../types";
import { LoadingSpinner } from "../components";

interface AuditPageProps {
  onNavigate: (scope: any, param?: string) => void;
}

type AuditState =
  | { status: "loading" }
  | { status: "loaded"; pageData: AuditEventPage }
  | { status: "empty" }
  | { status: "error"; message: string };

const PAGE_SIZE_OPTIONS = [25, 50, 100] as const;

function formatDateTime(value: string): string {
  try {
    return new Intl.DateTimeFormat("fr-MG", {
      dateStyle: "short",
      timeStyle: "short",
      timeZone: "Indian/Antananarivo",
    }).format(new Date(value));
  } catch {
    return value;
  }
}

function getActionColor(action: string): string {
  const lower = action.toLowerCase();
  if (lower.includes("create") || lower.includes("ajout")) return "bg-blue-100 text-blue-700";
  if (lower.includes("payment") || lower.includes("paiement")) return "bg-emerald-100 text-emerald-700";
  if (lower.includes("delete") || lower.includes("supprim")) return "bg-red-100 text-red-700";
  if (lower.includes("update") || lower.includes("modif")) return "bg-amber-100 text-amber-700";
  if (lower.includes("login") || lower.includes("connexion")) return "bg-purple-100 text-purple-700";
  if (lower.includes("export")) return "bg-cyan-100 text-cyan-700";
  return "bg-slate-100 text-slate-700";
}

function actionLabel(action: string): string {
  const labels: Record<string, string> = {
    "document.instance_pdf_generated": "PDF généré",
    "identity.role_assigned": "Rôle attribué",
    "billing.invoice_settled": "Facture réglée",
    "identity.login_succeeded": "Connexion réussie",
    "identity.login_failed": "Échec de connexion",
    "hahitantsoa.event_draft.confirmed": "Événement confirmé",
    "payment.created": "Paiement enregistré",
  };
  return labels[action] ?? action.replaceAll("_", " ").replaceAll(".", " · ");
}

function actorLabel(event: AuditEvent): string {
  if (event.actor_display_name) return event.actor_display_name;
  if (event.actor_username) return event.actor_username;
  if (event.actor_id) return `Utilisateur #${event.actor_id}`;
  return "Système";
}

function metadataValue(event: AuditEvent, keys: string[]): string | null {
  for (const key of keys) {
    const value = event.metadata?.[key];
    if (value !== null && value !== undefined && value !== "") return String(value);
  }
  return null;
}

function getOutcome(event: AuditEvent): string {
  return metadataValue(event, ["outcome", "result", "status"]) ?? "Traçabilité enregistrée";
}

function getSeverity(event: AuditEvent): { label: string; className: string } {
  const explicitSeverity = metadataValue(event, ["severity", "risk_level"]);
  const normalized = explicitSeverity?.toLowerCase();
  if (["critical", "critique", "high", "élevée", "elevee"].includes(normalized ?? "")) {
    return { label: "Élevée", className: "bg-red-100 text-red-700" };
  }
  if (["medium", "moyenne", "warning", "avertissement"].includes(normalized ?? "")) {
    return { label: "À surveiller", className: "bg-amber-100 text-amber-700" };
  }
  if (/(delete|supprim|revoke|annul|fail)/i.test(event.action)) {
    return { label: "À surveiller", className: "bg-amber-100 text-amber-700" };
  }
  return { label: "Information", className: "bg-slate-100 text-slate-700" };
}

function extractIp(event: AuditEvent): string {
  const meta = event.metadata;
  if (meta && typeof meta === "object") {
    if (meta.ip_address) return String(meta.ip_address);
    if (meta.ip) return String(meta.ip);
    if (meta.remote_addr) return String(meta.remote_addr);
    if (meta.client_ip) return String(meta.client_ip);
  }
  return "—";
}

function extractDetails(event: AuditEvent): string {
  const meta = event.metadata;
  if (!meta || typeof meta !== "object") return "—";
  const entries = Object.entries(meta).filter(
    ([key]) => !["ip_address", "ip", "remote_addr", "client_ip"].includes(key),
  );
  if (entries.length === 0) return "—";
  return entries
    .map(([key, value]) => {
      if (value === null || value === undefined) return `${key}: —`;
      if (typeof value === "object") return `${key}: ${JSON.stringify(value)}`;
      return `${key}: ${value}`;
    })
    .join(" | ");
}

function targetDisplay(event: AuditEvent): string {
  const ref = metadataValue(event, ["public_reference", "document_reference", "dossier_reference"]);
  if (ref) return `${event.target_type} · ${ref}`;
  return event.target_type;
}

export default function AuditPage({ onNavigate: _onNavigate }: AuditPageProps) {
  const [state, setState] = useState<AuditState>({ status: "loading" });
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [targetType, setTargetType] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<number>(50);
  const [selectedEvent, setSelectedEvent] = useState<AuditEvent | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(search.trim());
      setPage(1);
    }, 250);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: "loading" });
    getAuditEventsPage(
      {
        page,
        page_size: pageSize,
        ...(debouncedSearch ? { search: debouncedSearch } : {}),
        ...(targetType.trim() ? { target_type: targetType.trim() } : {}),
        ...(dateFrom ? { created_after: `${dateFrom}T00:00:00+03:00` } : {}),
        ...(dateTo ? { created_before: `${dateTo}T23:59:59+03:00` } : {}),
      },
      controller.signal,
    )
      .then((pageData) => {
        if (pageData.count === 0) {
          setState({ status: "empty" });
        } else {
          setState({ status: "loaded", pageData });
        }
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setState({
          status: "error",
          message: err instanceof Error ? err.message : "Échec du chargement des événements d'audit.",
        });
      });
    return () => controller.abort();
  }, [page, pageSize, debouncedSearch, targetType, dateFrom, dateTo]);

  return (
    <div className="page active space-y-6">
      <div>
        <h2 className="text-xl font-bold text-slate-900">Journal d'Audit</h2>
        <p className="text-sm text-slate-500">
          Traçabilité append-only paginée côté serveur (heure de Madagascar, Indian/Antananarivo).
        </p>
      </div>

      <div className="bg-white rounded-2xl border border-slate-100 p-6 space-y-5">
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex-1 min-w-[220px]">
            <label className="block text-xs font-medium text-slate-600 mb-1" htmlFor="audit-search">
              Recherche
            </label>
            <input
              id="audit-search"
              type="search"
              placeholder="Utilisateur, action, module ou référence..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="px-4 py-2 rounded-xl border border-slate-200 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 w-full"
            />
          </div>
          <div className="w-44">
            <label className="block text-xs font-medium text-slate-600 mb-1" htmlFor="audit-module">
              Module / entité
            </label>
            <input
              id="audit-module"
              type="text"
              placeholder="ex: payment, user..."
              value={targetType}
              onChange={(e) => {
                setTargetType(e.target.value);
                setPage(1);
              }}
              className="px-3 py-2 rounded-xl border border-slate-200 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 w-full"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-600 mb-1" htmlFor="audit-date-from">
              Du
            </label>
            <input
              id="audit-date-from"
              type="date"
              value={dateFrom}
              onChange={(e) => {
                setDateFrom(e.target.value);
                setPage(1);
              }}
              className="px-3 py-2 rounded-xl border border-slate-200 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-600 mb-1" htmlFor="audit-date-to">
              Au
            </label>
            <input
              id="audit-date-to"
              type="date"
              value={dateTo}
              onChange={(e) => {
                setDateTo(e.target.value);
                setPage(1);
              }}
              className="px-3 py-2 rounded-xl border border-slate-200 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-600 mb-1" htmlFor="audit-page-size">
              Par page
            </label>
            <select
              id="audit-page-size"
              value={pageSize}
              onChange={(e) => {
                setPageSize(Number(e.target.value));
                setPage(1);
              }}
              className="px-3 py-2 rounded-xl border border-slate-200 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500"
            >
              {PAGE_SIZE_OPTIONS.map((size) => (
                <option key={size} value={size}>{size}</option>
              ))}
            </select>
          </div>
        </div>

        {state.status === "loading" && (
          <div className="py-12" aria-live="polite">
            <LoadingSpinner size="md" message="Chargement des événements d'audit..." />
          </div>
        )}

        {state.status === "error" && (
          <div className="bg-red-50 border border-red-200 rounded-xl p-4 text-center" role="alert">
            <p className="text-sm font-medium text-red-800">Événements d'audit indisponibles</p>
            <p className="text-xs text-red-600 mt-1">{state.message}</p>
          </div>
        )}

        {state.status === "empty" && (
          <div className="py-12 text-center" role="status">
            <p className="text-sm text-slate-500">Aucun événement d'audit trouvé.</p>
          </div>
        )}

        {state.status === "loaded" && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
              <span>
                {state.pageData.count} événement(s) — Page {state.pageData.page} / {state.pageData.total_pages}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={state.pageData.page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  className="px-3 py-1.5 rounded-lg border border-slate-200 hover:bg-slate-50 disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  Précédent
                </button>
                <button
                  type="button"
                  disabled={state.pageData.page >= state.pageData.total_pages}
                  onClick={() => setPage((p) => Math.min(state.pageData.total_pages, p + 1))}
                  className="px-3 py-1.5 rounded-lg border border-slate-200 hover:bg-slate-50 disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  Suivant
                </button>
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-sm" aria-label="Événements du journal d'audit">
                <thead>
                  <tr className="text-xs text-slate-500 uppercase bg-slate-50">
                    <th className="text-left px-4 py-3 rounded-l-lg">Date et heure</th>
                    <th className="text-left px-4 py-3">Auteur</th>
                    <th className="text-left px-4 py-3">Action</th>
                    <th className="text-left px-4 py-3">Entité</th>
                    <th className="text-left px-4 py-3">Résultat</th>
                    <th className="text-left px-4 py-3">Niveau</th>
                    <th className="text-left px-4 py-3">Adresse IP</th>
                    <th className="text-right px-4 py-3 rounded-r-lg">Détails</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 text-xs">
                  {state.pageData.results.map((event) => {
                    const severity = getSeverity(event);
                    return (
                      <tr key={event.id} className="hover:bg-slate-50">
                        <td className="px-4 py-3 text-slate-600 whitespace-nowrap" title={event.created_at}>
                          {formatDateTime(event.created_at)}
                        </td>
                        <td className="px-4 py-3 font-semibold text-slate-800 whitespace-nowrap">
                          {actorLabel(event)}
                        </td>
                        <td className="px-4 py-3">
                          <span className={`px-2 py-0.5 rounded inline-block ${getActionColor(event.action)}`} title={event.action}>
                            {actionLabel(event.action)}
                          </span>
                        </td>
                        <td className="px-4 py-3 text-slate-700" title={`${event.target_type} / ${event.target_id}`}>
                          {targetDisplay(event)}
                        </td>
                        <td className="px-4 py-3 text-slate-600">{getOutcome(event)}</td>
                        <td className="px-4 py-3">
                          <span className={`px-2 py-0.5 rounded ${severity.className}`}>{severity.label}</span>
                        </td>
                        <td className="px-4 py-3 text-slate-500 font-mono whitespace-nowrap">{extractIp(event)}</td>
                        <td className="px-4 py-3 text-right">
                          <button
                            type="button"
                            onClick={() => setSelectedEvent(event)}
                            className="text-indigo-600 hover:text-indigo-800 font-medium underline"
                          >
                            Voir
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>

      {selectedEvent && (
        <div
          className="fixed inset-0 z-50 bg-slate-900/40 flex items-center justify-center p-4"
          role="dialog"
          aria-modal="true"
          aria-label="Détails de l'événement d'audit"
        >
          <div className="bg-white rounded-2xl shadow-xl border border-slate-200 max-w-2xl w-full p-6 space-y-4 max-h-[85vh] overflow-y-auto">
            <div className="flex items-start justify-between gap-4">
              <div>
                <h3 className="text-lg font-bold text-slate-900">{actionLabel(selectedEvent.action)}</h3>
                <p className="text-xs text-slate-500 mt-0.5">{formatDateTime(selectedEvent.created_at)} · {actorLabel(selectedEvent)}</p>
              </div>
              <button
                type="button"
                onClick={() => setSelectedEvent(null)}
                className="px-3 py-1.5 rounded-lg border border-slate-200 text-xs font-medium hover:bg-slate-50"
              >
                Fermer
              </button>
            </div>
            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs bg-slate-50 rounded-xl p-4">
              <div>
                <dt className="text-slate-500 font-medium">Action technique</dt>
                <dd className="font-mono text-slate-800 mt-0.5 break-all">{selectedEvent.action}</dd>
              </div>
              <div>
                <dt className="text-slate-500 font-medium">Entité / cible technique</dt>
                <dd className="font-mono text-slate-800 mt-0.5 break-all">{selectedEvent.target_type} / {selectedEvent.target_id}</dd>
              </div>
              <div>
                <dt className="text-slate-500 font-medium">Adresse IP</dt>
                <dd className="font-mono text-slate-800 mt-0.5">{extractIp(selectedEvent)}</dd>
              </div>
              <div>
                <dt className="text-slate-500 font-medium">ID événement</dt>
                <dd className="font-mono text-slate-800 mt-0.5 break-all">{selectedEvent.id}</dd>
              </div>
            </dl>
            <div>
              <p className="text-xs font-semibold text-slate-700 mb-1">Métadonnées</p>
              <pre className="text-xs bg-slate-900 text-slate-100 rounded-xl p-4 overflow-x-auto whitespace-pre-wrap break-words">
                {JSON.stringify(selectedEvent.metadata ?? {}, null, 2)}
              </pre>
            </div>
            <p className="text-xs text-slate-500">Résumé : {extractDetails(selectedEvent)}</p>
          </div>
        </div>
      )}
    </div>
  );
}
