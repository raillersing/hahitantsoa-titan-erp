import { useEffect, useMemo, useState } from "react";
import { getDocumentInstances, getPayments, getReservationDrafts, getHahitantsoaEventDrafts } from "../api";
import type { DocumentInstanceListItem, Payment } from "../types";

const zone = "Indian/Antananarivo";
const dateFormatter = new Intl.DateTimeFormat("en-CA", {
  timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
});

export function activityDate(value: string | null | undefined): string | null {
  if (!value) return null;
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return null;
  const parts = Object.fromEntries(dateFormatter.formatToParts(date).map((p) => [p.type, p.value]));
  return `${parts.year}-${parts.month}-${parts.day}`;
}

type Domain = "all" | "titan" | "hahitantsoa";
type RequestDossier = { id: string; proforma_requested_at?: string | null; contract_signed_at?: string | null; confirmed_at?: string | null };

export function hasDossierMilestoneData(
  titan: RequestDossier[] | null,
  hahitantsoa: RequestDossier[] | null,
  domain: Domain,
  field: "proforma_requested_at" | "contract_signed_at" | "confirmed_at",
): boolean {
  const complete = (rows: RequestDossier[] | null) => rows !== null && rows.every((row) => {
    const value = row[field];
    return value === null || (typeof value === "string" && activityDate(value) !== null);
  });
  return (domain === "hahitantsoa" || complete(titan)) && (domain === "titan" || complete(hahitantsoa));
}

export function aggregateRequests(titan: RequestDossier[], hahitantsoa: RequestDossier[], domain: Domain) {
  const days = new Map<string, number>();
  for (const [scope, dossiers] of [["titan", titan], ["hahitantsoa", hahitantsoa]] as const) {
    if (domain !== "all" && domain !== scope) continue;
    for (const dossier of new Map(dossiers.map((d) => [d.id, d])).values()) {
      const key = activityDate(dossier.proforma_requested_at);
      if (key) days.set(key, (days.get(key) ?? 0) + 1);
    }
  }
  return days;
}

export function aggregateDossierMilestones(titan: RequestDossier[], hahitantsoa: RequestDossier[], domain: Domain, field: "contract_signed_at" | "confirmed_at") {
  const days = new Map<string, number>();
  for (const [scope, dossiers] of [["titan", titan], ["hahitantsoa", hahitantsoa]] as const) {
    if (domain !== "all" && domain !== scope) continue;
    for (const dossier of new Map(dossiers.map((d) => [d.id, d])).values()) {
      const key = activityDate(dossier[field]);
      if (key) days.set(key, (days.get(key) ?? 0) + 1);
    }
  }
  return days;
}

export function aggregateExpiredProformas(documents: DocumentInstanceListItem[], domain: Domain, now: Date) {
  const days = new Map<string, number>();
  for (const doc of new Map(documents.map((d) => [d.id, d])).values()) {
    if (doc.document_type !== "proforma" || doc.status !== "issued" || !doc.issued_at) continue;
    if (domain !== "all" && doc.business_scope !== domain) continue;
    if (!doc.valid_until || !(new Date(doc.valid_until).getTime() < now.getTime())) continue;
    const key = activityDate(doc.valid_until);
    if (key) days.set(key, (days.get(key) ?? 0) + 1);
  }
  return days;
}

export function aggregateIssuedInvoices(documents: DocumentInstanceListItem[], domain: Domain) {
  const days = new Map<string, number>();
  for (const doc of new Map(documents.map((d) => [d.id, d])).values()) {
    if (doc.document_type !== "invoice") continue;
    if (doc.template_key !== "titan.invoice.v1" && doc.template_key !== "hahitantsoa.invoice.v1") continue;
    if (doc.status !== "generated" && doc.status !== "issued") continue;
    if (domain !== "all" && doc.business_scope !== domain) continue;
    const key = activityDate(doc.pdf_generated_at);
    if (key) days.set(key, (days.get(key) ?? 0) + 1);
  }
  return days;
}

type Activity = { proformas: number; transactions: number; received: number; refunds: number };

export function aggregateActivity(documents: DocumentInstanceListItem[], payments: Payment[], domain: Domain) {
  const days = new Map<string, Activity>();
  const day = (key: string) => {
    if (!days.has(key)) days.set(key, { proformas: 0, transactions: 0, received: 0, refunds: 0 });
    return days.get(key)!;
  };
  for (const doc of new Map(documents.map((d) => [d.id, d])).values()) {
    if (doc.document_type !== "proforma" || doc.status !== "issued") continue;
    if (domain !== "all" && doc.business_scope !== domain) continue;
    const key = activityDate(doc.issued_at);
    if (key) day(key).proformas += 1;
  }
  for (const payment of new Map(payments.map((p) => [p.id, p])).values()) {
    if (payment.payment_status !== "confirmed" && payment.payment_status !== "reconciled") continue;
    if (domain === "titan" && !payment.reservation_draft) continue;
    if (domain === "hahitantsoa" && !payment.hahitantsoa_event_draft) continue;
    const key = activityDate(payment.paid_at);
    const amount = Math.round(Number(payment.amount) * 100);
    if (!key || !Number.isSafeInteger(amount) || amount <= 0) continue;
    const row = day(key);
    row.transactions += 1;
    if (payment.payment_kind === "refund") row.refunds += amount;
    else row.received += amount;
  }
  return days;
}

const money = (cents: number) => (cents / 100).toLocaleString("fr-FR", { maximumFractionDigits: 2 }) + " Ar";
const blank: Activity = { proformas: 0, transactions: 0, received: 0, refunds: 0 };

export function summarizeActivity(days: Map<string, Activity>, start: string, end: string): Activity {
  return [...days.entries()].filter(([key]) => key >= start && key <= end).reduce((sum, [, row]) => ({
    proformas: sum.proformas + row.proformas, transactions: sum.transactions + row.transactions,
    received: sum.received + row.received, refunds: sum.refunds + row.refunds,
  }), { ...blank });
}

export default function CommercialActivityCalendar() {
  const [month, setMonth] = useState(() => activityDate(new Date().toISOString())!.slice(0, 7));
  const [domain, setDomain] = useState<Domain>("all");
  const [rangeMode, setRangeMode] = useState<"week" | "month" | "custom">("week");
  const [fromDate, setFromDate] = useState(() => activityDate(new Date().toISOString())!);
  const [toDate, setToDate] = useState(() => activityDate(new Date().toISOString())!);
  const [selected, setSelected] = useState<string | null>(null);
  const [docs, setDocs] = useState<DocumentInstanceListItem[] | null>(null);
  const [payments, setPayments] = useState<Payment[] | null>(null);
  const [invoiceDocs, setInvoiceDocs] = useState<DocumentInstanceListItem[] | null>(null);
  const [titanRequests, setTitanRequests] = useState<RequestDossier[] | null>(null);
  const [hahiRequests, setHahiRequests] = useState<RequestDossier[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const [observedAt, setObservedAt] = useState(() => new Date());
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setDocs(null);
    setPayments(null);
    setInvoiceDocs(null);
    setTitanRequests(null);
    setHahiRequests(null);
    void Promise.allSettled([
      getDocumentInstances({ document_type: "proforma", status: "issued" }, controller.signal),
      getPayments(controller.signal),
      getReservationDrafts(undefined, controller.signal),
      getHahitantsoaEventDrafts(undefined, controller.signal),
      getDocumentInstances({ document_type: "invoice" }, controller.signal),
    ]).then(([d, p, t, h, f]) => {
      if (controller.signal.aborted) return;
      if (d.status === "fulfilled") setDocs(d.value);
      if (p.status === "fulfilled") setPayments(p.value);
      if (t.status === "fulfilled") setTitanRequests(t.value);
      if (h.status === "fulfilled") setHahiRequests(h.value);
      if (f.status === "fulfilled") setInvoiceDocs(f.value);
      setObservedAt(new Date());
      setLoading(false);
    });
    return () => controller.abort();
  }, [retry]);

  const days = useMemo(() => aggregateActivity(docs ?? [], payments ?? [], domain), [docs, payments, domain]);
  const requestDays = useMemo(() => aggregateRequests(titanRequests ?? [], hahiRequests ?? [], domain), [titanRequests, hahiRequests, domain]);
  const invoiceDays = useMemo(() => aggregateIssuedInvoices(invoiceDocs ?? [], domain), [invoiceDocs, domain]);
  const requestsAvailable = hasDossierMilestoneData(titanRequests, hahiRequests, domain, "proforma_requested_at");
  const signedDays = useMemo(() => aggregateDossierMilestones(titanRequests ?? [], hahiRequests ?? [], domain, "contract_signed_at"), [titanRequests, hahiRequests, domain]);
  const confirmedDays = useMemo(() => aggregateDossierMilestones(titanRequests ?? [], hahiRequests ?? [], domain, "confirmed_at"), [titanRequests, hahiRequests, domain]);
  const expiredDays = useMemo(() => aggregateExpiredProformas(docs ?? [], domain, observedAt), [docs, domain, observedAt]);
  const signedAvailable = hasDossierMilestoneData(titanRequests, hahiRequests, domain, "contract_signed_at");
  const confirmedAvailable = hasDossierMilestoneData(titanRequests, hahiRequests, domain, "confirmed_at");
  const expiredAvailable = docs !== null && docs.filter((d) => domain === "all" || d.business_scope === domain).every((d) => d.valid_until !== undefined);
  const [year, monthNumber] = month.split("-").map(Number);
  const count = new Date(Date.UTC(year, monthNumber, 0)).getUTCDate();
  const offset = (new Date(Date.UTC(year, monthNumber - 1, 1)).getUTCDay() + 6) % 7;
  const today = activityDate(observedAt.toISOString())!;
  const todayUtc = Date.parse(today + "T00:00:00Z");
  const weekDates = Array.from({ length: 7 }, (_, index) =>
    new Date(todayUtc - (6 - index) * 86_400_000).toISOString().slice(0, 10));
  const isWeek = rangeMode === "week";
  const visibleDates = isWeek ? weekDates : Array.from({ length: count }, (_, index) =>
    `${month}-${String(index + 1).padStart(2, "0")}`);
  const rangeStart = isWeek ? weekDates[0] : rangeMode === "month" ? `${month}-01` : fromDate;
  const rangeEnd = isWeek ? today : rangeMode === "month" ? `${month}-${String(count).padStart(2, "0")}` : toDate;
  const validRange = Boolean(rangeStart && rangeEnd && rangeStart <= rangeEnd);
  const totals = validRange ? summarizeActivity(days, rangeStart, rangeEnd) : blank;
  const requestTotal = [...requestDays.entries()].filter(([key]) => key >= rangeStart && key <= rangeEnd).reduce((sum, [, n]) => sum + n, 0);
  const invoiceTotal = [...invoiceDays.entries()].filter(([key]) => key >= rangeStart && key <= rangeEnd).reduce((sum, [, n]) => sum + n, 0);
  const countInRange = (values: Map<string, number>) => [...values.entries()].filter(([key]) => key >= rangeStart && key <= rangeEnd).reduce((sum, [, n]) => sum + n, 0);
  const reportDocs = docs !== null && validRange;
  const reportPayments = payments !== null && validRange;

  return <section aria-labelledby="dashboard-commercial-statistics" className="mb-6 rounded-2xl border border-slate-200 border-t-4 border-t-emerald-600 bg-white p-5 shadow-sm">
    <h3 id="dashboard-commercial-statistics" className="text-xl font-bold tracking-tight text-slate-950"><i aria-hidden="true" className="fas fa-chart-column mr-2 text-emerald-700" />Statistiques commerciales et financières</h3>
    <div className="mt-4 space-y-4">
      <div className="flex flex-wrap gap-3">
        <label className="text-sm">Période <select aria-label="Période statistique" value={rangeMode} onChange={(e) => { setRangeMode(e.target.value as typeof rangeMode); setSelected(null); }} className="rounded border p-2"><option value="week">7 derniers jours</option><option value="month">Mois</option><option value="custom">Personnalisée</option></select></label>
        {rangeMode === "custom" && <>
          <label className="text-sm">Du <input aria-label="Début de période" type="date" value={fromDate} onChange={(e) => setFromDate(e.target.value)} className="rounded border p-2" /></label>
          <label className="text-sm">Au <input aria-label="Fin de période" type="date" value={toDate} onChange={(e) => setToDate(e.target.value)} className="rounded border p-2" /></label>
        </>}
        {!isWeek && <label className="text-sm">Mois affiché <input aria-label="Mois du calendrier" type="month" value={month} onChange={(e) => { if (e.target.value) { setMonth(e.target.value); setSelected(null); } }} className="rounded border p-2" /></label>}
        <label className="text-sm">Volet <select value={domain} onChange={(e) => setDomain(e.target.value as Domain)} className="rounded border p-2"><option value="all">Tous</option><option value="titan">Titan</option><option value="hahitantsoa">Hahitantsoa</option></select></label>
        <button type="button" className="text-sm text-indigo-700 underline" onClick={() => setRetry((n) => n + 1)}>Actualiser</button>
      </div>
      {loading ? <p className="text-sm">Chargement des statistiques…</p> : <>
        {(!docs || !payments || !invoiceDocs || !requestsAvailable || !signedAvailable || !confirmedAvailable || !expiredAvailable) && <p className="text-sm text-amber-700" role="alert">Certaines données sont indisponibles. Les indicateurs concernés ne sont pas calculés.</p>}
        {!validRange && <p role="alert" className="text-sm text-rose-700">Choisissez une période valide : la date de début doit précéder ou égaler la date de fin.</p>}
        {validRange && <p className="text-sm font-medium">Statistiques du {rangeStart} au {rangeEnd} inclus.</p>}
        <div className="grid gap-3 xl:grid-cols-2">
          {[
            {
              heading: "Activité commerciale",
              panel: "border-indigo-200 bg-indigo-50/70",
              valueClass: "text-indigo-950",
              icon: "fa-file-lines text-indigo-700",
              metrics: [
                ["Demandes enregistrées", requestsAvailable && validRange ? requestTotal : "—"],
                ["Proformas émis", reportDocs ? totals.proformas : "—"],
                ["Proformas : validité dépassée", expiredAvailable && validRange ? countInRange(expiredDays) : "—"],
                ["Contrats signés", signedAvailable && validRange ? countInRange(signedDays) : "—"],
                ["Réservations confirmées", confirmedAvailable && validRange ? countInRange(confirmedDays) : "—"],
              ],
            },
            {
              heading: "Flux financiers",
              panel: "border-emerald-200 bg-emerald-50/70",
              valueClass: "text-emerald-950",
              icon: "fa-wallet text-emerald-700",
              metrics: [
                ["Factures finales PDF émises", invoiceDocs !== null && validRange ? invoiceTotal : "—"],
                ["Transactions validées", reportPayments ? totals.transactions : "—"],
                ["Encaissements bruts", reportPayments ? money(totals.received) : "—"],
                ["Remboursements", reportPayments ? money(totals.refunds) : "—"],
              ],
            },
          ].map(({ heading, panel, valueClass, icon, metrics }) => (
            <section key={heading} className={`min-w-0 rounded-xl border p-3 sm:p-4 ${panel}`}>
              <h4 className="mb-3 text-sm font-bold text-slate-900"><i aria-hidden="true" className={`fas mr-2 ${icon}`} />{heading}</h4>
              <dl className="grid grid-cols-2 gap-2">
                {metrics.map(([label, value]) => (
                  <div key={label} className="min-w-0 rounded-lg border border-white bg-white/80 p-2.5">
                    <dt className="text-xs font-medium text-slate-700">{label}</dt>
                    <dd className={`mt-1 break-words text-base font-bold tabular-nums sm:text-lg ${valueClass}`}>{value}</dd>
                  </div>
                ))}
              </dl>
            </section>
          ))}
        </div>
        <details className="rounded-lg border border-slate-200 p-3">
          <summary className="cursor-pointer font-medium text-slate-700">Détail par jour</summary>
          <div className="mt-3 space-y-3">
            {rangeMode === "custom" && <p className="text-xs text-slate-500">Détail journalier du mois affiché (indépendant de la période statistique personnalisée).</p>}
            <div className="grid grid-cols-7 gap-1">
              {!isWeek && ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"].map((label) => <span key={label} className="text-center text-xs text-slate-500">{label}</span>)}
              {!isWeek && Array.from({ length: offset }, (_, i) => <span key={`offset-${i}`} />)}
              {visibleDates.map((key) => {
                const row = days.get(key) ?? blank;
                return <button type="button" key={key} aria-pressed={selected === key} aria-label={`Activité du ${key}`} onClick={() => setSelected(key)} className={`min-h-16 rounded border p-1 text-left text-xs ${selected === key ? "border-indigo-600 bg-indigo-50" : "border-slate-100"}`}>
                  <strong>{isWeek ? key.slice(8) + "/" + key.slice(5, 7) : Number(key.slice(8))}</strong><span className="block text-slate-700">D {requestsAvailable ? requestDays.get(key) ?? 0 : "—"}</span><span className="block text-indigo-700">P {docs ? row.proformas : "—"}</span><span className="block text-emerald-700">T {payments ? row.transactions : "—"}</span><span className="block text-slate-700">F {invoiceDocs ? invoiceDays.get(key) ?? 0 : "—"}</span><span className="block text-slate-700">E {expiredAvailable ? expiredDays.get(key) ?? 0 : "—"}</span><span className="block text-slate-700">S {signedAvailable ? signedDays.get(key) ?? 0 : "—"}</span><span className="block text-slate-700">C {confirmedAvailable ? confirmedDays.get(key) ?? 0 : "—"}</span>
                </button>;
              })}
            </div>
            {selected && <p className="text-sm">Le {selected} : {requestsAvailable ? requestDays.get(selected) ?? 0 : "—"} demande(s), {docs ? (days.get(selected) ?? blank).proformas : "—"} proforma(s), {payments ? (days.get(selected) ?? blank).transactions : "—"} transaction(s), {invoiceDocs ? invoiceDays.get(selected) ?? 0 : "—"} facture(s) PDF, {expiredAvailable ? expiredDays.get(selected) ?? 0 : "—"} proforma(s) à validité dépassée, {signedAvailable ? signedDays.get(selected) ?? 0 : "—"} contrat(s) signé(s), {confirmedAvailable ? confirmedDays.get(selected) ?? 0 : "—"} réservation(s) confirmée(s), {payments ? money((days.get(selected) ?? blank).received) : "—"} encaissés, {payments ? money((days.get(selected) ?? blank).refunds) : "—"} remboursés.</p>}
            <p className="text-xs text-slate-500">D : première demande explicitement enregistrée par dossier non supprimé, sans estimation des anciennes demandes. P : documents proforma émis non annulés (révisions incluses). T : paiements confirmés ou rapprochés, datés du paiement. E : proformas actuellement émises non annulées dont la date de validité est dépassée à la dernière actualisation (révisions incluses, ne mesure pas les dossiers perdus). S et C : dates de signature et de confirmation enregistrées sur les dossiers non supprimés, un dossier par volet, sans reconstitution de l’historique effacé. F : documents de facture finale avec date de génération PDF, non annulés (révisions incluses), indépendamment de leur comptabilisation. Fuseau Madagascar. Les encaissements bruts incluent les cautions et autres entrées de fonds ; ils ne constituent pas le chiffre d’affaires.</p>
          </div>
        </details>
      </>}
    </div>
  </section>;
}
