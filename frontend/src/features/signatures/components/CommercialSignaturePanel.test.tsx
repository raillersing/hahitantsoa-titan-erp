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
    issueCaptureChallenge: vi.fn().mockResolvedValue({
      session_id: '88888888-8888-4888-8888-888888888888',
      document_sha256: 'a'.repeat(64),
      challenge: 'f'.repeat(64),
      consent_text: 'Je confirme la capture et la conservation de ma preuve.',
      consent_version: 'v1',
      consent_sha256: 'a'.repeat(64),
    }),
    submitVisualCapture: vi.fn().mockResolvedValue({
      evidence_id: '99999999-9999-4999-8999-999999999999',
    }),
    uploadPaperScan: vi.fn().mockResolvedValue({
      scan_id: '66666666-6666-4666-8666-666666666666',
      scan_sha256: 'd'.repeat(64),
      scan_size_bytes: 34,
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
    downloadAuthorizedPdf: vi.fn().mockResolvedValue({
      blob: new Blob(['%PDF-1.7\nverified\n%%EOF\n'], { type: 'application/pdf' }),
      sha256: 'b'.repeat(64),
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

  it('uploads real PDF file for server verification, reviews independently, and fetches authorized PDFs', async () => {
    const getDossierHistory = vi
      .fn()
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([SAMPLE_ENTRY]);
    const onAuthorizedPdfReady = vi.fn();
    const api = makeApi({ getDossierHistory });

    render(
      <CommercialSignaturePanel
        api={api}
        activity="titan"
        dossierId={SAMPLE_ENTRY.dossier_id}
        documentId={SAMPLE_ENTRY.document_id}
        revisionId={SAMPLE_ENTRY.revision_id}
        participantId="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        onAuthorizedPdfReady={onAuthorizedPdfReady}
      />,
    );

    const issueBtn = await screen.findByRole('button', {
      name: /générer une demande de signature/i,
    });
    fireEvent.click(issueBtn);

    expect(await screen.findByText(/Demande 55555555/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /démarrer la capture visuelle interne/i }));
    const consent = await screen.findByRole<HTMLInputElement>('checkbox', {
      name: /je confirme la capture et la conservation de ma preuve.*version v1/i,
    });
    expect(consent.checked).toBe(false);
    expect(api.submitVisualCapture).not.toHaveBeenCalled();

    // Real PDF file upload (zero client-entered SHA-256)
    const pdfFile = new File(['%PDF-1.7\nreal-paper-scan\n%%EOF\n'], 'contrat-signe.pdf', {
      type: 'application/pdf',
    });
    fireEvent.change(screen.getByLabelText(/Fichier PDF signé sur papier/i), {
      target: { files: [pdfFile] },
    });
    fireEvent.click(screen.getByRole('button', { name: /Importer le PDF signé/i }));

    expect(await screen.findByText(/Empreinte vérifiée par le serveur/i)).toBeTruthy();
    expect(api.uploadPaperScan).toHaveBeenCalledWith(SAMPLE_ENTRY.request_id, pdfFile);

    fireEvent.change(screen.getByLabelText(/Note de revue indépendante/i), {
      target: { value: 'Original vérifié' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Approuver le scan/i }));
    expect(await screen.findByText(/Revue indépendante approuvée/i)).toBeTruthy();
    expect(await screen.findByText(/Projeté dans l’ERP/i)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /Vérifier le PDF signé/i }));
    expect(await screen.findByText(/Vérifié/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /Consulter l’original/i }));
    await waitFor(() =>
      expect(api.downloadAuthorizedPdf).toHaveBeenCalledWith(SAMPLE_ENTRY.request_id, 'original'),
    );
    fireEvent.click(screen.getByRole('button', { name: /Consulter le PDF signé/i }));
    await waitFor(() =>
      expect(api.downloadAuthorizedPdf).toHaveBeenCalledWith(SAMPLE_ENTRY.request_id, 'signed'),
    );
    expect(onAuthorizedPdfReady).toHaveBeenCalledTimes(2);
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

    const issueBtn = await screen.findByRole('button', {
      name: /générer une demande de signature/i,
    });
    fireEvent.click(issueBtn);
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /révision de ce document est obsolète/i,
    );

    fireEvent.click(issueBtn);
    await waitFor(() =>
      expect(screen.getByLabelText(/Fichier PDF signé sur papier/i)).toBeTruthy(),
    );
    const pdfFile = new File(['%PDF-1.7\nscan\n%%EOF\n'], 'scan.pdf', {
      type: 'application/pdf',
    });
    fireEvent.change(screen.getByLabelText(/Fichier PDF signé sur papier/i), {
      target: { files: [pdfFile] },
    });
    fireEvent.click(screen.getByRole('button', { name: /Importer le PDF signé/i }));
    const approveBtn = await screen.findByRole('button', { name: /Approuver le scan/i });
    fireEvent.click(approveBtn);
    expect(await screen.findByRole('alert')).toHaveTextContent(/auto-revue interdite/i);
  });

  it('supports bounded counter client signing mode with distinct client consent and autonomous finalization', async () => {
    const issueCaptureChallenge = vi.fn().mockResolvedValue({
      session_id: '88888888-8888-4888-8888-888888888881',
      document_sha256: 'a'.repeat(64),
      challenge: 'e'.repeat(64),
      consent_text: 'En qualité de signataire client sur le poste Ergon, j’accepte ce document.',
      consent_version: 'v1',
      consent_sha256: 'b'.repeat(64),
      participant_role: 'client',
      signer_ref: 'customer-11111111-1111-4111-8111-111111111119',
    });
    const api = makeApi({ issueCaptureChallenge });

    render(
      <CommercialSignaturePanel
        api={api}
        activity="titan"
        dossierId={SAMPLE_ENTRY.dossier_id}
        documentId={SAMPLE_ENTRY.document_id}
        revisionId={SAMPLE_ENTRY.revision_id}
        customer={{ id: '11111111-1111-4111-8111-111111111119', display_name: 'Client Ergon SA' }}
        workflowStage="awaiting_client"
        participants={[
          {
            participant_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
            role: 'operator',
            signer_ref: 'employee-1',
            position: 0,
            signed: true,
            is_next_turn: false,
          },
          {
            participant_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
            role: 'client',
            signer_ref: 'customer-11111111-1111-4111-8111-111111111119',
            position: 1,
            signed: false,
            is_next_turn: true,
          },
        ]}
        initialActiveRequest={{
          request_id: SAMPLE_ENTRY.request_id,
          revision_id: SAMPLE_ENTRY.revision_id,
          document_sha256: 'a'.repeat(64),
          policy_sha256: 'c'.repeat(64),
          state: 'partially_signed',
          expires_at: '2026-12-31T23:59:59+00:00',
        }}
      />,
    );

    expect(await screen.findByTestId('titansign-workflow-stage')).toHaveTextContent(
      /Client en attente/i,
    );

    // Preview exact original PDF before signing
    fireEvent.click(
      screen.getByRole('button', { name: /Consulter le document exact avant signature/i }),
    );
    await waitFor(() =>
      expect(api.downloadAuthorizedPdf).toHaveBeenCalledWith(SAMPLE_ENTRY.request_id, 'original'),
    );

    // Open bounded client dialog with server customer confirmation
    // Verify operator can clear default customer name to enter an authorized representative (P2 #4)
    const signerNameInput = screen.getByLabelText(/Nom du signataire client/i);
    fireEvent.change(signerNameInput, { target: { value: '' } });
    expect((signerNameInput as HTMLInputElement).value).toBe('');
    fireEvent.change(signerNameInput, { target: { value: 'Marie Mandataire' } });
    expect((signerNameInput as HTMLInputElement).value).toBe('Marie Mandataire');
    fireEvent.change(signerNameInput, { target: { value: 'Client Ergon SA' } });

    fireEvent.click(screen.getByRole('button', { name: /Ouvrir la signature client au poste/i }));
    await waitFor(() =>
      expect(issueCaptureChallenge).toHaveBeenCalledWith(
        SAMPLE_ENTRY.request_id,
        'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
        'a'.repeat(64),
        {
          customer_id: '11111111-1111-4111-8111-111111111119',
          signer_name: 'Client Ergon SA',
          signer_capacity: 'client_signatory',
        },
      ),
    );
    const dialog = await screen.findByTestId('titansign-client-bounded-dialog');
    expect(dialog.getAttribute('role')).toBe('dialog');
    const consent = await screen.findByRole<HTMLInputElement>('checkbox', {
      name: /signataire client sur le poste Ergon.*version v1/i,
    });
    expect(consent.checked).toBe(false);
    expect(
      screen.getByRole<HTMLButtonElement>('button', {
        name: /Valider la signature client et finaliser/i,
      }).disabled,
    ).toBe(true);
  });
});
