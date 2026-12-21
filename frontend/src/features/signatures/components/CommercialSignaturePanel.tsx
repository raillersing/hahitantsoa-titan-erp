import { useCallback, useEffect, useId, useRef, useState } from 'react';
import {
  TitanSignApiError,
  type CaptureChallenge,
  type ClientSignerCapacity,
  type DossierEvidenceEntry,
  type DossierSignatureCustomer,
  type DossierSignatureParticipant,
  type IssuedSignatureRequest,
  type TitanSignActivity,
  type TitanSignApiClient,
  type TitanSignRuntimeFlags,
  type UploadedPaperScan,
  type VerificationReport,
  type VerifiedPdfMetadata,
} from '../api/titanSignApi';
import { VerificationReportPanel } from './VerificationReportPanel';
import { encodeNativeVisualSubmission } from '../capture/nativeVisualSubmission';
import { bindVisualCapture } from '../capture/pointerCapture';
import type { CaptureSnapshot } from '../capture/visualCapture';
import { paintVisualInk } from '../capture/visualInk';
import { RemoteInvitationPanel } from './RemoteInvitationPanel';

export interface CommercialSignaturePanelProps {
  api: TitanSignApiClient;
  activity: TitanSignActivity;
  dossierId: string;
  documentId: string;
  revisionId?: string | null;
  participantId?: string;
  participants?: DossierSignatureParticipant[];
  customer?: DossierSignatureCustomer | null;
  workflowStage?: string;
  eventId?: string | null;
  initialActiveRequest?: IssuedSignatureRequest | null;
  initialUploadedScan?: UploadedPaperScan | null;
  onRequestIssued?: (issued: IssuedSignatureRequest) => void | Promise<void>;
  onStateMutated?: () => void | Promise<void>;
  onAuthorizedPdfReady?: (kind: 'original' | 'signed', blob: Blob, sha256: string) => void;
}

const WORKFLOW_STAGE_LABELS: Record<string, string> = {
  no_request: 'Aucune demande créée',
  request_created: 'Demande créée',
  awaiting_operator: 'Opérateur en attente',
  awaiting_client: 'Client en attente',
  ready_to_finalize: 'Preuves enregistrées — prêt à finaliser',
  finalizing: 'Finalisation en cours',
  finalized_unprojected: 'Signature finalisée — reprise de projection ERP nécessaire',
  projected: 'Signature finalisée — projection ERP réussie',
  rejected_scan: 'Rejet — nouvelle preuve nécessaire',
  expired_or_cancelled: 'Demande expirée ou annulée',
};

const CANVAS_WIDTH = 900;
const CANVAS_HEIGHT = 300;
const MAX_PDF_BYTES = 10 * 1024 * 1024;

function generateIdempotencyUuidV4(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** Plug-and-play commercial signature panel (fail-closed when backend flag is OFF). */
export function CommercialSignaturePanel({
  api,
  activity,
  dossierId,
  documentId,
  revisionId,
  participantId,
  participants = [],
  customer = null,
  workflowStage,
  eventId = null,
  initialActiveRequest = null,
  initialUploadedScan = null,
  onRequestIssued,
  onStateMutated,
  onAuthorizedPdfReady,
}: CommercialSignaturePanelProps) {
  const headingId = useId();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const captureRef = useRef<ReturnType<typeof bindVisualCapture> | null>(null);
  const latestSnapshotRef = useRef<CaptureSnapshot | null>(null);

  const [loading, setLoading] = useState(true);
  const [flags, setFlags] = useState<TitanSignRuntimeFlags | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [history, setHistory] = useState<DossierEvidenceEntry[]>([]);
  const [activeRequest, setActiveRequest] = useState<IssuedSignatureRequest | null>(
    initialActiveRequest,
  );
  const [captureChallenge, setCaptureChallenge] = useState<CaptureChallenge | null>(null);
  const [captureRole, setCaptureRole] = useState<'operator' | 'client' | null>(null);
  const [captureConsent, setCaptureConsent] = useState(false);
  const [hasVisualStroke, setHasVisualStroke] = useState(false);
  const [clientSignerName, setClientSignerName] = useState(customer?.display_name ?? '');
  const [clientSignerCapacity, setClientSignerCapacity] =
    useState<ClientSignerCapacity>('client_signatory');
  const [selectedPdfFile, setSelectedPdfFile] = useState<File | null>(null);
  const [uploadedScan, setUploadedScan] = useState<UploadedPaperScan | null>(initialUploadedScan);
  const [reviewNote, setReviewNote] = useState('');
  const [verifiedPdf, setVerifiedPdf] = useState<VerifiedPdfMetadata | null>(null);
  const [verificationReport, setVerificationReport] = useState<VerificationReport | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [finalizing, setFinalizing] = useState(false);

  useEffect(() => {
    setActiveRequest(initialActiveRequest);
  }, [initialActiveRequest]);

  useEffect(() => {
    setUploadedScan(initialUploadedScan);
  }, [initialUploadedScan]);

  const lastCustomerIdRef = useRef<string | null>(customer?.id ?? null);
  useEffect(() => {
    const nextId = customer?.id ?? null;
    if (nextId !== lastCustomerIdRef.current) {
      lastCustomerIdRef.current = nextId;
      setClientSignerName(customer?.display_name ?? '');
    }
  }, [customer?.id, customer?.display_name]);

  const operatorParticipant =
    participants.find(p => p.role === 'operator') ??
    (participantId
      ? { participant_id: participantId, role: 'operator', signer_ref: '', position: 0 }
      : undefined);
  const clientParticipant = participants.find(p => p.role === 'client');
  const effectiveStage = finalizing
    ? 'finalizing'
    : workflowStage ??
      (activeRequest
        ? activeRequest.state === 'completed'
          ? history.some(
              e => e.request_id === activeRequest.request_id && e.projection_status === 'projected',
            )
            ? 'projected'
            : 'finalized_unprojected'
          : 'request_created'
        : 'no_request');

  const loadState = useCallback(async () => {
    setLoading(true);
    setErrorMessage(null);
    try {
      const nextFlags = await api.getStatus();
      if (!nextFlags.titansign_enabled) {
        setFlags(nextFlags);
        setUnavailable(true);
        setHistory([]);
        return;
      }
      setFlags(nextFlags);
      setUnavailable(false);
      const entries = await api.getDossierHistory(activity, dossierId);
      setHistory(entries);
    } catch (err) {
      if (err instanceof TitanSignApiError && err.status === 503) {
        setUnavailable(true);
        setFlags(null);
        setHistory([]);
      } else {
        setErrorMessage('Impossible de charger le statut TitanSign. Réessayez.');
      }
    } finally {
      setLoading(false);
    }
  }, [api, activity, dossierId]);

  useEffect(() => {
    void loadState();
  }, [loadState]);

  useEffect(() => {
    if (!captureChallenge) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    let ctx: CanvasRenderingContext2D | null = null;
    try {
      ctx = canvas.getContext('2d');
    } catch {
      ctx = null;
    }
    if (!ctx) return;
    const context = ctx;
    let active = true;
    const bound = bindVisualCapture(canvas, snapshot => {
      if (!active) return;
      latestSnapshotRef.current = snapshot;
      paintVisualInk(context, snapshot.drawing, CANVAS_WIDTH, CANVAS_HEIGHT);
      setHasVisualStroke(snapshot.hasVisual);
    });
    captureRef.current = bound;
    bound.setConsent(captureConsent);
    return () => {
      active = false;
      captureRef.current = null;
      latestSnapshotRef.current = null;
      bound.dispose();
      paintVisualInk(context, [], CANVAS_WIDTH, CANVAS_HEIGHT);
    };
  }, [captureChallenge, captureConsent]);

  const mapError = (err: unknown): string => {
    if (err instanceof TitanSignApiError) {
      if (err.code === 'signature_revision_obsolete') {
        return 'La révision de ce document est obsolète. Rechargez la version courante avant toute signature.';
      }
      if (err.code === 'signature_invalid_pdf') {
        return 'Le fichier transmis n’est pas un PDF valide vérifié par le serveur.';
      }
      if (err.status === 413) {
        return 'Le PDF dépasse la taille maximale autorisée (10 Mo).';
      }
      if (err.status === 403 || err.code === 'signature_access_denied') {
        return 'Action refusée par le serveur : habilitation distincte requise (auto-revue interdite).';
      }
      if (err.status === 503) {
        return 'Le module TitanSign est désactivé sur ce serveur.';
      }
      return `Opération refusée (${err.code}).`;
    }
    return 'Erreur réseau ou serveur inattendue.';
  };

  const handleIssue = async () => {
    setBusy(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const issued = await api.issueRequest({
        activity,
        dossier_id: dossierId,
        document_id: documentId,
        revision_id: revisionId ?? null,
        event_id: eventId,
      });
      setActiveRequest(issued);
      setCaptureChallenge(null);
      setUploadedScan(null);
      setStatusMessage(`Demande ${issued.request_id} créée sur la révision courante.`);
      await onRequestIssued?.(issued);
    } catch (err) {
      if (err instanceof TitanSignApiError && err.code === 'signature_revision_obsolete') {
        setActiveRequest(null);
      }
      setErrorMessage(mapError(err));
    } finally {
      setBusy(false);
    }
  };

  const handleStartVisualCapture = async (targetRole: 'operator' | 'client' = 'operator') => {
    const targetParticipant = targetRole === 'client' ? clientParticipant : operatorParticipant;
    if (!activeRequest || !targetParticipant) return;
    if (targetRole === 'client') {
      if (!customer?.id) {
        setErrorMessage('Référence client ERP introuvable pour ce dossier.');
        return;
      }
      if (clientSignerName.trim().length < 2) {
        setErrorMessage('Saisissez le nom complet du signataire client avant d’ouvrir sa session.');
        return;
      }
    }
    setBusy(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const challenge =
        targetRole === 'client' && customer
          ? await api.issueCaptureChallenge(
              activeRequest.request_id,
              targetParticipant.participant_id,
              activeRequest.document_sha256,
              {
                customer_id: customer.id,
                signer_name: clientSignerName.trim(),
                signer_capacity: clientSignerCapacity,
              },
            )
          : await api.issueCaptureChallenge(
              activeRequest.request_id,
              targetParticipant.participant_id,
              activeRequest.document_sha256,
            );
      if (
        !challenge.consent_text ||
        !challenge.consent_version ||
        !/^[a-f0-9]{64}$/.test(challenge.consent_sha256)
      ) {
        setErrorMessage('Le texte de consentement de cette session est indisponible.');
        return;
      }
      setCaptureRole(targetRole);
      setCaptureChallenge(challenge);
      setCaptureConsent(false);
      setHasVisualStroke(false);
      setStatusMessage(
        targetRole === 'client'
          ? 'Mode client borné ouvert. Le client doit lire le consentement et signer lui-même.'
          : 'Session de capture interne opérateur initialisée. Autorisez le tracé pour signer.',
      );
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
      setBusy(false);
    }
  };

  const handleSubmitVisualCapture = async () => {
    if (!captureChallenge || !captureConsent || !latestSnapshotRef.current) return;
    setBusy(true);
    setFinalizing(captureRole === 'client');
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const encoded = encodeNativeVisualSubmission(latestSnapshotRef.current, {
        sessionId: captureChallenge.session_id,
        documentSha256: captureChallenge.document_sha256,
      });
      const idempotencyKey = generateIdempotencyUuidV4();
      const submitted = await api.submitVisualCapture(
        captureChallenge.session_id,
        encoded,
        captureChallenge.challenge,
        idempotencyKey,
        captureChallenge.consent_sha256,
      );
      setCaptureChallenge(null);
      setCaptureRole(null);
      setCaptureConsent(false);
      setHasVisualStroke(false);
      if (submitted.state === 'completed' && submitted.finalization) {
        if (submitted.finalization.projection_status === 'projected') {
          setStatusMessage(
            `Signature visuelle interne finalisée et projetée dans l’ERP (PDF signé : ${submitted.finalization.signed_pdf_sha256.slice(0, 12)}…).`,
          );
        } else {
          setStatusMessage(
            `Signature finalisée (${submitted.finalization.signed_pdf_sha256.slice(0, 12)}…), mais projection ERP en attente (reprise nécessaire).`,
          );
        }
      } else {
        setStatusMessage(
          `Preuve visuelle interne enregistrée (${submitted.evidence_id}) — en attente du participant suivant.`,
        );
      }
      const refreshed = await api.getDossierHistory(activity, dossierId);
      setHistory(refreshed);
      await onStateMutated?.();
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
      setFinalizing(false);
      setBusy(false);
    }
  };

  const handleManualFinalize = async () => {
    if (!activeRequest || typeof api.finalizeRequest !== 'function') return;
    setBusy(true);
    setFinalizing(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const res = await api.finalizeRequest(activeRequest.request_id);
      setStatusMessage(
        res.projection_status === 'projected'
          ? `Signature finalisée et projetée dans l’ERP (${res.signed_pdf_sha256.slice(0, 12)}…).`
          : `Signature finalisée (${res.signed_pdf_sha256.slice(0, 12)}…), projection ERP en attente (reprise nécessaire).`,
      );
      const refreshed = await api.getDossierHistory(activity, dossierId);
      setHistory(refreshed);
      await onStateMutated?.();
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
      setFinalizing(false);
      setBusy(false);
    }
  };

  const handlePaperScanUpload = async () => {
    if (!activeRequest) return;
    if (!selectedPdfFile) {
      setErrorMessage('Sélectionnez un fichier PDF signé sur papier avant l’envoi.');
      return;
    }
    if (selectedPdfFile.size === 0 || selectedPdfFile.size > MAX_PDF_BYTES) {
      setErrorMessage('Le fichier PDF doit faire entre 1 octet et 10 Mo.');
      return;
    }
    setBusy(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const res = await api.uploadPaperScan(activeRequest.request_id, selectedPdfFile);
      setUploadedScan(res);
      setStatusMessage(
        `Scan PDF vérifié et stocké côté serveur (SHA-256 : ${res.scan_sha256.slice(0, 12)}…) — en attente de revue indépendante.`,
      );
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
      setBusy(false);
    }
  };

  const handlePaperScanReview = async (decision: 'approved' | 'rejected') => {
    if (!activeRequest || !uploadedScan) return;
    setBusy(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const res = await api.reviewPaperScan(activeRequest.request_id, {
        scan_id: uploadedScan.scan_id,
        decision,
        note: reviewNote.trim(),
      });
      setStatusMessage(
        decision === 'approved'
          ? `Revue indépendante approuvée (projection métier : ${res.projection_status}).`
          : 'Scan papier rejeté ; une nouvelle preuve reste nécessaire.',
      );
      const refreshed = await api.getDossierHistory(activity, dossierId);
      setHistory(refreshed);
      await onStateMutated?.();
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
      setBusy(false);
    }
  };

  const handleInspectVerifiedPdf = async (requestId: string) => {
    setBusy(true);
    setErrorMessage(null);
    try {
      const meta = await api.getVerifiedPdfMetadata(requestId);
      setVerifiedPdf(meta);
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
      setBusy(false);
    }
  };

  const handleLoadVerificationReport = async (requestId: string) => {
    if (typeof api.getVerificationReport !== 'function') return;
    setBusy(true);
    setErrorMessage(null);
    try {
      const report = await api.getVerificationReport(requestId);
      setVerificationReport(report);
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
      setBusy(false);
    }
  };

  const handleDownloadAuthorizedPdf = async (requestId: string, kind: 'original' | 'signed') => {
    setBusy(true);
    setErrorMessage(null);
    try {
      const res = await api.downloadAuthorizedPdf(requestId, kind);
      onAuthorizedPdfReady?.(kind, res.blob, res.sha256);
      setStatusMessage(
        kind === 'original'
          ? `PDF original vérifié récupéré (${res.sha256.slice(0, 12)}…).`
          : `PDF signé vérifié récupéré (${res.sha256.slice(0, 12)}…).`,
      );
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
      setBusy(false);
    }
  };

  if (loading) {
    return (
      <section aria-labelledby={headingId}>
        <h2 id={headingId}>Signature documentaire TitanSign</h2>
        <p role="status">Chargement de l’état TitanSign…</p>
      </section>
    );
  }

  if (unavailable || !flags?.titansign_enabled) {
    return (
      <section aria-labelledby={headingId}>
        <h2 id={headingId}>Signature documentaire TitanSign</h2>
        <p role="status">
          TitanSign est actuellement désactivé par configuration serveur. Aucun parcours commercial
          n’est altéré.
        </p>
      </section>
    );
  }

  return (
    <section aria-labelledby={headingId}>
      <h2 id={headingId}>Signature documentaire TitanSign</h2>
      <p>
        Révision active : <code>{activeRequest?.revision_id ?? revisionId ?? 'en attente de gel'}</code>{' '}
        — Étape :{' '}
        <strong data-testid="titansign-workflow-stage">
          {WORKFLOW_STAGE_LABELS[effectiveStage] ?? effectiveStage}
        </strong>
      </p>

      {errorMessage ? (
        <div role="alert" aria-live="assertive">
          {errorMessage}
        </div>
      ) : null}
      {statusMessage ? (
        <div role="status" aria-live="polite">
          {statusMessage}
        </div>
      ) : null}

      <div>
        <button type="button" disabled={busy} onClick={() => void handleIssue()}>
          Générer une demande de signature
        </button>
      </div>

      {activeRequest ? (
        <div>
          <h3>Demande active</h3>
          <p>
            Identifiant : <code>{activeRequest.request_id}</code> — État :{' '}
            <strong>{activeRequest.state}</strong>{' '}
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleDownloadAuthorizedPdf(activeRequest.request_id, 'original')}
            >
              Consulter le document exact avant signature
            </button>
          </p>

          {participants.length > 0 ? (
            <ul aria-label="Participants requis">
              {participants.map(p => (
                <li key={p.participant_id}>
                  <strong>{p.role === 'operator' ? 'Opérateur Ergon' : 'Client'}</strong> (
                  <code>{p.signer_ref}</code>) —{' '}
                  {p.signed
                    ? 'Preuve enregistrée'
                    : p.is_next_turn
                      ? 'En attente de signature'
                      : 'En attente du participant précédent'}
                </li>
              ))}
            </ul>
          ) : null}

          {flags.remote_signing_enabled === true && clientParticipant ? (
            <RemoteInvitationPanel
              key={activeRequest.request_id}
              api={api}
              requestId={activeRequest.request_id}
              customerName={customer?.display_name ?? ''}
              canIssue={Boolean(customer?.id && operatorParticipant?.signed && !clientParticipant.signed &&
                ['ready', 'in_progress', 'partially_signed'].includes(activeRequest.state) && !busy && !captureChallenge)}
              onChanged={onStateMutated}
            />
          ) : null}

          {flags.employee_capture_enabled && operatorParticipant ? (
            <fieldset>
              <legend>Capture visuelle interne (opérateur et client)</legend>
              {!captureChallenge ? (
                <div>
                  {!operatorParticipant.signed && activeRequest.state !== 'completed' ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleStartVisualCapture('operator')}
                    >
                      Démarrer la capture visuelle interne
                    </button>
                  ) : null}

                  {clientParticipant &&
                  operatorParticipant.signed &&
                  !clientParticipant.signed &&
                  activeRequest.state !== 'completed' ? (
                    <div data-testid="titansign-client-counter-setup">
                      <p>
                        <strong>Passage au signataire client (poste Ergon) :</strong> l’opérateur
                        accompagne la procédure sans signer à la place du client.
                      </p>
                      <label>
                        Nom du signataire client
                        <input
                          type="text"
                          value={clientSignerName}
                          onChange={e => setClientSignerName(e.currentTarget.value)}
                        />
                      </label>
                      <label>
                        Qualité du signataire
                        <select
                          value={clientSignerCapacity}
                          onChange={e =>
                            setClientSignerCapacity(e.currentTarget.value as ClientSignerCapacity)
                          }
                        >
                          <option value="client_signatory">Signataire client</option>
                          <option value="authorized_representative">Représentant autorisé</option>
                          <option value="legal_representative">Représentant légal</option>
                        </select>
                      </label>
                      <button
                        type="button"
                        disabled={busy || !customer?.id || clientSignerName.trim().length < 2}
                        onClick={() => void handleStartVisualCapture('client')}
                      >
                        Ouvrir la signature client au poste
                      </button>
                    </div>
                  ) : null}

                  {effectiveStage === 'ready_to_finalize' &&
                  typeof api.finalizeRequest === 'function' ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleManualFinalize()}
                    >
                      Finaliser la signature interne
                    </button>
                  ) : null}
                </div>
              ) : (
                <div
                  role={captureRole === 'client' ? 'dialog' : undefined}
                  aria-modal={captureRole === 'client' ? 'true' : undefined}
                  aria-label={
                    captureRole === 'client'
                      ? 'Signature visuelle client — mode borné'
                      : 'Capture visuelle opérateur'
                  }
                  data-testid={
                    captureRole === 'client'
                      ? 'titansign-client-bounded-dialog'
                      : 'titansign-operator-capture-box'
                  }
                >
                  <p>
                    Rôle signataire :{' '}
                    <strong>
                      {captureRole === 'client'
                        ? `Client (${clientSignerName.trim() || captureChallenge.signer_ref || ''})`
                        : 'Opérateur Ergon'}
                    </strong>{' '}
                    —{' '}
                    {captureConsent
                      ? hasVisualStroke
                        ? 'Consentement accepté · Capture effectuée'
                        : 'Consentement accepté'
                      : 'Consentement requis'}
                  </p>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void handleDownloadAuthorizedPdf(activeRequest.request_id, 'original')
                    }
                  >
                    Afficher le document exact
                  </button>
                  <label>
                    <input
                      type="checkbox"
                      checked={captureConsent}
                      onChange={e => setCaptureConsent(e.currentTarget.checked)}
                    />
                    {captureChallenge.consent_text} (version {captureChallenge.consent_version})
                  </label>
                  <canvas
                    ref={canvasRef}
                    width={CANVAS_WIDTH}
                    height={CANVAS_HEIGHT}
                    aria-label={
                      captureRole === 'client'
                        ? 'Zone de signature client interne'
                        : 'Zone de signature interne'
                    }
                  />
                  <div>
                    <button
                      type="button"
                      disabled={busy || !captureConsent || !hasVisualStroke}
                      onClick={() => void handleSubmitVisualCapture()}
                    >
                      {captureRole === 'client'
                        ? 'Valider la signature client et finaliser'
                        : 'Soumettre la capture interne'}
                    </button>{' '}
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        setCaptureChallenge(null);
                        setCaptureRole(null);
                        setCaptureConsent(false);
                        setHasVisualStroke(false);
                      }}
                    >
                      Annuler la session
                    </button>
                  </div>
                </div>
              )}
            </fieldset>
          ) : null}

          {flags.paper_scan_enabled ? (
            <fieldset>
              <legend>Alternative scan papier et revue indépendante</legend>
              <label>
                Fichier PDF signé sur papier
                <input
                  type="file"
                  accept="application/pdf,.pdf"
                  onChange={e => setSelectedPdfFile(e.currentTarget.files?.[0] ?? null)}
                />
              </label>
              <button type="button" disabled={busy} onClick={() => void handlePaperScanUpload()}>
                Importer le PDF signé (vérification serveur)
              </button>

              {uploadedScan ? (
                <div>
                  <p>
                    Empreinte vérifiée par le serveur :{' '}
                    <code>{uploadedScan.scan_sha256}</code> ({uploadedScan.scan_size_bytes} octets)
                  </p>
                  <label>
                    Note de revue indépendante
                    <input
                      type="text"
                      value={reviewNote}
                      onChange={e => setReviewNote(e.target.value)}
                    />
                  </label>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handlePaperScanReview('approved')}
                  >
                    Approuver le scan (revue indépendante)
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handlePaperScanReview('rejected')}
                  >
                    Rejeter le scan
                  </button>
                </div>
              ) : null}
            </fieldset>
          ) : null}
        </div>
      ) : null}

      <div>
        <h3>Historique des preuves du dossier</h3>
        {history.length === 0 ? (
          <p>Aucune preuve de signature enregistrée pour ce dossier.</p>
        ) : (
          <ul>
            {history.map(entry => (
              <li key={entry.outbox_event_id}>
                <span>
                  {entry.template_key} —{' '}
                  <strong>
                    {entry.projection_status === 'projected'
                      ? 'Projeté dans l’ERP'
                      : 'En attente de projection'}
                  </strong>{' '}
                  — PDF signé <code>{entry.signed_pdf_sha256.slice(0, 12)}</code>
                </span>{' '}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleInspectVerifiedPdf(entry.request_id)}
                >
                  Vérifier le PDF signé
                </button>{' '}
                {typeof api.getVerificationReport === 'function' ? (
                  <>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleLoadVerificationReport(entry.request_id)}
                    >
                      Rapport de vérification indépendant
                    </button>{' '}
                  </>
                ) : null}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleDownloadAuthorizedPdf(entry.request_id, 'original')}
                >
                  Consulter l’original
                </button>{' '}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleDownloadAuthorizedPdf(entry.request_id, 'signed')}
                >
                  Consulter le PDF signé
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {verifiedPdf ? (
        <div role="region" aria-label="Métadonnées du PDF vérifié">
          <p>
            Vérification PAdES :{' '}
            <strong>{verifiedPdf.pades_verified ? 'Vérifié' : 'Non vérifié'}</strong> (
            {verifiedPdf.pades_reason})
          </p>
          <p>
            SHA-256 original : <code>{verifiedPdf.original_pdf_sha256}</code>
          </p>
          <p>
            SHA-256 signé : <code>{verifiedPdf.signed_pdf_sha256}</code>
          </p>
        </div>
      ) : null}

      {verificationReport ? (
        <VerificationReportPanel
          report={verificationReport}
          onClose={() => setVerificationReport(null)}
        />
      ) : null}
    </section>
  );
}
