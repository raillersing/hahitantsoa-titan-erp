import { useEffect, useRef, useState } from "react";
import type { AppliedRevisionExpectation } from "../syncAppliedRevision";
import { downloadAttachment, getContractScanTargets, getDossierAttachments, prepareInitialContractProposal, uploadAttachment, type ContractScanTarget } from "../api";
import { ContractScanReviewPanel } from "./ContractScanReviewPanel";
import type { UploadedAttachment } from "../types";

const categories = ["CIN", "Passeport", "Justificatif domicile", "NIF", "STAT", "RCS", "Logo", "Pièce jointe email", "Justificatif paiement", "Reçu", "Capture Mobile Money", "Copie chèque", "Bordereau virement", "Preuve carte bancaire", "Autre"];

type Props = { domain: "titan" | "hahitantsoa"; dossierId: string; customerId?: string; canWrite: boolean; canReplaceInitial?: boolean; onReplaced?: (signal: AbortSignal) => Promise<void>; onApplied?: (signal: AbortSignal, expected: AppliedRevisionExpectation) => void | Promise<void> };

export function DossierAttachmentsPanel(props: Props) {
  return <DossierAttachmentsContent key={`${props.domain}:${props.dossierId}:${props.customerId ?? ""}`} {...props} />;
}

function DossierAttachmentsContent({ domain, dossierId, customerId, canWrite, canReplaceInitial, onReplaced, onApplied }: Props) {
  const [open, setOpen] = useState(false);
  const [scanTargets, setScanTargets] = useState<ContractScanTarget[]>([]);
  const [replacementReason, setReplacementReason] = useState("");
  const [replacementStatus, setReplacementStatus] = useState("");
  const [reviewAttachmentId, setReviewAttachmentId] = useState<string | null>(null);
  const [files, setFiles] = useState<UploadedAttachment[]>([]);
  const [category, setCategory] = useState("Autre");
  const [filter, setFilter] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [preview, setPreview] = useState<{ url: string; file: UploadedAttachment } | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const operations = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    operations.current = controller;
    setSaving(false);
    return () => { controller.abort(); operations.current = null; };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setLoading(true);
    setFiles([]);
    setError("");
    void (async () => {
      try {
        const results = await getDossierAttachments(domain, dossierId, controller.signal);
        if (!controller.signal.aborted) setFiles(results);
      } catch {
        if (!controller.signal.aborted) setError("Impossible de charger les pièces jointes.");
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    })();
    return () => controller.abort();
  }, [open, domain, dossierId, retry]);

  useEffect(() => {
    setScanTargets([]);
    setReviewAttachmentId(null);
    if (!open || !canWrite) return;
    const controller = new AbortController();
    void getContractScanTargets(domain, dossierId, controller.signal)
      .then((targets) => { if (!controller.signal.aborted) setScanTargets(targets); })
      .catch(() => { /* Gated qualification endpoint is absent in normal deployments. */ });
    return () => controller.abort();
  }, [open, canWrite, domain, dossierId]);

  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview.url); }, [preview]);

  async function add(file: File) {
    const signal = operations.current?.signal;
    if (!signal || signal.aborted) return;
    setSaving(true);
    setError("");
    try {
      const scope = domain === "titan" ? { reservationDraftId: dossierId } : { hahitantsoaEventDraftId: dossierId };
      const saved = await uploadAttachment(file, category, { ...scope, customerId }, signal);
      if (signal.aborted) return;
      setFiles((current) => [saved, ...current.filter((item) => item.id !== saved.id)]);
    } catch (e) {
      if (!signal.aborted) setError(e instanceof Error ? e.message : "Enregistrement impossible.");
    } finally {
      if (!signal.aborted) {
        setSaving(false);
        if (input.current) input.current.value = "";
      }
    }
  }

  async function replaceInitial(proposal: ContractScanTarget) {
    const signal = operations.current?.signal;
    if (!signal || signal.aborted || saving || !replacementReason.trim()) return;
    setSaving(true);
    setError("");
    setReplacementStatus("");
    try {
      await prepareInitialContractProposal(domain, dossierId, {
        replace_proposal_id: proposal.proposal_id,
        replacement_reason: replacementReason.trim(),
      }, signal);
      if (signal.aborted) return;
      setReplacementReason("");
      setScanTargets([]);
      setReviewAttachmentId(null);
      setReplacementStatus("Contrat remplacé. Le document antérieur reste dans l’historique.");
      try {
        const targets = await getContractScanTargets(domain, dossierId, signal);
        if (!signal.aborted) setScanTargets(targets);
        await onReplaced?.(signal);
      } catch {
        if (!signal.aborted) setError("Contrat remplacé. Rechargez le dossier pour actualiser l’affichage.");
      }
    } catch (e) {
      if (!signal.aborted) setError(e instanceof Error ? e.message : "Remplacement du contrat impossible.");
    } finally {
      if (!signal.aborted) setSaving(false);
    }
  }

  const initialTarget = canWrite && canReplaceInitial && scanTargets.length === 1
    && scanTargets[0].can_request_initial_replacement === true ? scanTargets[0] : null;

  async function access(file: UploadedAttachment, view: boolean) {
    const signal = operations.current?.signal;
    if (!signal || signal.aborted) return;
    setError("");
    try {
      const blob = await downloadAttachment(file.id, signal);
      if (signal.aborted) return;
      const url = URL.createObjectURL(blob);
      if (view) {
        setPreview({ url, file });
      } else {
        const link = document.createElement("a");
        link.href = url;
        link.download = file.original_name;
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch {
      if (!signal.aborted) setError("Impossible de récupérer la pièce jointe.");
    }
  }

  return (
    <section className="mb-4 rounded-xl border border-slate-200 bg-white p-4">
      <button type="button" aria-expanded={open} onClick={() => { setPreview(null); setOpen(!open); }} className="w-full text-left font-bold text-sm text-slate-800">
        Pièces jointes du dossier {open ? "−" : "+"}
      </button>
      {open && <div className="mt-3 space-y-3">
        <p className="text-xs text-slate-500">Documents privés liés à ce dossier. PDF, JPG, PNG, WEBP (10 Mo maximum).</p>
        {canWrite && <div className="flex flex-wrap items-center gap-2">
          <select aria-label="Catégorie de pièce jointe" value={category} disabled={saving} onChange={(event) => setCategory(event.target.value)} className="rounded border p-2 text-sm">
            {categories.map((item) => <option key={item}>{item}</option>)}
          </select>
          <input ref={input} aria-label="Fichier du dossier" type="file" accept=".pdf,.jpg,.jpeg,.png,.webp" disabled={saving || loading} onChange={(event) => { const file = event.target.files?.[0]; if (file) void add(file); }} className="text-xs" />
        </div>}
        {initialTarget && <div className="space-y-2 rounded border p-3">
          <label className="block text-sm">
            Motif de remplacement du contrat {initialTarget.document_reference}
            <input className="block w-full rounded border p-2" value={replacementReason}
              maxLength={2000} disabled={saving} onChange={(event) => setReplacementReason(event.target.value)} />
          </label>
          <button type="button" className="underline text-sm" disabled={saving || !replacementReason.trim()}
            onClick={() => void replaceInitial(initialTarget)}>Remplacer le contrat non signé</button>
        </div>}
        {replacementStatus && <p role="status" className="text-sm">{replacementStatus}</p>}
        {saving && <p role="status" className="text-xs">Enregistrement en cours…</p>}
        {error && <p role="alert" className="text-sm text-red-700">{error} <button type="button" onClick={() => setRetry((n) => n + 1)} className="underline">Réessayer</button></p>}
        {loading ? <p role="status" className="text-xs">Chargement…</p> : !files.length ? <p className="text-xs text-slate-500">Aucune pièce jointe enregistrée pour ce dossier.</p> : <>
          <input aria-label="Rechercher une pièce jointe" placeholder="Nom ou catégorie…" value={filter} onChange={(event) => setFilter(event.target.value)} className="w-full rounded border p-2 text-sm" />
          <ul className="divide-y">
            {files.filter((file) => [file.original_name, file.category, file.label].join(" ").toLowerCase().includes(filter.toLowerCase())).map((file) => <li key={file.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <div className="min-w-0"><p className="break-all text-sm font-medium">{file.label || file.original_name}</p><p className="text-xs text-slate-500">{file.category} · {Math.ceil(file.size_bytes / 1024)} Ko · {new Date(file.created_at).toLocaleDateString("fr-FR")}</p></div>
              <div className="flex gap-2 text-xs">
                {(file.content_type === "application/pdf" || ["image/jpeg", "image/png", "image/webp"].includes(file.content_type)) && <button type="button" className="text-indigo-700 underline" onClick={() => void access(file, true)}>Aperçu</button>}
                <button type="button" className="text-indigo-700 underline" onClick={() => void access(file, false)}>Télécharger</button>
                {canWrite && scanTargets.length > 0 && file.content_type === "application/pdf" && <button type="button" className="text-indigo-700 underline" onClick={() => { setPreview(null); setReviewAttachmentId(file.id); }}>Examiner comme contrat signé</button>}
              </div>
            </li>)}
          </ul>
        </>}
        {reviewAttachmentId && canWrite && <ContractScanReviewPanel domain={domain} dossierId={dossierId} attachmentId={reviewAttachmentId} targets={scanTargets} onApplied={onApplied} onClose={() => setReviewAttachmentId(null)} />}
        {preview && <div role="dialog" aria-label="Aperçu de la pièce jointe" className="rounded-xl border p-3">
          <div className="flex justify-between gap-2"><span className="text-sm font-bold">{preview.file.original_name}</span><button type="button" onClick={() => setPreview(null)} className="underline text-sm">Fermer</button></div>
          {preview.file.content_type === "application/pdf" ? <iframe title={preview.file.original_name} src={preview.url} sandbox="" className="mt-2 h-96 w-full" /> : <img src={preview.url} alt={preview.file.original_name} className="mt-2 max-h-96 object-contain" />}
        </div>}
      </div>}
    </section>
  );
}
