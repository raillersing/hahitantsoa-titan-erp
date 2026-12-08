import { useEffect, useRef, useState } from "react";
import {
  applyInitialPaperContract,
  applyPaperAmendment,
  downloadAttachment,
  getContractScanComparison,
  getDocumentInstancePdfBlob,
  submitContractScanReview,
  type ContractScanComparison,
  type ContractScanTarget,
} from "../api";

type Props = {
  domain: "titan" | "hahitantsoa";
  dossierId: string;
  attachmentId: string;
  targets: ContractScanTarget[];
  onClose: () => void;
  onApplied?: () => void | Promise<void>;
};

async function verifyAndDownload(blob: Blob, digest: string, filename: string, signal: AbortSignal) {
  if (!globalThis.crypto?.subtle) throw new Error("Le contrôle d'intégrité nécessite une connexion sécurisée.");
  const bytes = await blob.arrayBuffer();
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  const actual = Array.from(new Uint8Array(hash), (value) => value.toString(16).padStart(2, "0")).join("");
  if (signal.aborted) return;
  if (actual !== digest) throw new Error("Le fichier téléchargé ne correspond pas à la version examinée.");
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function ContractScanReviewPanel(props: Props) {
  return <ReviewContent key={`${props.domain}:${props.dossierId}:${props.attachmentId}`} {...props} />;
}

function ReviewContent({ domain, dossierId, attachmentId, targets, onClose, onApplied }: Props) {
  const [proposalId, setProposalId] = useState("");
  const [comparison, setComparison] = useState<ContractScanComparison | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [originalChecked, setOriginalChecked] = useState(false);
  const [scanChecked, setScanChecked] = useState(false);
  const [pages, setPages] = useState(false);
  const [identity, setIdentity] = useState(false);
  const [note, setNote] = useState("");
  const operation = useRef<AbortController | null>(null);
  const inFlight = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    operation.current = controller;
    inFlight.current = false;
    setComparison(null);
    setOriginalChecked(false);
    setScanChecked(false);
    setPages(false);
    setIdentity(false);
    setNote("");
    setError("");
    setBusy(Boolean(proposalId));
    if (proposalId) {
      void getContractScanComparison(domain, dossierId, proposalId, attachmentId, controller.signal)
        .then((result) => {
          if (!controller.signal.aborted) {
            if (result.proposal_id !== proposalId || result.attachment_id !== attachmentId) {
              setError("Le résultat ne correspond pas à la sélection.");
              return;
            }
            setComparison(result);
          }
        })
        .catch(() => {
          if (!controller.signal.aborted) setError("La version ou le scan ne peut pas être vérifié.");
        })
        .finally(() => {
          if (!controller.signal.aborted) setBusy(false);
        });
    }
    return () => { controller.abort(); operation.current = null; };
  }, [domain, dossierId, proposalId, attachmentId]);

  async function download(original: boolean) {
    const current = comparison;
    const signal = operation.current?.signal;
    if (!current || current.proposal_id !== proposalId || !signal || signal.aborted || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    setPages(false);
    if (original) setOriginalChecked(false);
    else setScanChecked(false);
    try {
      const blob = original
        ? await getDocumentInstancePdfBlob(current.unsigned_document_id, signal)
        : await downloadAttachment(current.attachment_id, signal);
      await verifyAndDownload(
        blob,
        original ? current.unsigned_pdf_sha256 : current.scan_sha256,
        original ? `contrat-v${current.revision}.pdf` : `scan-v${current.revision}.pdf`,
        signal,
      );
      if (!signal.aborted) {
        if (original) setOriginalChecked(true);
        else setScanChecked(true);
      }
    } catch (cause) {
      if (!signal.aborted) setError(cause instanceof Error ? cause.message : "Téléchargement impossible.");
    } finally {
      if (!signal.aborted) { inFlight.current = false; setBusy(false); }
    }
  }

  async function decide(approved: boolean) {
    const current = comparison;
    const signal = operation.current?.signal;
    if (!current?.can_review || current.proposal_id !== proposalId || current.review_status !== "pending" || !signal || signal.aborted || inFlight.current || !note.trim()) return;
    if (approved && !(originalChecked && scanChecked && pages && identity)) return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await submitContractScanReview(domain, dossierId, current, {
        approved, compared_all_pages: pages, signer_identity_checked: identity, review_note: note.trim(),
      }, signal);
      if (!signal.aborted) setComparison(result);
    } catch {
      if (!signal.aborted) setError("Décision non enregistrée. Vérifiez la version ou rechargez la revue.");
    } finally {
      if (!signal.aborted) { inFlight.current = false; setBusy(false); }
    }
  }

  async function applyContract() {
    const current = comparison;
    const signal = operation.current?.signal;
    if (!current || !(current.can_apply_initial || current.can_apply_amendment) || !current.review_id || current.proposal_id !== proposalId || !signal || signal.aborted || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    try {
      const apply = current.revision === 1 ? applyInitialPaperContract : applyPaperAmendment;
      const result = await apply(domain, dossierId, current.proposal_id, current.review_id, signal);
      if (!signal.aborted) {
        if (result.proposal_id !== current.proposal_id || result.revision !== current.revision || result.status !== "contract_applied") {
          setError("Le résultat ne correspond pas au contrat sélectionné.");
          return;
        }
        setComparison({ ...current, can_apply_initial: false, can_apply_amendment: false, application_receipt_id: result.receipt_id });
        void Promise.resolve().then(() => onApplied?.()).catch(() => {
          if (!signal.aborted) setError("Contrat appliqué. Rechargez le dossier pour actualiser les données.");
        });
      }
    } catch {
      if (!signal.aborted) setError("Contrat non appliqué. Vérifiez les conditions ou rechargez la revue avant de réessayer.");
    } finally {
      if (!signal.aborted) { inFlight.current = false; setBusy(false); }
    }
  }

  return (
    <section aria-label="Revue de signature manuscrite" className="space-y-3 rounded-xl border border-slate-200 bg-slate-50 p-4">
      <div className="flex justify-between gap-2">
        <h3 className="text-sm font-bold">Revue du contrat signé sur papier</h3>
        <button type="button" onClick={onClose} className="text-xs underline">Fermer la revue</button>
      </div>
      <p className="text-xs text-slate-600">Comparez le contrat original et le scan complet. Cette décision humaine ne constitue pas une signature électronique certifiée et ne confirme pas la réservation.</p>
      <label className="block text-sm">
        Version contractuelle
        <select value={proposalId} disabled={busy} onChange={(event) => setProposalId(event.target.value)} className="mt-1 block w-full rounded border p-2">
          <option value="">Sélectionner une version</option>
          {targets.map((target) => <option value={target.proposal_id} key={target.proposal_id}>V{target.revision} — {target.document_reference}</option>)}
        </select>
      </label>
      {busy && <p role="status" className="text-xs">Vérification en cours…</p>}
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      {comparison && <>
        <p className="text-sm">État : {comparison.review_status === "approved" ? "Approuvé" : comparison.review_status === "rejected" ? "Rejeté" : "En attente de revue"}</p>
        <div className="flex flex-wrap gap-2 text-sm">
          <button type="button" disabled={busy} onClick={() => void download(true)} className="underline text-indigo-700">Télécharger le contrat original {originalChecked ? "✓" : ""}</button>
          <button type="button" disabled={busy} onClick={() => void download(false)} className="underline text-indigo-700">Télécharger le scan signé {scanChecked ? "✓" : ""}</button>
        </div>
        {comparison.can_review && comparison.review_status === "pending" ? <>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={pages} disabled={busy || !originalChecked || !scanChecked} onChange={(event) => setPages(event.target.checked)} />J'ai comparé toutes les pages.</label>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={identity} disabled={busy} onChange={(event) => setIdentity(event.target.checked)} />J'ai vérifié l'identité du signataire.</label>
          <label className="block text-sm">Motif de la décision<textarea value={note} maxLength={2000} disabled={busy} onChange={(event) => setNote(event.target.value)} className="mt-1 block w-full rounded border p-2" /></label>
          <div className="flex gap-2">
            <button type="button" disabled={busy || !note.trim() || !pages || !identity || !originalChecked || !scanChecked} onClick={() => void decide(true)} className="rounded border px-3 py-2 text-sm disabled:opacity-50">Approuver le scan</button>
            <button type="button" disabled={busy || !note.trim()} onClick={() => void decide(false)} className="rounded border px-3 py-2 text-sm disabled:opacity-50">Rejeter le scan</button>
          </div>
        </> : comparison.review_status === "pending" ? <p className="text-xs">Une autre personne autorisée doit examiner ce scan.</p> : <p className="text-xs">Décision enregistrée. Aucun changement automatique de réservation ou de paiement.</p>}
        {comparison.application_receipt_id && <p role="status" className="text-sm font-medium text-green-800">{comparison.revision === 1 ? "Contrat appliqué. L'acompte et la réservation du stock restent distincts." : "Avenant appliqué. Les données commerciales ont été actualisées."}</p>}
        {(comparison.can_apply_initial || comparison.can_apply_amendment) && comparison.review_status === "approved" && !comparison.application_receipt_id && <div className="rounded border border-slate-300 p-3">
          <p className="text-xs">{comparison.revision === 1 ? "Cette action enregistre la signature du contrat initial après contrôle du dossier. Elle ne crée ni paiement ni réservation de stock." : "Cette action applique les modifications signées après un nouveau contrôle de disponibilité et des paiements. Elle ne crée aucun paiement."}</p>
          <button type="button" disabled={busy} onClick={() => void applyContract()} className="mt-2 rounded border px-3 py-2 text-sm">{comparison.revision === 1 ? "Appliquer le contrat initial" : "Appliquer l'avenant signé"}</button>
        </div>}
      </>}
    </section>
  );
}
