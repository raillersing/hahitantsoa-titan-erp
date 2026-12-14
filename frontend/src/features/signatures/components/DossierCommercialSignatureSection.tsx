import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  createTitanSignApiClient,
  type DossierSignatureContext,
  type TitanSignActivity,
  type TitanSignApiClient,
} from '../api/titanSignApi';
import { CommercialSignaturePanel } from './CommercialSignaturePanel';

export interface DossierCommercialSignatureSectionProps {
  activity: TitanSignActivity;
  dossierId: string;
  api?: TitanSignApiClient;
}

/**
 * Self-contained additive wrapper mounting `CommercialSignaturePanel` into Titan
 * and Hahitantsoa dossier screens.
 *
 * Fail-closed & zero-regression guarantee:
 * - When `TITANSIGN_ENABLED` is `false` (HTTP 503 or flag false), or unavailable,
 *   renders `null` so the validated commercial interface stays 100% unchanged.
 * - When enabled, resolves authoritative `document_id`, `revision_id`, `event_id`,
 *   active request, participants, and pending scan exclusively from the backend.
 */
export function DossierCommercialSignatureSection({
  activity,
  dossierId,
  api,
}: DossierCommercialSignatureSectionProps) {
  const client = useMemo(() => api ?? createTitanSignApiClient(), [api]);
  const [enabled, setEnabled] = useState(false);
  const [context, setContext] = useState<DossierSignatureContext | null>(null);
  const [contextError, setContextError] = useState<string | null>(null);

  const loadContext = useCallback(async () => {
    try {
      const flags = await client.getStatus();
      if (!flags.titansign_enabled) {
        setEnabled(false);
        setContext(null);
        return;
      }
      setEnabled(true);
      if (typeof client.getDossierContext === 'function') {
        const ctx = await client.getDossierContext(activity, dossierId);
        setContext(ctx);
        setContextError(null);
      }
    } catch {
      // Fail-closed: 503 / disabled / unauthenticated keeps historical UI intact.
      setEnabled(false);
      setContext(null);
    }
  }, [client, activity, dossierId]);

  useEffect(() => {
    if (!dossierId) return;
    void loadContext();
  }, [dossierId, loadContext]);

  const handleAuthorizedPdfReady = useCallback(
    (kind: 'original' | 'signed', blob: Blob, _sha256: string) => {
      if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return;
      const objectUrl = URL.createObjectURL(blob);
      try {
        const link = document.createElement('a');
        link.href = objectUrl;
        link.download = `titansign-${activity}-${kind}.pdf`;
        link.rel = 'noopener noreferrer';
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
      } finally {
        URL.revokeObjectURL(objectUrl);
      }
    },
    [activity],
  );

  if (!enabled) {
    return null;
  }

  if (contextError) {
    return (
      <div className="mt-6 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
        {contextError}
      </div>
    );
  }

  if (!context || !context.document_id || !context.revision_id) {
    return (
      <section
        className="mt-6 rounded-xl border border-slate-200 bg-slate-50/70 p-4 text-xs text-slate-600"
        data-testid="titansign-dossier-awaiting-document"
      >
        <p className="font-semibold text-slate-800">
          Signature électronique &amp; preuve TitanSign activée
        </p>
        <p className="mt-1">
          Générez d&apos;abord le contrat ou document officiel PDF pour initier la demande de
          signature sur ce dossier.
        </p>
      </section>
    );
  }

  const operatorParticipant = context.participants.find(p => p.role === 'operator');
  const initialScan = context.latest_paper_scan
    ? {
        scan_id: context.latest_paper_scan.scan_id,
        scan_sha256: context.latest_paper_scan.scan_sha256,
        scan_size_bytes: context.latest_paper_scan.scan_size_bytes,
        status: context.latest_paper_scan.status,
      }
    : null;

  return (
    <div className="mt-6" data-testid="titansign-dossier-section">
      <CommercialSignaturePanel
        api={client}
        activity={activity}
        dossierId={dossierId}
        documentId={context.document_id}
        revisionId={context.revision_id}
        participantId={operatorParticipant?.participant_id}
        eventId={context.event_id}
        initialActiveRequest={context.active_request}
        initialUploadedScan={initialScan}
        onAuthorizedPdfReady={handleAuthorizedPdfReady}
      />
    </div>
  );
}
