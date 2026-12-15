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

const dayLabel = new Intl.DateTimeFormat("fr-FR", { dateStyle: "full", timeZone: "UTC" });

export default function CommercialActivityCalendar() {
  const [view, setView] = useState<"summary" | "calendar">("summary");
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

  const selectedDate = selected && visibleDates.includes(selected) ? selected : (visibleDates.includes(today) ? today : visibleDates[0]);
  const selectedActivity = days.get(selectedDate) ?? blank;
  const dailyMetrics = [
    ["Demandes enregistrées", requestsAvailable ? requestDays.get(selectedDate) ?? 0 : "—"],
    ["Proformas émis", docs ? selectedActivity.proformas : "—"],
    ["Proformas à validité dépassée", expiredAvailable ? expiredDays.get(selectedDate) ?? 0 : "—"],
    ["Contrats signés", signedAvailable ? signedDays.get(selectedDate) ?? 0 : "—"],
    ["Réservations confirmées", confirmedAvailable ? confirmedDays.get(selectedDate) ?? 0 : "—"],
    ["Factures finales PDF émises", invoiceDocs ? invoiceDays.get(selectedDate) ?? 0 : "—"],
    ["Transactions validées", payments ? selectedActivity.transactions : "—"],
    ["Encaissements bruts", payments ? money(selectedActivity.received) : "—"],
    ["Remboursements", payments ? money(selectedActivity.refunds) : "—"],
  ];

  return <section aria-labelledby="dashboard-commercial-statistics" className="mb-6 rounded-2xl border border-slate-200 border-t-4 border-t-emerald-600 bg-white p-5 shadow-sm">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h3 id="dashboard-commercial-statistics" className="text-xl font-bold tracking-tight text-slate-950"><i aria-hidden="true" className="fas fa-chart-column mr-2 text-emerald-700" />Statistiques commerciales et financières</h3>
      <div role="group" aria-label="Affichage des statistiques" className="inline-flex rounded-xl border border-slate-200 bg-slate-100 p-1">
        {([
          ["summary", "Synthèse", "fa-chart-column"],
          ["calendar", "Calendrier", "fa-calendar-days"],
        ] as const).map(([mode, label, icon]) => (
          <button key={mode} type="button" aria-pressed={view === mode} onClick={() => setView(mode)}
            className={`rounded-lg px-3 py-2 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-emerald-700 ${view === mode ? "bg-white text-emerald-800 shadow-sm" : "text-slate-600 hover:text-slate-900"}`}>
            <i aria-hidden="true" className={`fas mr-1.5 ${icon}`} />{label}
          </button>
        ))}
      </div>
    </div>
    <div className="mt-4 space-y-4">
      <div className="flex flex-wrap gap-3">
        <label className="text-sm">Période <select aria-label="Période statistique" value={rangeMode} onChange={(e) => { setRangeMode(e.target.value as typeof rangeMode); setSelected(null); }} className="rounded border p-2"><option value="week">7 derniers jours</option><option value="month">Mois</option><option value="custom">Personnalisée</option></select></label>
        {rangeMode === "custom" && <>
          <label className="text-sm">Du <input aria-label="Début de période" type="date" value={fromDate} onChange={(e) => setFromDate(e.target.value)} className="rounded border p-2" /></label>
          <label className="text-sm">Au <input aria-label="Fin de période" type="date" value={toDate} onChange={(e) => setToDate(e.target.value)} className="rounded border p-2" /></label>
        </>}
        {(rangeMode === "month" || (rangeMode === "custom" && view === "calendar")) && <label className="text-sm">Mois affiché <input aria-label="Mois du calendrier" type="month" value={month} onChange={(e) => { if (e.target.value) { setMonth(e.target.value); setSelected(null); } }} className="rounded border p-2" /></label>}
        <label className="text-sm">Volet <select value={domain} onChange={(e) => setDomain(e.target.value as Domain)} className="rounded border p-2"><option value="all">Tous</option><option value="titan">Titan</option><option value="hahitantsoa">Hahitantsoa</option></select></label>
        <button type="button" className="text-sm text-indigo-700 underline" onClick={() => setRetry((n) => n + 1)}>Actualiser</button>
      </div>
      {loading ? <p className="text-sm">Chargement des statistiques…</p> : <>
        {(!docs || !payments || !invoiceDocs || !requestsAvailable || !signedAvailable || !confirmedAvailable || !expiredAvailable) && <p className="text-sm text-amber-700" role="alert">Certaines données sont indisponibles. Les indicateurs concernés ne sont pas calculés.</p>}
        {!validRange && <p role="alert" className="text-sm text-rose-700">Choisissez une période valide : la date de début doit précéder ou égaler la date de fin.</p>}
        {validRange && (view === "summary" || rangeMode !== "custom") && <p className="text-sm font-medium">Statistiques du {rangeStart} au {rangeEnd} inclus.</p>}
        {view === "summary" ? <div className="grid gap-3 xl:grid-cols-2">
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
        </div> : <div className="space-y-4">
          {rangeMode === "custom" && <p className="text-xs text-slate-600">Le calendrier suit le mois affiché. La synthèse suit la période personnalisée.</p>}
          <ul aria-label="Légende du calendrier statistique" className="flex flex-wrap gap-2 text-xs font-semibold">
            <li className="rounded-full bg-indigo-100 px-2.5 py-1 text-indigo-900"><i aria-hidden="true" className="fas fa-file-lines mr-1.5" />Proformas émis</li>
            <li className="rounded-full bg-emerald-100 px-2.5 py-1 text-emerald-900"><i aria-hidden="true" className="fas fa-wallet mr-1.5" />Transactions validées</li>
          </ul>
          <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(16rem,0.46fr)]">
            <div className="grid grid-cols-7 gap-1 sm:gap-2">
              {!isWeek && ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"].map(label => <span key={label} className="py-1 text-center text-xs font-semibold text-slate-600">{label}</span>)}
              {!isWeek && Array.from({ length: offset }, (_, i) => <span key={`offset-${i}`} />)}
              {visibleDates.map(key => {
                const row = days.get(key) ?? blank;
                const active = key === selectedDate;
                const proformas = docs ? row.proformas : "—";
                const transactions = payments ? row.transactions : "—";
                return (
                  <button key={key} type="button" aria-current={key === today ? "date" : undefined} aria-pressed={active}
                    aria-label={`${dayLabel.format(new Date(key + "T00:00:00Z"))}, proformas émis ${proformas}, transactions validées ${transactions}`}
                    onClick={() => setSelected(key)}
                    className={`flex min-h-20 min-w-0 flex-col gap-1 rounded-xl border p-1 text-left text-xs focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-emerald-700 sm:min-h-24 sm:p-2 ${active ? "border-emerald-700 bg-emerald-50 ring-1 ring-emerald-700" : "border-slate-200 bg-slate-50 hover:border-emerald-500 hover:bg-white"}`}>
                    <span className={`self-start rounded-md px-0.5 text-[0.625rem] font-bold tabular-nums sm:px-1 sm:text-xs ${key === today ? "bg-emerald-700 text-white" : "text-slate-800"}`}>
                      {isWeek ? `${key.slice(8)}/${key.slice(5, 7)}` : Number(key.slice(8))}
                    </span>
                    <span className={`flex w-full flex-wrap items-center justify-center gap-0.5 rounded-md py-0.5 font-semibold tabular-nums sm:justify-start sm:gap-1.5 sm:px-1.5 ${typeof proformas === "number" && proformas > 0 ? "bg-indigo-100 text-indigo-900" : "text-slate-600"}`}><i aria-hidden="true" className="fas fa-file-lines text-[0.625rem]" />{proformas}</span>
                    <span className={`flex w-full flex-wrap items-center justify-center gap-0.5 rounded-md py-0.5 font-semibold tabular-nums sm:justify-start sm:gap-1.5 sm:px-1.5 ${typeof transactions === "number" && transactions > 0 ? "bg-emerald-100 text-emerald-900" : "text-slate-600"}`}><i aria-hidden="true" className="fas fa-wallet text-[0.625rem]" />{transactions}</span>
                  </button>
                );
              })}
            </div>
            <section aria-label="Statistiques de la journée sélectionnée" className="rounded-xl border border-slate-200 bg-slate-50 p-3 sm:p-4">
              <h4 aria-live="polite" className="mb-3 font-bold capitalize text-slate-900">{dayLabel.format(new Date(selectedDate + "T00:00:00Z"))}</h4>
              <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-2">
                {dailyMetrics.map(([label, value]) => (
                  <div key={label} className="min-w-0 rounded-lg bg-white p-2.5">
                    <dt className="text-xs font-medium text-slate-700">{label}</dt>
                    <dd className="mt-1 break-words font-bold tabular-nums text-slate-900">{value}</dd>
                  </div>
                ))}
              </dl>
            </section>
          </div>
        </div>}
        <details className="text-xs text-slate-600">
          <summary className="cursor-pointer font-semibold text-slate-700">Définition des indicateurs</summary>
          <p className="mt-2">Les demandes comptent la première demande enregistrée par dossier non supprimé. Les proformas émis et expirés incluent les révisions non annulées. Les signatures et confirmations suivent les dates enregistrées sur les dossiers. Les transactions sont datées du paiement confirmé ou rapproché. Les factures suivent la génération du PDF final non annulé, indépendamment de sa comptabilisation. Les encaissements bruts incluent les cautions et autres entrées de fonds. Le chiffre d’affaires suit des règles distinctes. Fuseau Madagascar.</p>
        </details>
      </>}
    </div>
  </section>;
}
