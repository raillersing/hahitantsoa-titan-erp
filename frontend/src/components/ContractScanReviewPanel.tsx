import { useEffect, useRef, useState } from "react";
import type { AppliedRevisionExpectation } from "../syncAppliedRevision";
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
  onApplied?: (signal: AbortSignal, expected: AppliedRevisionExpectation) => void | Promise<void>;
};

type FinanceDisplay =
  | { state: "unavailable" | "review" }
  | { state: "ready"; values: Record<string, string> };

export function projectFinancialDisplay(input: unknown): FinanceDisplay {
  if (input == null) return { state: "unavailable" };
  if (typeof input !== "object") return { state: "review" };
  const projection = input as Record<string, unknown>;
  if (projection.requires_review !== false) return { state: "review" };
  const fields = ["effective_contract_total", "live_dossier_total", "proposed_total",
    "commercial_received", "executed_commercial_refunds", "commercial_net",
    "pending_billing_refunds", "projected_remaining_due", "projected_overpayment",
    "caution_received", "night_security_received"];
  const values: Record<string, bigint> = {};
  const display: Record<string, string> = {};
  for (const field of fields) {
    const value = projection[field];
    if (typeof value !== "string" || !/^\d{1,14}(?:\.\d{1,2})?$/.test(value)) return { state: "review" };
    const [whole, fraction = ""] = value.split(".");
    values[field] = BigInt(whole) * BigInt(100) + BigInt(fraction.padEnd(2, "0"));
    display[field] = value;
  }
  const zero = BigInt(0);
  const delta = values.proposed_total - values.commercial_net;
  if (values.effective_contract_total !== values.live_dossier_total ||
      values.commercial_received - values.executed_commercial_refunds !== values.commercial_net ||
      values.projected_remaining_due !== (delta > zero ? delta : zero) ||
      values.projected_overpayment !== (delta < zero ? -delta : zero)) return { state: "review" };
  return { state: "ready", values: display };
}

function AmendmentFinancePreview({ projection }: { projection: unknown }) {
  const display = projectFinancialDisplay(projection);
  if (display.state === "unavailable") return <p className="text-xs text-slate-600">Projection financière non disponible pour cette revue.</p>;
  if (display.state !== "ready") return <p role="status" className="text-xs text-amber-800">Projection financière à vérifier. Aucun solde ni trop-perçu fiable ne peut être affiché.</p>;
  const rows = [
    ["Contrat en vigueur", "effective_contract_total"],
    ["Montant proposé", "proposed_total"],
    ["Encaissements commerciaux bruts", "commercial_received"],
    ["Remboursements commerciaux exécutés", "executed_commercial_refunds"],
    ["Encaissements commerciaux nets", "commercial_net"],
    ["Remboursements en attente (non déduits)", "pending_billing_refunds"],
    ["Solde projeté après avenant", "projected_remaining_due"],
    ["Trop-perçu projeté", "projected_overpayment"],
    ["Caution séparée", "caution_received"],
    ["Sécurité de nuit séparée", "night_security_received"],
  ];
  return <section aria-label="Projection financière de l'avenant" className="rounded border p-3 text-xs">
    <h4 className="font-semibold">Projection financière avant application</h4>
    <dl className="mt-2 space-y-1">
      {rows.map(([label, key]) => <div key={key} className="flex justify-between gap-2"><dt>{label}</dt><dd>{display.values[key]} Ar</dd></div>)}
    </dl>
    <p className="mt-2 text-slate-600">Estimation du backend au moment de la lecture, non un paiement ni une facture. Les contrôles sont renouvelés à l'application.</p>
  </section>;
}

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
  const [outcomeUnknown, setOutcomeUnknown] = useState(false);
  const [retry, setRetry] = useState(0);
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
    setOutcomeUnknown(false);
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
  }, [domain, dossierId, proposalId, attachmentId, retry]);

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
    if (!current || outcomeUnknown || !(current.can_apply_initial || current.can_apply_amendment) || !current.review_id || current.proposal_id !== proposalId || !signal || signal.aborted || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    try {
      const apply = current.revision === 1 ? applyInitialPaperContract : applyPaperAmendment;
      const result = await apply(domain, dossierId, current.proposal_id, current.review_id, signal);
      if (!signal.aborted) {
        if (result.proposal_id !== current.proposal_id || result.revision !== current.revision || result.status !== "contract_applied" || !result.receipt_id) {
          setOutcomeUnknown(true);
          setError("Résultat d'application non vérifiable. Rechargez la revue avant de réessayer.");
          return;
        }
        setComparison({ ...current, financial_projection: null, can_apply_initial: false, can_apply_amendment: false, application_receipt_id: result.receipt_id });
        try {
          await onApplied?.(signal, { proposal_id: result.proposal_id, revision: result.revision });
        } catch {
          if (!signal.aborted) setError("Contrat appliqué. Actualisation du dossier incomplète : rechargez la page avant toute nouvelle opération.");
        }
      }
    } catch {
      if (!signal.aborted) {
        setOutcomeUnknown(true);
        setError("Résultat d'application inconnu. Le serveur a pu enregistrer l'opération. Rechargez la revue avant de réessayer.");
      }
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
      {outcomeUnknown && <button type="button" disabled={busy} onClick={() => setRetry((value) => value + 1)} className="underline text-sm">Recharger la revue</button>}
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
        {comparison.application_receipt_id && <p role="status" className="text-sm font-medium text-green-800">{comparison.revision === 1 ? "Contrat appliqué. L'acompte et la réservation du stock restent distincts." : "Avenant appliqué."}</p>}
        {comparison.revision > 1 && !comparison.application_receipt_id && !outcomeUnknown && <AmendmentFinancePreview projection={comparison.financial_projection} />}
        {!outcomeUnknown && (comparison.can_apply_initial || comparison.can_apply_amendment) && comparison.review_status === "approved" && !comparison.application_receipt_id && <div className="rounded border border-slate-300 p-3">
          <p className="text-xs">{comparison.revision === 1 ? "Cette action enregistre la signature du contrat initial après contrôle du dossier. Elle ne crée ni paiement ni réservation de stock." : "Cette action applique les modifications signées après un nouveau contrôle de disponibilité et des paiements. Elle ne crée aucun paiement."}</p>
          <button type="button" disabled={busy} onClick={() => void applyContract()} className="mt-2 rounded border px-3 py-2 text-sm">{comparison.revision === 1 ? "Appliquer le contrat initial" : "Appliquer l'avenant signé"}</button>
        </div>}
      </>}
    </section>
  );
}
