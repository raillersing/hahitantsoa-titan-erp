import { useState } from "react";
import { registerProformaRequest } from "../api";
import type { ReservationDraft, HahitantsoaEventDraft } from "../types";

type Props = {
  domain: "titan" | "hahitantsoa";
  draftId: string;
  requestedAt?: string | null;
  eligible: boolean;
  onRegistered: (draft: ReservationDraft | HahitantsoaEventDraft) => void;
};

export default function ProformaRequestButton({ domain, draftId, requestedAt, eligible, onRegistered }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (requestedAt) return <p className="text-sm text-slate-600">Demande de proforma enregistrée le {new Date(requestedAt).toLocaleString("fr-FR", { timeZone: "Indian/Antananarivo" })}.</p>;
  if (!eligible) return null;
  return <div>
    <button type="button" disabled={busy} className="rounded-lg border border-indigo-200 px-3 py-2 text-sm font-semibold text-indigo-700" onClick={async () => {
      setBusy(true);
      setError("");
      try {
        const updated = domain === "titan" ? await registerProformaRequest("titan", draftId) : await registerProformaRequest("hahitantsoa", draftId);
        onRegistered(updated);
      } catch {
        setError("Impossible d’enregistrer la demande. Actualisez le dossier et réessayez.");
      } finally {
        setBusy(false);
      }
    }}>{busy ? "Enregistrement…" : "Enregistrer la demande de proforma"}</button>
    {error && <p role="alert" className="text-sm text-rose-700">{error}</p>}
    <p className="text-xs text-slate-500">À utiliser uniquement lorsqu’un client demande effectivement un proforma. Cette action ne confirme pas la réservation.</p>
  </div>;
}
