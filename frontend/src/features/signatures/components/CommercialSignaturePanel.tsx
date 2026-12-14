import { useCallback, useEffect, useId, useRef, useState } from 'react';
import {
  TitanSignApiError,
  type CaptureChallenge,
  type DossierEvidenceEntry,
  type IssuedSignatureRequest,
  type TitanSignActivity,
  type TitanSignApiClient,
  type TitanSignRuntimeFlags,
  type UploadedPaperScan,
  type VerifiedPdfMetadata,
} from '../api/titanSignApi';
import { encodeNativeVisualSubmission } from '../capture/nativeVisualSubmission';
import { bindVisualCapture } from '../capture/pointerCapture';
import type { CaptureSnapshot } from '../capture/visualCapture';
import { paintVisualInk } from '../capture/visualInk';

export interface CommercialSignaturePanelProps {
  api: TitanSignApiClient;
  activity: TitanSignActivity;
  dossierId: string;
  documentId: string;
  revisionId?: string | null;
  participantId?: string;
  eventId?: string | null;
  initialActiveRequest?: IssuedSignatureRequest | null;
  initialUploadedScan?: UploadedPaperScan | null;
  onRequestIssued?: (issued: IssuedSignatureRequest) => void | Promise<void>;
  onAuthorizedPdfReady?: (kind: 'original' | 'signed', blob: Blob, sha256: string) => void;
}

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
  eventId = null,
  initialActiveRequest = null,
  initialUploadedScan = null,
  onRequestIssued,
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
  const [captureConsent, setCaptureConsent] = useState(false);
  const [hasVisualStroke, setHasVisualStroke] = useState(false);
  const [selectedPdfFile, setSelectedPdfFile] = useState<File | null>(null);
  const [uploadedScan, setUploadedScan] = useState<UploadedPaperScan | null>(initialUploadedScan);
  const [reviewNote, setReviewNote] = useState('');
  const [verifiedPdf, setVerifiedPdf] = useState<VerifiedPdfMetadata | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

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

  const handleStartVisualCapture = async () => {
    if (!activeRequest || !participantId) return;
    setBusy(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const challenge = await api.issueCaptureChallenge(
        activeRequest.request_id,
        participantId,
        activeRequest.document_sha256,
      );
      if (!challenge.consent_text || !challenge.consent_version || !/^[a-f0-9]{64}$/.test(challenge.consent_sha256)) {
        setErrorMessage('Le texte de consentement de cette session est indisponible.');
        return;
      }
      setCaptureChallenge(challenge);
      setCaptureConsent(false);
      setHasVisualStroke(false);
      setStatusMessage('Session de capture interne initialisée. Autorisez le tracé pour signer.');
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
      setBusy(false);
    }
  };

  const handleSubmitVisualCapture = async () => {
    if (!captureChallenge || !captureConsent || !latestSnapshotRef.current) return;
    setBusy(true);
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
      setStatusMessage(`Preuve visuelle interne enregistrée (${submitted.evidence_id}).`);
      const refreshed = await api.getDossierHistory(activity, dossierId);
      setHistory(refreshed);
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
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
        Révision active : <code>{activeRequest?.revision_id ?? revisionId ?? 'en attente de gel'}</code>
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
            <strong>{activeRequest.state}</strong>
          </p>

          {flags.employee_capture_enabled && participantId ? (
            <fieldset>
              <legend>Capture visuelle interne</legend>
              {!captureChallenge ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleStartVisualCapture()}
                >
                  Démarrer la capture visuelle interne
                </button>
              ) : (
                <div>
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
                    aria-label="Zone de signature interne"
                  />
                  <button
                    type="button"
                    disabled={busy || !captureConsent || !hasVisualStroke}
                    onClick={() => void handleSubmitVisualCapture()}
                  >
                    Soumettre la capture interne
                  </button>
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
    </section>
  );
}
