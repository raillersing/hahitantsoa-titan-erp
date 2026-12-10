import { useEffect, useRef, useState } from "react";
import { getCurrentContractFinance, type ContractScanScope, type CurrentContractFinance, type CommercialLedgerEntry } from "../api";
import { DATA_CHANGED_EVENT } from "../liveDataEvents";

const moneyFields = [
  ["effective_contract_total", "Total contractuel"],
  ["commercial_received", "Encaissements commerciaux bruts"],
  ["executed_commercial_refunds", "Remboursements exécutés"],
  ["commercial_net", "Encaissements commerciaux nets"],
  ["remaining_due", "Reste à encaisser"],
  ["overpayment", "Trop-perçu"],
  ["pending_billing_refunds", "Obligations de remboursement en attente"],
  ["caution_received", "Caution reçue (hors solde commercial)"],
  ["night_security_received", "Sécurité de nuit reçue (hors solde commercial)"],
] as const;

export function hasReadableFinance(value: CurrentContractFinance, scope: ContractScanScope, dossierId: string) {
  return value.scope === scope && value.dossier_id === dossierId && value.state === "available" &&
    typeof value.application_id === "string" && value.application_id.trim().length > 0 &&
    typeof value.revision === "number" && Number.isSafeInteger(value.revision) && value.revision > 0 &&
    moneyFields.every(([key]) => typeof value[key] === "string" && /^\d+(?:\.\d{1,2})?$/.test(value[key]));
}

export function hasReadableLedger(ledger: CurrentContractFinance["accounting_ledger"] | null) {
  const isId = (value: unknown) => typeof value === "string" && value.trim().length > 0;
  const optionalId = (value: unknown) => value === null || isId(value);
  const isAmount = (value: unknown) => typeof value === "string" && /^\d+(?:\.\d{1,2})?$/.test(value);
  const validEntry = (entry: CommercialLedgerEntry, statuses: string[]) => entry !== null && typeof entry === "object" &&
    isId(entry.id) && statuses.includes(entry.status) && isAmount(entry.amount) &&
    optionalId(entry.document_id) && optionalId(entry.application_id);
  if (!ledger || typeof ledger.requires_review !== "boolean" || !Array.isArray(ledger.invoices)) return false;
  const seen = new Set();
  return ledger.invoices.every((invoice) => {
    if (!validEntry(invoice, ["open", "settled", "cancelled"]) || seen.has(invoice.id) ||
        !optionalId(invoice.corrected_invoice_id) || !Array.isArray(invoice.credit_notes)) return false;
    seen.add(invoice.id);
    return invoice.credit_notes.every((note) => {
      if (!validEntry(note, ["issued", "applied", "cancelled"]) || seen.has(note.id)) return false;
      seen.add(note.id);
      return true;
    });
  });
}

export function CurrentContractFinancePanel({ scope, dossierId }: { scope: ContractScanScope; dossierId: string }) {
  const [value, setValue] = useState<CurrentContractFinance | null>(null);
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);
  const [readAt, setReadAt] = useState("");
  const request = useRef<AbortController | null>(null);

  useEffect(() => {
    const invalidate = () => {
      request.current?.abort();
      request.current = null;
      setValue(null);
      setReadAt("");
      setLoading(false);
      setMessage("Actualisez la position commerciale après modification du dossier.");
    };
    window.addEventListener(DATA_CHANGED_EVENT, invalidate);
    window.addEventListener("offline", invalidate);
    window.addEventListener("focus", invalidate);
    return () => {
      request.current?.abort();
      request.current = null;
      window.removeEventListener(DATA_CHANGED_EVENT, invalidate);
      window.removeEventListener("offline", invalidate);
      window.removeEventListener("focus", invalidate);
    };
  }, [scope, dossierId]);

  async function refresh() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setValue(null);
    setReadAt("");
    setMessage("");
    try {
      const next = await getCurrentContractFinance(scope, dossierId, controller.signal);
      if (request.current !== controller || controller.signal.aborted) return;
      if (next.scope !== scope || next.dossier_id !== dossierId) {
        setMessage("Position commerciale indisponible.");
      } else {
        setValue(next);
        setReadAt(new Date().toLocaleString("fr-FR"));
        if (!hasReadableFinance(next, scope, dossierId)) {
          setMessage(next.state === "unversioned" ? "Dossier sans révision appliquée vérifiable." : "Position commerciale à vérifier.");
        }
      }
    } catch {
      if (request.current === controller && !controller.signal.aborted) setMessage("Position commerciale indisponible.");
    } finally {
      if (request.current === controller) {
        request.current = null;
        setLoading(false);
      }
    }
  }

  return (
    <section className="my-3 rounded-xl border border-slate-200 p-3" aria-label="Position commerciale vérifiée">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-sm font-semibold">Position commerciale vérifiée</h4>
        <button type="button" className="text-xs underline text-indigo-700" disabled={loading} onClick={() => void refresh()}>
          {loading ? "Lecture…" : "Actualiser le solde"}
        </button>
      </div>
      <p className="text-xs text-slate-600">Lecture ponctuelle de la révision appliquée, hors projection d’avenant. Actualisez avant consultation; cette lecture ne valide pas la clôture.</p>
      {message && <p role="status" className="text-xs text-slate-600">{message}</p>}
      {value && hasReadableFinance(value, scope, dossierId) && (
        <>
          <p className="mt-2 text-xs text-slate-600">Révision V{value.revision} · Lecture du {readAt}</p>
          <dl className="mt-2 grid gap-1 text-xs">
            {moneyFields.map(([key, label]) => (
              <div key={key} className="flex justify-between gap-2">
                <dt>{label}</dt><dd className="font-medium">{value[key]} Ar</dd>
              </div>
            ))}
          </dl>
        </>
      )}
      {value && value.scope === scope && value.dossier_id === dossierId && (
        <div className="mt-3 border-t border-slate-200 pt-3" aria-label="État comptable commercial">
          <h5 className="text-sm font-semibold">État comptable commercial</h5>
          <p className="text-xs text-slate-600">Lecture du {readAt}. Les montants facturés ne sont pas les encaissements. Les statuts sont ceux enregistrés en comptabilité, indépendamment des PDF.</p>
          {value.accounting_ledger && hasReadableLedger(value.accounting_ledger) ? (
            <>
              {value.accounting_ledger.requires_review && <p role="status" className="text-xs text-amber-700">Rattachements ou états comptables à vérifier.</p>}
              {value.accounting_ledger.invoices.length === 0 && <p className="text-xs">Aucune facture commerciale enregistrée.</p>}
              {value.accounting_ledger.invoices.map((invoice) => (
                <div key={invoice.id} className="mt-2 rounded border border-slate-200 p-2 text-xs">
                  <p className="font-medium">Facture {invoice.amount} Ar · {invoice.status === "settled" ? "Réglée" : invoice.status === "open" ? "Ouverte" : "Annulée"}</p>
                  <p className="break-all text-slate-600">Identifiant : {invoice.id}</p>
                  {invoice.corrected_invoice_id && <p className="break-all">Rectifie : {invoice.corrected_invoice_id}</p>}
                  <p className="break-all">Pièce : {invoice.document_id ?? "Non renseignée"}</p>
                  {invoice.credit_notes.map((note) => (
                    <div key={note.id} className="ml-3 mt-1 border-l border-slate-200 pl-2">
                      <p>Avoir {note.amount} Ar · {note.status === "issued" ? "Émis" : note.status === "applied" ? "Appliqué" : "Annulé"}</p>
                      <p className="break-all text-slate-600">Identifiant : {note.id} · Pièce : {note.document_id ?? "Non renseignée"}</p>
                    </div>
                  ))}
                </div>
              ))}
            </>
          ) : <p role="status" className="text-xs">État comptable indisponible ou non vérifiable.</p>}
        </div>
      )}
    </section>
  );
}
