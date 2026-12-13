import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  TitanSignApiError,
  type DossierEvidenceEntry,
  type TitanSignApiClient,
  type TitanSignRuntimeFlags,
} from '../api/titanSignApi';
import { CommercialSignaturePanel } from './CommercialSignaturePanel';

const ENABLED_FLAGS: TitanSignRuntimeFlags = {
  titansign_enabled: true,
  employee_capture_enabled: true,
  paper_scan_enabled: true,
  physical_wacom_enabled: false,
  external_provider_enabled: false,
  experimental_biometrics_enabled: false,
  saas_enabled: false,
};

const SAMPLE_ENTRY: DossierEvidenceEntry = {
  outbox_event_id: '11111111-1111-4111-8111-111111111111',
  activity: 'titan',
  dossier_id: '22222222-2222-4222-8222-222222222222',
  document_id: '33333333-3333-4333-8333-333333333333',
  revision_id: '44444444-4444-4444-8444-444444444444',
  event_id: null,
  template_key: 'titan.invoice.v1',
  request_id: '55555555-5555-4555-8555-555555555555',
  original_pdf_sha256: 'a'.repeat(64),
  signed_pdf_sha256: 'b'.repeat(64),
  projection_status: 'projected',
};

function makeApi(overrides: Partial<TitanSignApiClient> = {}): TitanSignApiClient {
  return {
    getStatus: vi.fn().mockResolvedValue(ENABLED_FLAGS),
    issueRequest: vi.fn().mockResolvedValue({
      request_id: '55555555-5555-4555-8555-555555555555',
      revision_id: '44444444-4444-4444-8444-444444444444',
      document_sha256: 'a'.repeat(64),
      policy_sha256: 'c'.repeat(64),
      state: 'ready',
      expires_at: '2026-12-31T23:59:59+00:00',
    }),
    uploadPaperScan: vi.fn().mockResolvedValue({
      scan_id: '66666666-6666-4666-8666-666666666666',
      status: 'pending_review',
    }),
    reviewPaperScan: vi.fn().mockResolvedValue({
      request_id: '55555555-5555-4555-8555-555555555555',
      review_id: '77777777-7777-4777-8777-777777777777',
      decision: 'approved',
      projection_status: 'projected',
    }),
    getDossierHistory: vi.fn().mockResolvedValue([]),
    getVerifiedPdfMetadata: vi.fn().mockResolvedValue({
      request_id: '55555555-5555-4555-8555-555555555555',
      revision_id: '44444444-4444-4444-8444-444444444444',
      original_pdf_sha256: 'a'.repeat(64),
      signed_pdf_sha256: 'b'.repeat(64),
      pades_verified: true,
      pades_reason: 'ok',
    }),
    ...overrides,
  };
}

afterEach(cleanup);

describe('CommercialSignaturePanel', () => {
  it('stays fail-closed without write controls when server returns 503', async () => {
    const api = makeApi({
      getStatus: vi.fn().mockRejectedValue(new TitanSignApiError(503, 'signature_unavailable')),
    });
    render(
      <CommercialSignaturePanel
        api={api}
        activity="titan"
        dossierId={SAMPLE_ENTRY.dossier_id}
        documentId={SAMPLE_ENTRY.document_id}
        revisionId={SAMPLE_ENTRY.revision_id}
      />,
    );

    expect(await screen.findByText(/actuellement désactivé/i)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /générer une demande/i })).toBeNull();
  });

  it('issues request, handles paper scan upload/review, and displays verified PDF history', async () => {
    const getDossierHistory = vi
      .fn()
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([SAMPLE_ENTRY]);
    const api = makeApi({ getDossierHistory });

    render(
      <CommercialSignaturePanel
        api={api}
        activity="titan"
        dossierId={SAMPLE_ENTRY.dossier_id}
        documentId={SAMPLE_ENTRY.document_id}
        revisionId={SAMPLE_ENTRY.revision_id}
      />,
    );

    const issueBtn = await screen.findByRole('button', { name: /générer une demande de signature/i });
    fireEvent.click(issueBtn);

    expect(await screen.findByText(/Demande 55555555/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText(/Empreinte SHA-256 du scan/i), {
      target: { value: 'd'.repeat(64) },
    });
    fireEvent.click(screen.getByRole('button', { name: /Enregistrer le scan papier/i }));
    expect(await screen.findByText(/en attente de revue indépendante/i)).toBeTruthy();

    fireEvent.change(screen.getByLabelText(/Note de revue indépendante/i), {
      target: { value: 'Original vérifié' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Approuver le scan/i }));
    expect(await screen.findByText(/Revue indépendante approuvée/i)).toBeTruthy();

    const verifyBtn = await screen.findByRole('button', { name: /Vérifier le PDF signé/i });
    fireEvent.click(verifyBtn);
    expect(await screen.findByText(/Vérifié/)).toBeTruthy();
  });

  it('surfaces obsolete revision (409) and self-review refusal (403) explicitly', async () => {
    const api = makeApi({
      issueRequest: vi
        .fn()
        .mockRejectedValueOnce(new TitanSignApiError(409, 'signature_revision_obsolete'))
        .mockResolvedValueOnce({
          request_id: '55555555-5555-4555-8555-555555555555',
          revision_id: SAMPLE_ENTRY.revision_id,
          document_sha256: 'a'.repeat(64),
          policy_sha256: 'c'.repeat(64),
          state: 'ready',
          expires_at: '2026-12-31T23:59:59+00:00',
        }),
      reviewPaperScan: vi
        .fn()
        .mockRejectedValue(new TitanSignApiError(403, 'signature_access_denied')),
    });

    render(
      <CommercialSignaturePanel
        api={api}
        activity="hahitantsoa"
        dossierId={SAMPLE_ENTRY.dossier_id}
        documentId={SAMPLE_ENTRY.document_id}
        revisionId={SAMPLE_ENTRY.revision_id}
      />,
    );

    const issueBtn = await screen.findByRole('button', { name: /générer une demande de signature/i });
    fireEvent.click(issueBtn);
    expect(await screen.findByRole('alert')).toHaveTextContent(/révision de ce document est obsolète/i);

    fireEvent.click(issueBtn);
    await waitFor(() => expect(screen.getByLabelText(/Empreinte SHA-256 du scan/i)).toBeTruthy());
    fireEvent.change(screen.getByLabelText(/Empreinte SHA-256 du scan/i), {
      target: { value: 'e'.repeat(64) },
    });
    fireEvent.click(screen.getByRole('button', { name: /Enregistrer le scan papier/i }));
    const approveBtn = await screen.findByRole('button', { name: /Approuver le scan/i });
    fireEvent.click(approveBtn);
    expect(await screen.findByRole('alert')).toHaveTextContent(/auto-revue interdite/i);
  });
});
