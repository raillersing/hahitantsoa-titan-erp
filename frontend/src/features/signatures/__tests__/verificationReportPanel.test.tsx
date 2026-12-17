import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { TitanSignApiClient, VerificationReport } from '../api/titanSignApi';
import { CommercialSignaturePanel } from '../components/CommercialSignaturePanel';
import { VerificationReportPanel } from '../components/VerificationReportPanel';

const SAMPLE_REPORT: VerificationReport = {
  report_version: 'titansign-verification-report-v1',
  verified_at_utc: '2026-12-15T18:00:00+00:00',
  request_id: '11111111-1111-4111-8111-111111111111',
  revision_id: '22222222-2222-4222-8222-222222222222',
  verifier_engine: 'pyHanko (offline)',
  pdf_integrity: {
    status: 'pass',
    pdf_envelope_valid: true,
    original_pdf_sha256: 'a'.repeat(64),
    expected_signed_pdf_sha256: 'b'.repeat(64),
    actual_signed_pdf_sha256: 'b'.repeat(64),
    matches_immutable_receipt: true,
  },
  digital_signature_presence: {
    present: true,
    signature_count: 1,
    profile: 'PAdES-B-B',
    overall_offline_pades_status: 'verified',
  },
  final_revision_coverage: {
    status: 'covers_final_revision',
    covers_whole_document: true,
    modification_level: 'NONE',
  },
  certificate_identity: {
    subject: 'CN=Ergon Synthetic Seal',
    issuer: 'CN=Ergon Synthetic Root CA',
    serial_hex: '01ab',
    sha256: 'c'.repeat(64),
    not_before_utc: '2026-12-14T00:00:00+00:00',
    not_after_utc: '2027-01-14T00:00:00+00:00',
    is_self_signed: false,
    seal_scope: 'organizational_seal',
    is_test_or_lab_pki: true,
  },
  cryptographic_validity: {
    status: 'valid',
    intact: true,
    valid: true,
  },
  trust_chain: {
    status: 'trusted_by_configured_root',
    trust_roots_configured: true,
    trusted_by_configured_root: true,
    is_test_or_lab_pki: true,
  },
  time_validity: {
    status: 'valid_at_check_time',
    signer_reported_time_utc: '2026-12-15T17:59:00+00:00',
    cert_not_before_utc: '2026-12-14T00:00:00+00:00',
    cert_not_after_utc: '2027-01-14T00:00:00+00:00',
  },
  revocation: {
    status: 'not_checked_offline',
    checked_online: false,
  },
  tsa: {
    status: 'not_present',
    present: false,
    time_utc: null,
  },
  titansign_electronic_evidence: {
    present: true,
    signature_mode: 'internal_visual_pades_b_b',
    manifest_sha256: 'd'.repeat(64),
    projection_status: 'projected',
    participants_count: 2,
    identification_levels: ['counter_operator_verified_reference'],
  },
  identification_limits:
    'Signature électronique interne / scellement organisationnel : identité client vérifiée au comptoir.',
  disclaimers: [
    'CERTIFICAT DE TEST / LABORATOIRE : PKI synthétique uniquement.',
    'La validité cryptographique ne vaut pas qualification légale (QES).',
  ],
  legal_qualification_claimed: false,
};

describe('VerificationReportPanel (LOT F)', () => {
  it('renders all 11 verification dimensions, test PKI badge, and non-removable disclaimers', () => {
    render(<VerificationReportPanel report={SAMPLE_REPORT} />);

    expect(screen.getByTestId('titansign-verification-report')).toBeInTheDocument();
    expect(screen.getByTestId('titansign-test-pki-badge')).toHaveTextContent(
      /PKI DE TEST \/ LABORATOIRE/i,
    );
    expect(screen.getByText(/1\. Intégrité du fichier PDF/i)).toBeInTheDocument();
    expect(screen.getByText(/2\. Signature numérique embarquée \(PAdES\)/i)).toBeInTheDocument();
    expect(screen.getByText(/3\. Couverture de la révision finale/i)).toBeInTheDocument();
    expect(screen.getByText(/4\. Identité du certificat/i)).toBeInTheDocument();
    expect(screen.getByText(/5\. Validité cryptographique/i)).toBeInTheDocument();
    expect(screen.getByText(/6\. Chaîne de confiance/i)).toBeInTheDocument();
    expect(screen.getByText(/7\. Validité temporelle du certificat/i)).toBeInTheDocument();
    expect(screen.getByText(/8\. Statut de révocation/i)).toBeInTheDocument();
    expect(screen.getByText(/9\. Horodatage qualifié \/ TSA/i)).toBeInTheDocument();
    expect(screen.getByText(/10\. Chaîne de preuve électronique TitanSign/i)).toBeInTheDocument();
    expect(screen.getByText(/11\. Limites d’identification/i)).toBeInTheDocument();
    expect(screen.getByText(/Non — vérification technique uniquement/i)).toBeInTheDocument();
    expect(screen.getByTestId('titansign-verification-disclaimers')).toHaveTextContent(
      /qualification légale \(QES\)/i,
    );
  });

  it('opens the independent verification report from CommercialSignaturePanel history', async () => {
    const user = userEvent.setup();
    const api: TitanSignApiClient = {
      getStatus: vi.fn().mockResolvedValue({
        titansign_enabled: true,
        employee_capture_enabled: true,
        paper_scan_enabled: true,
        physical_wacom_enabled: false,
        external_provider_enabled: false,
        experimental_biometrics_enabled: false,
        saas_enabled: false,
        pades_seal_enabled: true,
        pades_seal_required: false,
        pades_is_test_pki: true,
      }),
      issueRequest: vi.fn(),
      issueCaptureChallenge: vi.fn(),
      submitVisualCapture: vi.fn(),
      uploadPaperScan: vi.fn(),
      reviewPaperScan: vi.fn(),
      getDossierHistory: vi.fn().mockResolvedValue([
        {
          outbox_event_id: '33333333-3333-4333-8333-333333333333',
          activity: 'titan',
          dossier_id: '44444444-4444-4444-8444-444444444444',
          document_id: '55555555-5555-4555-8555-555555555555',
          revision_id: SAMPLE_REPORT.revision_id,
          event_id: null,
          template_key: 'titan.material_contract.v1',
          request_id: SAMPLE_REPORT.request_id,
          original_pdf_sha256: 'a'.repeat(64),
          signed_pdf_sha256: 'b'.repeat(64),
          projection_status: 'projected',
        },
      ]),
      getVerifiedPdfMetadata: vi.fn(),
      getVerificationReport: vi.fn().mockResolvedValue(SAMPLE_REPORT),
      downloadAuthorizedPdf: vi.fn(),
    };

    render(
      <CommercialSignaturePanel
        api={api}
        activity="titan"
        dossierId="44444444-4444-4444-8444-444444444444"
        documentId="55555555-5555-4555-8555-555555555555"
      />,
    );

    const btn = await screen.findByRole('button', {
      name: /Rapport de vérification indépendant/i,
    });
    await user.click(btn);

    await waitFor(() => {
      expect(screen.getByTestId('titansign-verification-report')).toBeInTheDocument();
    });
    expect(api.getVerificationReport).toHaveBeenCalledWith(SAMPLE_REPORT.request_id);
  });
});
