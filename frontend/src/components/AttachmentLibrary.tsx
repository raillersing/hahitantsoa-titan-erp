import { useEffect, useState } from "react";
import { downloadAttachment, getAttachmentLibrary } from "../api";
import type { LibraryAttachment } from "../api";

type Props = { onNavigate: (scope: string, param?: string) => void };

export default function AttachmentLibrary({ onNavigate }: Props) {
  const [open, setOpen] = useState(false);
  const [scope, setScope] = useState("all");
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("");
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState<{ count: number; results: LibraryAttachment[] } | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [preview, setPreview] = useState<{ file: LibraryAttachment; url: string } | null>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setResult(null);
    setError("");
    const timer = window.setTimeout(() => {
      void getAttachmentLibrary({ scope, search, category, offset }, controller.signal)
        .then((data) => { if (!controller.signal.aborted) setResult(data); })
        .catch(() => { if (!controller.signal.aborted) setError("Bibliothèque indisponible ou accès non autorisé."); });
    }, 200);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [open, scope, search, category, offset, retry]);

  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview.url); }, [preview]);

  async function access(file: LibraryAttachment, show: boolean) {
    setBusy(file.id);
    setError("");
    try {
      const blob = await downloadAttachment(file.id);
      const url = URL.createObjectURL(blob);
      if (show) setPreview({ file, url });
      else {
        const link = document.createElement("a");
        link.href = url;
        link.download = file.original_name;
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch {
      setError("Impossible de récupérer cette pièce jointe.");
    } finally {
      setBusy(null);
    }
  }

  return <section className="rounded-2xl border border-slate-200 bg-white p-4">
    <button type="button" aria-expanded={open} onClick={() => { setOpen(!open); setPreview(null); }} className="w-full text-left font-bold text-slate-800">
      Bibliothèque des pièces jointes {open ? "−" : "+"}
    </button>
    {open && <div className="mt-4 space-y-3">
      <p className="text-xs text-slate-500">Pièces privées des clients et dossiers. Accès soumis aux autorisations sensibles.</p>
      <div className="flex flex-wrap gap-2">
        <input aria-label="Rechercher dans les pièces jointes" placeholder="Client, dossier, fichier…" value={search} onChange={(e) => { setSearch(e.target.value); setOffset(0); }} className="rounded border p-2 text-sm" />
        <select aria-label="Origine de la pièce jointe" value={scope} onChange={(e) => { setScope(e.target.value); setOffset(0); }} className="rounded border p-2 text-sm">
          <option value="all">Toutes les origines</option><option value="titan">Titan</option><option value="hahitantsoa">Hahitantsoa</option><option value="customer">Fiche client uniquement</option>
        </select>
        <input aria-label="Catégorie exacte" placeholder="Catégorie exacte (ex. CIN)" value={category} onChange={(e) => { setCategory(e.target.value); setOffset(0); }} className="rounded border p-2 text-sm" />
      </div>
      {error && <p role="alert" className="text-sm text-rose-700">{error} <button type="button" onClick={() => setRetry((n) => n + 1)} className="underline">Réessayer</button></p>}
      {!result && !error && <p role="status" className="text-sm">Chargement des pièces jointes…</p>}
      {result && <>
        <p className="text-xs text-slate-500">{result.count} pièce(s) jointe(s)</p>
        <ul className="divide-y">
          {result.results.map((file) => <li key={file.id} className="flex flex-wrap items-center justify-between gap-2 py-3">
            <div className="min-w-0">
              <p className="break-all text-sm font-semibold">{file.label || file.original_name}</p>
              <p className="text-xs text-slate-500">{file.category} · {file.customer_name || "Client non renseigné"} · {file.dossier_reference || "Fiche client"} · {Math.ceil(file.size_bytes / 1024)} Ko</p>
              <p className="text-xs text-slate-500">{new Date(file.created_at).toLocaleDateString("fr-FR")}</p>
            </div>
            <div className="flex flex-wrap gap-3 text-xs">
              {(file.reservation_draft_id || file.hahitantsoa_event_draft_id) && <button type="button" onClick={() => onNavigate("reservation-detail", file.reservation_draft_id ? `titan:${file.reservation_draft_id}` : `hahitantsoa:${file.hahitantsoa_event_draft_id}`)} className="text-indigo-700 underline">Voir le dossier</button>}
              {["application/pdf", "image/jpeg", "image/png", "image/webp"].includes(file.content_type) && <button type="button" disabled={busy !== null} onClick={() => void access(file, true)} className="text-indigo-700 underline">Aperçu</button>}
              <button type="button" disabled={busy !== null} onClick={() => void access(file, false)} className="text-indigo-700 underline">Télécharger</button>
            </div>
          </li>)}
        </ul>
        {!result.results.length && <p className="text-sm text-slate-500">Aucune pièce jointe correspondante.</p>}
        <div className="flex items-center gap-4 text-sm">
          <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 25))} className="underline disabled:opacity-40">Précédent</button>
          <span>Page {Math.floor(offset / 25) + 1}</span>
          <button type="button" disabled={offset + 25 >= result.count} onClick={() => setOffset(offset + 25)} className="underline disabled:opacity-40">Suivant</button>
        </div>
      </>}
      {preview && <div role="dialog" aria-label="Aperçu pièce jointe bibliothèque" className="rounded-xl border p-3">
        <div className="flex justify-between gap-2"><strong className="text-sm">{preview.file.original_name}</strong><button type="button" onClick={() => setPreview(null)} className="text-sm underline">Fermer</button></div>
        {preview.file.content_type === "application/pdf" ? <iframe title={preview.file.original_name} src={preview.url} sandbox="" className="mt-2 h-96 w-full" /> : <img src={preview.url} alt={preview.file.original_name} className="mt-2 max-h-96 object-contain" />}
      </div>}
    </div>}
  </section>;
}
