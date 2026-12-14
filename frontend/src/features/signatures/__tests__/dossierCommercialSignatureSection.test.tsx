import { render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import {
  TitanSignApiError,
  type DossierSignatureContext,
  type TitanSignApiClient,
  type TitanSignRuntimeFlags,
} from '../api/titanSignApi';
import { DossierCommercialSignatureSection } from '../components/DossierCommercialSignatureSection';

const ENABLED_FLAGS: TitanSignRuntimeFlags = {
  titansign_enabled: true,
  employee_capture_enabled: true,
  paper_scan_enabled: true,
  physical_wacom_enabled: false,
  external_provider_enabled: false,
  experimental_biometrics_enabled: false,
  saas_enabled: false,
};

function makeClient(overrides: Partial<TitanSignApiClient> = {}): TitanSignApiClient {
  return {
    getStatus: vi.fn().mockResolvedValue(ENABLED_FLAGS),
    getDossierContext: vi.fn().mockResolvedValue({
      activity: 'titan',
      dossier_id: '11111111-1111-4111-8111-111111111111',
      document_id: '22222222-2222-4222-8222-222222222222',
      document_type: 'material_contract',
      template_key: 'titan.material_contract.v1',
      document_sha256: 'a'.repeat(64),
      revision_id: '33333333-3333-4333-8333-333333333333',
      event_id: null,
      active_request: null,
      participants: [
        {
          participant_id: '44444444-4444-4444-8444-444444444444',
          role: 'operator',
          signer_ref: 'employee-1',
          position: 1,
        },
      ],
      latest_paper_scan: null,
      history: [],
      capabilities: { can_issue: true, can_review_scan: true, can_capture: true },
    } satisfies DossierSignatureContext),
    issueRequest: vi.fn(),
    issueCaptureChallenge: vi.fn(),
    submitVisualCapture: vi.fn(),
    uploadPaperScan: vi.fn(),
    reviewPaperScan: vi.fn(),
    getDossierHistory: vi.fn().mockResolvedValue([]),
    getVerifiedPdfMetadata: vi.fn(),
    downloadAuthorizedPdf: vi.fn(),
    ...overrides,
  };
}

describe('DossierCommercialSignatureSection (LOT F commercial screen mounting)', () => {
  it('renders nothing (preserves validated UI 100%) when TitanSign returns 503 OFF', async () => {
    const api = makeClient({
      getStatus: vi.fn().mockRejectedValue(new TitanSignApiError(503, 'signature_unavailable')),
    });
    const { container } = render(
      <DossierCommercialSignatureSection
        activity="titan"
        dossierId="11111111-1111-4111-8111-111111111111"
        api={api}
      />,
    );
    await waitFor(() => expect(api.getStatus).toHaveBeenCalled());
    expect(container.firstChild).toBeNull();
  });

  it('shows waiting guidance when TitanSign is ON but no signable PDF exists yet', async () => {
    const api = makeClient({
      getDossierContext: vi.fn().mockResolvedValue({
        activity: 'hahitantsoa',
        dossier_id: '11111111-1111-4111-8111-111111111111',
        document_id: null,
        document_type: null,
        template_key: null,
        document_sha256: null,
        revision_id: null,
        event_id: null,
        active_request: null,
        participants: [],
        latest_paper_scan: null,
        history: [],
        capabilities: { can_issue: true, can_review_scan: false, can_capture: true },
      } satisfies DossierSignatureContext),
    });
    render(
      <DossierCommercialSignatureSection
        activity="hahitantsoa"
        dossierId="11111111-1111-4111-8111-111111111111"
        api={api}
      />,
    );
    expect(await screen.findByTestId('titansign-dossier-awaiting-document')).toBeInTheDocument();
  });

  it('mounts CommercialSignaturePanel with server-resolved document & revision IDs when ON', async () => {
    const api = makeClient();
    render(
      <DossierCommercialSignatureSection
        activity="titan"
        dossierId="11111111-1111-4111-8111-111111111111"
        api={api}
      />,
    );
    expect(await screen.findByTestId('titansign-dossier-section')).toBeInTheDocument();
    expect(
      await screen.findByRole('button', { name: 'Générer une demande de signature' }),
    ).toBeInTheDocument();
    expect(screen.getByText('33333333-3333-4333-8333-333333333333')).toBeInTheDocument();
  });
});
