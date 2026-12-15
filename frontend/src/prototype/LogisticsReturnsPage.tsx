import React, { useState, useEffect, useRef, useMemo } from "react";
import {
  createReturnOperation,
  getLogisticsEvents,
  getReturnOperations,
  validateReturnOperation,
} from "../api";
import type {
  InventoryReturnOperation,
  InventoryReturnOperationCreatePayload,
  InventoryReturnOperationLine,
  LogisticsEvent,
} from "../types";
import { titanLateReturnPenaltyRate } from "../utils";

type FilterCategory = "Tous" | "En retard" | "Aujourd'hui" | "À venir";

const CONDITION_LABELS: Record<InventoryReturnOperationLine["condition_status"], string> = {
  intact: "Bon état",
  damaged: "Cassé",
  missing: "Manquant",
  mixed: "Mixte (conforme et casse)",
};

function categorizeByDate(createdAt: string): FilterCategory {
  const date = new Date(createdAt);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const tomorrow = new Date(today);
  tomorrow.setDate(tomorrow.getDate() + 1);

  if (date < today) return "En retard";
  if (date >= today && date < tomorrow) return "Aujourd'hui";
  return "À venir";
}

function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString("fr-FR", {
    day: "numeric",
    month: "long",
    year: "numeric",
  });
}

export default function LogisticsReturnsPage({ onNavigate, param }: { onNavigate: (scope: any, param?: string) => void; param?: string }) {
  const [filter, setFilter] = useState<FilterCategory>("Tous");
  const [toast, setToast] = React.useState<{message: string, type: 'info'|'success'|'warning'|'error'} | null>(null);
  const [operations, setOperations] = useState<InventoryReturnOperation[]>([]);
  const [logisticsEvents, setLogisticsEvents] = useState<LogisticsEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyReturnId, setBusyReturnId] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const loadData = (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);

    Promise.all([
      getReturnOperations(signal),
      getLogisticsEvents(signal).catch(() => []),
    ])
      .then(([opsData, eventsData]) => {
        setOperations(Array.isArray(opsData) ? opsData : []);
        setLogisticsEvents(Array.isArray(eventsData) ? eventsData : []);
        setLoading(false);
      })
      .catch((err) => {
        if (err.name !== "AbortError") {
          setError(err.message || "Erreur lors du chargement des retours");
          setLoading(false);
        }
      });
  };

  useEffect(() => {
    abortRef.current = new AbortController();
    loadData(abortRef.current.signal);
    return () => abortRef.current?.abort();
  }, []);

  const showToast = (message: string, type: 'info'|'success'|'warning'|'error' = 'info') => {
    setToast({message, type});
    setTimeout(() => setToast(null), 3000);
  };

  const handleStartReturnFromOutbound = async (evt: LogisticsEvent) => {
    if (busyReturnId === evt.id) return;
    setBusyReturnId(evt.id);
    try {
      const payload: InventoryReturnOperationCreatePayload = {
        logistics_event: evt.id,
        reservation_draft: evt.reservation_draft || undefined,
        hahitantsoa_event_draft: evt.hahitantsoa_event_draft || undefined,
        notes: `Retour réceptionné depuis l'événement logistique ${evt.id.slice(0, 8)}.`,
        lines: (evt.item_lines || []).map((line) => ({
          inventory_item: line.inventory_item,
          expected_quantity: line.quantity,
          returned_quantity: line.quantity,
          conforming_quantity: line.quantity,
          damaged_quantity: 0,
          missing_quantity: 0,
          condition_status: "intact",
          notes: "",
        })),
      };
      const created = await createReturnOperation(payload);
      setOperations((current) => [created, ...current]);
      showToast("Retour créé avec succès. Vous pouvez maintenant procéder au contrôle.", "success");
    } catch (err: any) {
      showToast(err?.message || "Impossible de créer le retour.", "error");
    } finally {
      setBusyReturnId(null);
    }
  };

  const handleValidateReturn = async (returnOperation: InventoryReturnOperation) => {
    if (returnOperation.status === "validated") return;
    setBusyReturnId(returnOperation.id);
    try {
      const validated = await validateReturnOperation(returnOperation.id);
      setOperations((current) => current.map((item) => item.id === validated.id ? validated : item));
      showToast("Retour validé et mouvements de stock enregistrés.", "success");
    } catch (err: any) {
      showToast(err?.message || "Impossible de valider le retour.", "error");
    } finally {
      setBusyReturnId(null);
    }
  };

  const scopedOperations = operations.filter((operation) =>
    !param || (param.startsWith("titan:")
      ? operation.reservation_draft === param.slice("titan:".length)
      : param.startsWith("hahitantsoa:")
        ? operation.hahitantsoa_event_draft === param.slice("hahitantsoa:".length)
        : true),
  );
  const filteredData = filter === "Tous"
    ? scopedOperations
    : scopedOperations.filter(r => categorizeByDate(r.created_at) === filter);

  const eligibleOutboundEvents = useMemo(() => {
    const existingLogisticsEventIds = new Set(operations.map((op) => op.logistics_event).filter(Boolean));
    return logisticsEvents.filter(
      (evt) =>
        (evt.status === "completed" || evt.signature_received) &&
        (evt.event_type === "delivery" || evt.event_type === "handover") &&
        !existingLogisticsEventIds.has(evt.id) &&
        evt.item_lines &&
        evt.item_lines.length > 0 &&
        (!param ||
          (param.startsWith("titan:")
            ? evt.reservation_draft === param.slice("titan:".length)
            : param.startsWith("hahitantsoa:")
              ? evt.hahitantsoa_event_draft === param.slice("hahitantsoa:".length)
              : true))
    );
  }, [logisticsEvents, operations, param]);

  if (loading) {
    return (
      <div className="space-y-6">
        <div className="bg-white dark:bg-slate-800 rounded-xl shadow-sm border border-slate-200 dark:border-slate-700 p-12 text-center">
          <div className="animate-spin inline-block w-8 h-8 border-4 border-tit-500 border-t-transparent rounded-full mb-4"></div>
          <p className="text-slate-500 dark:text-slate-400 font-medium">Chargement des retours...</p>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="space-y-6">
        <div className="bg-white dark:bg-slate-800 rounded-xl shadow-sm border border-slate-200 dark:border-slate-700 p-12 text-center">
          <i className="fas fa-exclamation-triangle text-4xl text-red-400 mb-4"></i>
          <p className="text-red-600 dark:text-red-400 font-medium mb-2">Erreur de chargement</p>
          <p className="text-sm text-slate-500 dark:text-slate-400">{error}</p>
          <button
            className="mt-4 px-4 py-2 bg-tit-600 text-white font-bold rounded-lg hover:bg-tit-700"
            onClick={() => {
              setLoading(true);
              setError(null);
              abortRef.current = new AbortController();
              getReturnOperations(abortRef.current.signal)
                .then((data) => { setOperations(data); setLoading(false); })
                .catch((err) => { if (err.name !== "AbortError") { setError(err.message); setLoading(false); } });
            }}
          >
            <i className="fas fa-redo mr-2"></i>Réessayer
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="bg-white dark:bg-slate-800 rounded-xl shadow-sm border border-slate-200 dark:border-slate-700 overflow-hidden">
        <div className="p-4 border-b border-slate-200 dark:border-slate-700 flex items-center justify-between">
          <div className="flex gap-2">
            {(["Tous", "En retard", "Aujourd'hui", "À venir"] as FilterCategory[]).map(f => (
              <button 
                key={f}
                onClick={() => setFilter(f)}
                className={`px-3 py-1.5 text-sm font-medium rounded-full ${
                  filter === f 
                    ? (f === "En retard" ? "bg-red-600 text-white" : "bg-slate-800 text-white") 
                    : (f === "En retard" ? "bg-red-50 dark:bg-red-900/30 text-red-600 dark:text-red-400 hover:bg-red-100 dark:bg-red-900/50" : "bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 hover:bg-slate-200 dark:bg-slate-700")
                }`}
              >
                {f}
              </button>
            ))}
          </div>
        </div>

        {eligibleOutboundEvents.length > 0 && (
          <div className="m-4 p-4 rounded-xl border border-blue-200 bg-blue-50/80 dark:border-blue-800 dark:bg-blue-950/40">
            <div className="flex items-center justify-between mb-3">
              <div>
                <h3 className="font-extrabold text-blue-900 dark:text-blue-200 flex items-center gap-2">
                  <i className="fas fa-truck-ramp-box text-tit-600" />
                  Sorties livrées / remises en attente de retour ({eligibleOutboundEvents.length})
                </h3>
                <p className="text-xs text-blue-700 dark:text-blue-300 mt-0.5">
                  Ces expéditions sont terminées mais leur retour n'a pas encore été ouvert.
                </p>
              </div>
            </div>
            <div className="divide-y divide-blue-200/60 dark:divide-blue-800/60">
              {eligibleOutboundEvents.map((evt) => (
                <div key={evt.id} className="py-2.5 flex flex-wrap items-center justify-between gap-3">
                  <div>
                    {evt.delivery_note_reference && (
                      <span className="mr-2 px-2.5 py-0.5 text-xs font-mono font-bold rounded bg-amber-100 text-amber-900 border border-amber-300">
                        BL : {evt.delivery_note_reference}
                      </span>
                    )}
                    <span className="font-bold text-slate-800 dark:text-slate-100 font-mono">
                      Dossier : {evt.dossier_reference || (evt.domain === "hahitantsoa" ? "Hahitantsoa" : "Titan")}
                    </span>
                    <span className="ml-2 text-xs text-slate-600 dark:text-slate-300 font-medium">
                      • {evt.customer_name || evt.contact_name ? `Client : ${evt.customer_name || evt.contact_name}` : "Sans contact"} • {evt.item_lines?.length || 0} article(s)
                    </span>
                  </div>
                  <button
                    type="button"
                    className="px-3.5 py-1.5 bg-tit-600 hover:bg-tit-700 text-white font-bold rounded-lg text-xs flex items-center gap-1.5 shadow-sm transition"
                    disabled={busyReturnId === evt.id}
                    onClick={() => void handleStartReturnFromOutbound(evt)}
                  >
                    <i className={`fas ${busyReturnId === evt.id ? "fa-spinner fa-spin" : "fa-plus"}`} />
                    <span>Réceptionner le retour</span>
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}
        
        <div className="divide-y divide-slate-100" data-tutorial="returns-list">
          {filteredData.map((retour, retourIndex) => (
            <div key={retour.id} className="p-6">
              <div className="flex justify-between items-start mb-4">
                <div>
                  <div className="flex flex-wrap items-center gap-2.5">
                    {retour.return_note_reference ? (
                      <span className="px-2.5 py-0.5 text-base font-mono font-black rounded-lg bg-purple-100 text-purple-900 border border-purple-300">
                        BR : {retour.return_note_reference}
                      </span>
                    ) : (
                      <span className="font-extrabold text-base text-slate-800 dark:text-slate-100">
                        Opération de retour
                      </span>
                    )}
                    {retour.delivery_note_reference && (
                      <span className="px-2.5 py-0.5 text-xs font-mono font-bold rounded-lg bg-amber-100 text-amber-900 border border-amber-300">
                        BL : {retour.delivery_note_reference}
                      </span>
                    )}
                    <span className="text-sm font-semibold text-slate-500 dark:text-slate-400 flex items-center gap-1.5">
                      <span>• Dossier :</span>
                      <span
                        className="text-tit-600 dark:text-tit-400 hover:underline cursor-pointer font-bold font-mono"
                        onClick={() => onNavigate(
                          retour.domain === "hahitantsoa" || retour.hahitantsoa_event_draft ? "h-event-draft-detail" : "reservation-detail",
                          retour.hahitantsoa_event_draft || retour.reservation_draft || undefined,
                        )}
                      >
                        {retour.dossier_reference || (retour.domain === "hahitantsoa" ? "Hahitantsoa" : "Titan")}
                      </span>
                    </span>
                    {retour.domain && (
                      <span className={`px-2 py-0.5 text-xs font-bold rounded-full ${
                        retour.domain === "hahitantsoa"
                          ? "bg-purple-100 text-purple-800 dark:bg-purple-900/50 dark:text-purple-300"
                          : "bg-blue-100 text-blue-800 dark:bg-blue-900/50 dark:text-blue-300"
                      }`}>
                        {retour.domain === "hahitantsoa" ? "Hahitantsoa" : "Titan"}
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-4 mt-2">
                    {retour.customer_name && (
                      <p className="text-sm text-slate-800 dark:text-slate-200 font-bold">
                        <i className="fas fa-user mr-2 text-slate-400"></i>
                        Client : {retour.customer_name}
                      </p>
                    )}
                    <p className="text-sm text-slate-600 dark:text-slate-400 font-medium">
                      <i className="fas fa-clock mr-2 text-slate-400"></i>
                      Retour attendu le : <span className="font-bold">{formatDate(retour.created_at)}</span>
                    </p>
                    {retour.status && (
                      <p className={`text-sm font-bold px-2 rounded ${
                        retour.status === "draft" ? "bg-amber-50 dark:bg-amber-900/30 text-amber-600 dark:text-amber-400" :
                        "bg-emerald-50 dark:bg-emerald-900/30 text-emerald-600 dark:text-emerald-400"
                      }`}>
                        {retour.status === "draft" ? "Brouillon" : "Validé"}
                      </p>
                    )}
                    {categorizeByDate(retour.created_at) === "En retard" && (
                      <p className="text-sm text-amber-600 dark:text-amber-400 font-bold bg-amber-50 dark:bg-amber-900/30 px-2 rounded">
                        <i className="fas fa-exclamation-triangle mr-2"></i>
                        Pénalité retard applicable : {titanLateReturnPenaltyRate * 100}% / jour
                      </p>
                    )}
                  </div>
                </div>
                <div>
                    <span className={`px-3 py-1 text-sm font-bold rounded-full ${retour.status === "validated" ? "bg-emerald-100 dark:bg-emerald-900/50 text-emerald-700 dark:text-emerald-400" : "bg-amber-100 dark:bg-amber-900/50 text-amber-700 dark:text-amber-400"}`}>
                    {retour.status === "validated" ? "Retour validé" : "En attente de retour"}
                  </span>
                </div>
              </div>
              
              <div className="bg-slate-50 dark:bg-slate-900/50 rounded-lg border border-slate-200 dark:border-slate-700 overflow-hidden mt-4">
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="border-b border-slate-200 dark:border-slate-700 bg-slate-100 dark:bg-slate-800 text-xs font-bold text-slate-500 dark:text-slate-400 uppercase tracking-wider">
                      <th className="p-3">Article</th>
                      <th className="p-3 text-right">Attendu</th>
                      <th className="p-3 text-right">Retourné</th>
                      <th className="p-3">État au retour</th>
                      <th className="p-3">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200 text-sm">
                    {retour.lines.map(line => (
                      <tr key={line.id} className={`bg-white dark:bg-slate-800 ${line.condition_status === "mixed" ? 'bg-purple-50 dark:bg-purple-900/30' : ''}`}>
                        <td className="p-3 font-bold text-slate-800 dark:text-slate-100">
                          {line.inventory_item}
                          {line.condition_status === "mixed" && (
                            <span className="ml-2 text-[10px] bg-purple-200 text-purple-800 px-2 py-0.5 rounded-full font-bold uppercase tracking-wider">
                              Mixte
                            </span>
                          )}
                        </td>
                        <td className="p-3 font-bold text-slate-800 dark:text-slate-100 text-right">{line.expected_quantity}</td>
                        <td className="p-3 text-center">
                          <input 
                            type="number" 
                            className="w-20 text-center border border-slate-300 dark:border-slate-600 rounded-lg px-2 py-1.5 shadow-sm font-bold focus:ring-tit-500 focus:border-tit-500 mx-auto" 
                            value={line.returned_quantity}
                            min={0}
                            readOnly
                            disabled
                          />
                        </td>
                        <td className="p-3">
                          <select className={`border border-slate-300 dark:border-slate-600 rounded px-2 py-1 font-medium w-full ${
                            line.condition_status === "intact" ? "text-emerald-700 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-900/30" : 
                            line.condition_status === "damaged" ? "text-red-700 dark:text-red-400 bg-red-50 dark:bg-red-900/30" : 
                            line.condition_status === "missing" ? "text-amber-700 dark:text-amber-400 bg-amber-50 dark:bg-amber-900/30" : 
                            "text-purple-700 dark:text-purple-400 bg-purple-50 dark:bg-purple-900/30"
                          }`} value={line.condition_status} disabled>
                            <option value="intact" className="text-slate-800 dark:text-slate-100">Bon état</option>
                            <option value="damaged" className="text-slate-800 dark:text-slate-100">Cassé</option>
                            <option value="missing" className="text-slate-800 dark:text-slate-100">Manquant</option>
                            <option value="mixed" className="text-slate-800 dark:text-slate-100">Mixte (conforme et casse)</option>
                          </select>
                        </td>
                        <td className="p-3">
                           {(line.condition_status === "damaged" || line.condition_status === "missing") && (
                            <span className="text-xs font-medium text-red-600 dark:text-red-400" title="La déclaration se fait depuis le bouton Casse/Perte du dossier.">
                              <i className="fas fa-exclamation-circle mr-1"></i>À déclarer
                            </span>
                           )}
                           {line.condition_status === "mixed" && (
                            <span className="text-xs font-medium text-purple-600 dark:text-purple-400" title="Retour mixte : quantités intactes réintégrées, articles endommagés ou manquants à régler en Casse/Perte.">
                              <i className="fas fa-boxes-stacked mr-1"></i>Mixte (conforme + casse)
                            </span>
                           )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              
              {retour.notes && (
                <div className="mt-4 p-3 bg-amber-50 dark:bg-amber-900/30 border border-amber-100 rounded-lg text-sm text-amber-800">
                  <i className="fas fa-info-circle mr-2"></i><strong>Note de retour :</strong> {retour.notes}
                </div>
              )}
              
              <div
                className="mt-4 flex justify-end gap-3 items-center"
                data-tutorial={retourIndex === 0 ? "returns-validation-btn" : undefined}
              >
                <div className="flex gap-2">
                  <button className="px-4 py-2 bg-slate-100 dark:bg-slate-800 text-red-600 dark:text-red-400 font-bold rounded-lg hover:bg-slate-200 dark:bg-slate-700" onClick={() => onNavigate("breakage-loss", retour.reservation_draft ? `titan:${retour.reservation_draft}` : retour.hahitantsoa_event_draft ? `hahitantsoa:${retour.hahitantsoa_event_draft}` : undefined)}>
                    <i className="fas fa-exclamation-triangle mr-2"></i>Déclarer Casse/Perte
                  </button>
                  <button className="px-4 py-2 bg-tit-600 text-white font-bold rounded-lg hover:bg-tit-700 disabled:opacity-50" disabled={busyReturnId === retour.id || retour.status === "validated"} onClick={() => void handleValidateReturn(retour)}>
                    <i className={`fas ${busyReturnId === retour.id ? "fa-spinner fa-spin" : "fa-check"} mr-2`}></i>{retour.status === "validated" ? "Retour validé" : "Valider le retour"}
                  </button>
                </div>
              </div>
            </div>
          ))}
          
          {filteredData.length === 0 && (
            <div className="p-12 text-center text-slate-500 dark:text-slate-400">
              Aucun retour prévu.
            </div>
          )}
        </div>
      </div>
      
      {toast && (
        <div className={`fixed bottom-6 right-6 px-6 py-3 rounded-xl shadow-lg font-medium animate-fade-in z-50 ${
          toast.type === 'success' ? 'bg-emerald-600 text-white' : 
          toast.type === 'warning' ? 'bg-amber-500 text-white' :
          toast.type === 'error' ? 'bg-red-600 text-white' :
          'bg-slate-800 text-white'
        }`}>
          {toast.message}
        </div>
      )}
    </div>
  );
}
