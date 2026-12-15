import { useEffect, useState } from "react";
import { getLogisticsEvents, getVisitAppointments } from "../api";
import type { HahitantsoaEventDraft, LogisticsEvent, ReservationDraft, VisitAppointment } from "../types";
import { activityDate } from "./CommercialActivityCalendar";

type Scope = "titan" | "hahitantsoa" | "visit";
type Entry = {
  id: string;
  scope: Scope;
  title: string;
  label: string;
  start: string;
  end?: string;
  destination: "reservation-detail" | "stock-preparation" | "logistics-dispatch" | "logistics-returns" | "agenda-visitors";
  param?: string;
};

const captions = { titan: "Titan", hahitantsoa: "Hahitantsoa", visit: "Visites" };
const scopeDots = { titan: "bg-blue-600", hahitantsoa: "bg-violet-600", visit: "bg-teal-600" };
const colors = {
  titan: "border-blue-300 bg-blue-50 text-blue-950",
  hahitantsoa: "border-violet-300 bg-violet-50 text-violet-950",
  visit: "border-teal-300 bg-teal-50 text-teal-950",
};
const dateLabel = new Intl.DateTimeFormat("fr-FR", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
const timeLabel = new Intl.DateTimeFormat("fr-FR", { hour: "2-digit", minute: "2-digit", timeZone: "Indian/Antananarivo" });

function shiftDate(day: string, offset: number) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + offset);
  return date.toISOString().slice(0, 10);
}

function occursOn(entry: Entry, day: string) {
  const start = activityDate(entry.start);
  const end = activityDate(entry.end) ?? start;
  return start !== null && end !== null && start <= day && day <= end;
}

export default function DashboardWeekAgenda({ drafts, eventDrafts, onNavigate }: {
  drafts: ReservationDraft[];
  eventDrafts: HahitantsoaEventDraft[];
  onNavigate: (scope: Entry["destination"] | "planning", param?: string) => void;
}) {
  const today = activityDate(new Date().toISOString())!;
  const [start, setStart] = useState(today);
  const [selected, setSelected] = useState(today);
  const [scope, setScope] = useState<Scope | "all">("all");
  const [operations, setOperations] = useState<LogisticsEvent[] | null>(null);
  const [visits, setVisits] = useState<VisitAppointment[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    void Promise.allSettled([
      getLogisticsEvents(controller.signal),
      getVisitAppointments(undefined, controller.signal),
    ]).then(([logistics, appointments]) => {
      if (controller.signal.aborted) return;
      setOperations(logistics.status === "fulfilled" ? logistics.value : null);
      setVisits(appointments.status === "fulfilled" ? appointments.value : null);
      setLoading(false);
    });
    return () => controller.abort();
  }, [retry]);

  const confirmedTitan = drafts.filter(d => (d.commercial_status ?? d.status) === "confirmed");
  const confirmedHahit = eventDrafts.filter(d => (d.commercial_status ?? d.status) === "confirmed");
  const dossiers = new Map<string, Entry>();
  for (const draft of confirmedTitan) {
    dossiers.set(`titan:${draft.id}`, {
      id: draft.id, scope: "titan", title: draft.customer_display_name || draft.public_reference,
      label: "Location confirmée", start: draft.start_at, end: draft.end_at,
      destination: "reservation-detail", param: `titan:${draft.id}`,
    });
  }
  for (const draft of confirmedHahit) {
    dossiers.set(`hahitantsoa:${draft.id}`, {
      id: draft.id, scope: "hahitantsoa", title: draft.event_name || draft.public_reference,
      label: "Événement confirmé", start: draft.start_at, end: draft.end_at,
      destination: "reservation-detail", param: `hahitantsoa:${draft.id}`,
    });
  }
  const entries = [...dossiers.values()];
  for (const operation of operations ?? []) {
    const dossier = operation.reservation_draft
      ? dossiers.get(`titan:${operation.reservation_draft}`)
      : dossiers.get(`hahitantsoa:${operation.hahitantsoa_event_draft}`);
    const scheduled = operation.scheduled_at || operation.executed_at;
    if (!dossier || !scheduled || operation.status === "cancelled") continue;
    const [label, destination] = operation.event_type === "preparation"
      ? ["Préparation", "stock-preparation"] as const
      : operation.operation === "outbound"
        ? ["Sortie / livraison", "logistics-dispatch"] as const
        : ["Retour", "logistics-returns"] as const;
    entries.push({
      id: operation.id, scope: dossier.scope, title: dossier.title, start: scheduled,
      label, destination,
    });
  }
  for (const visit of visits ?? []) {
    if (visit.status === "cancelled") continue;
    entries.push({
      id: visit.id, scope: "visit", title: visit.customer_display_name, label: "Visite",
      start: visit.scheduled_at, destination: "agenda-visitors",
    });
  }

  const visible = entries.filter(entry => scope === "all" || entry.scope === scope)
    .sort((a, b) => Date.parse(a.start) - Date.parse(b.start));
  const week = Array.from({ length: 7 }, (_, i) => shiftDate(start, i));
  const selectedEntries = visible.filter(entry => occursOn(entry, selected));

  function goTo(day: string) {
    setStart(day);
    setSelected(day);
  }

  const labelDay = (day: string) => dateLabel.format(new Date(day + "T00:00:00Z"));
  const buttonClass = "rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-blue-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700";

  return (
    <section aria-labelledby="dashboard-agenda" className="min-w-0 rounded-2xl border border-slate-200 border-t-4 border-t-blue-600 bg-white p-4 shadow-sm sm:p-6">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 id="dashboard-agenda" className="text-xl font-bold tracking-tight text-slate-950"><i aria-hidden="true" className="fas fa-calendar-week mr-2 text-blue-700" />Planning des 7 prochains jours</h3>
          <p className="text-sm text-slate-600">{labelDay(start)} – {labelDay(week[6])} · Heure de Madagascar</p>
        </div>
        <button type="button" className="rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-800 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700" onClick={() => onNavigate("planning")}>Ouvrir le planning</button>
      </div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <button type="button" className={buttonClass} aria-label="Semaine précédente" onClick={() => goTo(shiftDate(start, -7))}>‹</button>
        <button type="button" className={buttonClass} onClick={() => goTo(today)}>Aujourd’hui</button>
        <button type="button" className={buttonClass} aria-label="Semaine suivante" onClick={() => goTo(shiftDate(start, 7))}>›</button>
        <label className="ml-auto flex items-center gap-2 text-sm text-slate-700">Volet
          <select className={buttonClass} value={scope} onChange={event => setScope(event.target.value as typeof scope)}>
            <option value="all">Tous</option>
            <option value="titan">Titan</option>
            <option value="hahitantsoa">Hahitantsoa</option>
            <option value="visit">Visites</option>
          </select>
        </label>
      </div>
      <ul aria-label="Légende du planning" className="mb-3 flex flex-wrap gap-2 text-xs font-semibold text-slate-700">
        {(Object.keys(captions) as Scope[]).map(item => (
          <li key={item} className="flex items-center gap-1.5 rounded-full border border-slate-200 bg-white px-2.5 py-1">
            <span aria-hidden="true" className={`size-2 rounded-full ${scopeDots[item]}`} />
            {captions[item]}
          </li>
        ))}
      </ul>
      {loading && <p role="status" className="mb-3 text-sm text-slate-600">Chargement des visites et des opérations logistiques…</p>}
      {!loading && (operations === null || visits === null) && (
        <p role="status" className="mb-3 text-sm text-amber-800">
          Planning partiel · {operations === null ? "Logistique indisponible. " : ""}{visits === null ? "Visites indisponibles. " : ""}
          <button type="button" className="underline" onClick={() => setRetry(n => n + 1)}>Réessayer</button>
        </p>
      )}
      <div className="grid grid-cols-7 gap-1 sm:gap-2">
        {week.map(day => {
          const events = visible.filter(entry => occursOn(entry, day));
          return (
            <div key={day} className={`min-w-0 rounded-xl border p-1 sm:p-2 ${day === selected ? "border-blue-300 bg-blue-50" : "border-slate-200 bg-slate-50"}`}>
              <button type="button" aria-label={`Agenda du ${day}`} aria-pressed={day === selected} aria-current={day === today ? "date" : undefined} onClick={() => setSelected(day)}
                className={`w-full rounded-md px-0.5 py-2 text-xs font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700 ${day === selected ? "bg-blue-700 text-white" : "text-slate-800 hover:bg-slate-200"}`}>
                <span className="hidden sm:inline">{labelDay(day)}</span><span className="sm:hidden">{Number(day.slice(8))}</span>
                <span className="mt-1 block tabular-nums">{events.length}</span>
                <span aria-hidden="true" className={`mt-0.5 block text-[0.625rem] ${day === today ? "" : "invisible"}`}>Auj.</span>
              </button>
              <div className="hidden space-y-1 pt-1 lg:block">
                {events.slice(0, 2).map(entry => (
                  <button key={`${entry.destination}:${entry.id}`} type="button" onClick={() => setSelected(day)}
                    className={`w-full break-words rounded border-l-2 p-1.5 text-left text-xs ${colors[entry.scope]}`}>
                    <span className="block font-medium">{entry.title}</span>
                    <span>{captions[entry.scope]} · {entry.label}</span>
                  </button>
                ))}
                {events.length > 2 && (
                  <button type="button" onClick={() => setSelected(day)} className="text-xs font-semibold text-indigo-800 underline">+{events.length - 2} autres</button>
                )}
              </div>
            </div>
          );
        })}
      </div>
      <div className="mt-4 rounded-xl border border-slate-200 bg-slate-50 p-3">
        <h4 className="font-semibold text-slate-900">Agenda · {labelDay(selected)}</h4>
        {selectedEntries.length === 0 ? <p className="mt-2 text-sm text-slate-600">Aucun événement disponible pour cette journée.</p> : (
          <ul aria-label="Programme de la journée sélectionnée" className="mt-2 grid gap-2 sm:grid-cols-2">
            {selectedEntries.map(entry => (
              <li key={`${entry.destination}:${entry.id}`}>
                <button type="button" onClick={() => onNavigate(entry.destination, entry.param)}
                  className={`flex w-full gap-3 rounded-lg border-l-4 p-2 text-left text-sm ${colors[entry.scope]}`}>
                  <span className="shrink-0 tabular-nums">{activityDate(entry.start) === selected ? timeLabel.format(new Date(entry.start)) : "En cours"}</span>
                  <span className="min-w-0 break-words"><strong className="block">{entry.title}</strong>{captions[entry.scope]} · {entry.label}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
