import { useCallback, useEffect, useId, useState } from 'react';
import {
  TitanSignApiError,
  type DossierEvidenceEntry,
  type IssuedSignatureRequest,
  type TitanSignActivity,
  type TitanSignApiClient,
  type TitanSignRuntimeFlags,
  type VerifiedPdfMetadata,
} from '../api/titanSignApi';

export interface CommercialSignaturePanelProps {
  api: TitanSignApiClient;
  activity: TitanSignActivity;
  dossierId: string;
  documentId: string;
  revisionId: string;
  eventId?: string | null;
}

const SHA256_RE = /^[0-9a-f]{64}$/;

/** Plug-and-play commercial signature panel (fail-closed when backend flag is OFF). */
export function CommercialSignaturePanel({
  api,
  activity,
  dossierId,
  documentId,
  revisionId,
  eventId = null,
}: CommercialSignaturePanelProps) {
  const headingId = useId();
  const [loading, setLoading] = useState(true);
  const [flags, setFlags] = useState<TitanSignRuntimeFlags | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [history, setHistory] = useState<DossierEvidenceEntry[]>([]);
  const [activeRequest, setActiveRequest] = useState<IssuedSignatureRequest | null>(null);
  const [scanId, setScanId] = useState<string | null>(null);
  const [scanSha256, setScanSha256] = useState('');
  const [scanSizeBytes, setScanSizeBytes] = useState('1024');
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

  const mapError = (err: unknown): string => {
    if (err instanceof TitanSignApiError) {
      if (err.code === 'signature_revision_obsolete') {
        return 'La révision de ce document est obsolète. Rechargez la version courante avant toute signature.';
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
        revision_id: revisionId,
        event_id: eventId,
      });
      setActiveRequest(issued);
      setStatusMessage(`Demande ${issued.request_id} créée sur la révision courante.`);
    } catch (err) {
      if (err instanceof TitanSignApiError && err.code === 'signature_revision_obsolete') {
        setActiveRequest(null);
      }
      setErrorMessage(mapError(err));
    } finally {
      setBusy(false);
    }
  };

  const handlePaperScanUpload = async () => {
    if (!activeRequest) return;
    const normalizedSha = scanSha256.trim().toLowerCase();
    const parsedSize = Number.parseInt(scanSizeBytes, 10);
    if (!SHA256_RE.test(normalizedSha) || !Number.isFinite(parsedSize) || parsedSize <= 0) {
      setErrorMessage('Empreinte SHA-256 (64 caractères hex) et taille valide requises.');
      return;
    }
    setBusy(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const res = await api.uploadPaperScan(activeRequest.request_id, {
        scan_sha256: normalizedSha,
        scan_size_bytes: parsedSize,
      });
      setScanId(res.scan_id);
      setStatusMessage(
        'Scan papier enregistré en attente de revue indépendante par un autre collaborateur habilité.',
      );
    } catch (err) {
      setErrorMessage(mapError(err));
    } finally {
      setBusy(false);
    }
  };

  const handlePaperScanReview = async (decision: 'approved' | 'rejected') => {
    if (!activeRequest || !scanId) return;
    setBusy(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const res = await api.reviewPaperScan(activeRequest.request_id, {
        scan_id: scanId,
        decision,
        note: reviewNote.trim(),
      });
      setStatusMessage(
        decision === 'approved'
          ? `Revue indépendante approuvée (projection : ${res.projection_status}).`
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
        Révision active : <code>{revisionId}</code>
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

          {flags.paper_scan_enabled ? (
            <fieldset>
              <legend>Alternative scan papier et revue indépendante</legend>
              <label>
                Empreinte SHA-256 du scan
                <input
                  type="text"
                  value={scanSha256}
                  onChange={e => setScanSha256(e.target.value)}
                  placeholder="64 caractères hexadécimaux"
                />
              </label>
              <label>
                Taille (octets)
                <input
                  type="number"
                  min={1}
                  value={scanSizeBytes}
                  onChange={e => setScanSizeBytes(e.target.value)}
                />
              </label>
              <button type="button" disabled={busy} onClick={() => void handlePaperScanUpload()}>
                Enregistrer le scan papier
              </button>

              {scanId ? (
                <div>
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
                  {entry.template_key} — <strong>{entry.projection_status}</strong> — PDF signé{' '}
                  <code>{entry.signed_pdf_sha256.slice(0, 12)}</code>
                </span>{' '}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleInspectVerifiedPdf(entry.request_id)}
                >
                  Vérifier le PDF signé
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
            SHA-256 signé : <code>{verifiedPdf.signed_pdf_sha256}</code>
          </p>
        </div>
      ) : null}
    </section>
  );
}
