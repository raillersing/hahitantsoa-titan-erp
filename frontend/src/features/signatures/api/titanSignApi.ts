/** Typed REST client for TitanSign ERP API (`/api/v1/signatures/`).
 *
 * Fail-closed: relies strictly on Django session cookies + CSRF header, never
 * fabricates local signatures or mock business data, uploads raw `application/pdf`
 * bytes for server-side SHA-256 verification, and never exposes permanent public URLs.
 */

import {
  remoteInvitationPath,
  type RemoteInvitationApi,
  type RemoteInvitationIssued,
  type RemoteInvitationRow,
} from './remoteInvitation';

export type TitanSignActivity = 'titan' | 'hahitantsoa';

export interface TitanSignRuntimeFlags {
  titansign_enabled: boolean;
  employee_capture_enabled: boolean;
  paper_scan_enabled: boolean;
  remote_signing_enabled?: boolean;
  physical_wacom_enabled: boolean;
  external_provider_enabled: boolean;
  experimental_biometrics_enabled: boolean;
  saas_enabled: boolean;
  pades_seal_enabled?: boolean;
  pades_seal_required?: boolean;
  pades_is_test_pki?: boolean;
}

export interface IssuedSignatureRequest {
  request_id: string;
  revision_id: string;
  document_sha256: string;
  policy_sha256: string;
  state: string;
  expires_at: string;
}

export type ClientSignerCapacity =
  | 'client_signatory'
  | 'authorized_representative'
  | 'legal_representative';

export interface ClientCounterConfirmation {
  customer_id: string;
  signer_name: string;
  signer_capacity: ClientSignerCapacity;
}

export interface CaptureChallenge {
  consent_text: string;
  consent_version: string;
  consent_sha256: string;
  session_id: string;
  document_sha256: string;
  challenge: string;
  participant_role?: string;
  signer_ref?: string;
}

export interface VisualSubmissionFinalizationSummary {
  request_id: string;
  original_pdf_sha256: string;
  signed_pdf_sha256: string;
  manifest_sha256: string;
  outbox_event_id: string;
  projection_status: string;
  signature_mode?: string;
}

export interface VisualSubmissionResult {
  evidence_id: string;
  state?: string;
  finalization?: VisualSubmissionFinalizationSummary;
}

export interface FinalizeRequestResult {
  request_id: string;
  revision_id: string;
  original_pdf_sha256: string;
  signed_pdf_sha256: string;
  manifest_sha256: string;
  outbox_event_id: string;
  projection_status: string;
  signature_mode?: string;
}

export interface UploadedPaperScan {
  scan_id: string;
  scan_sha256: string;
  scan_size_bytes: number;
  status: string;
}

export interface PaperScanReviewResult {
  request_id: string;
  review_id: string;
  decision: 'approved' | 'rejected';
  projection_status: string;
}

export interface DossierEvidenceEntry {
  outbox_event_id: string;
  activity: TitanSignActivity;
  dossier_id: string;
  document_id: string;
  revision_id: string;
  event_id: string | null;
  template_key: string;
  request_id: string;
  original_pdf_sha256: string;
  signed_pdf_sha256: string;
  projection_status: 'projected' | 'unprojected';
  created_at?: string;
}

export interface VerifiedPdfMetadata {
  request_id: string;
  revision_id: string;
  original_pdf_sha256: string;
  signed_pdf_sha256: string;
  pades_verified: boolean;
  pades_reason: string;
}

export interface VerificationReportCertificateIdentity {
  subject: string;
  issuer: string;
  serial_hex: string;
  sha256: string;
  not_before_utc: string | null;
  not_after_utc: string | null;
  is_self_signed: boolean;
  seal_scope: string;
  is_test_or_lab_pki: boolean | null;
}

export interface VerificationReport {
  report_version: string;
  verified_at_utc: string;
  request_id: string;
  revision_id: string;
  verifier_engine: string;
  pdf_integrity: {
    status: string;
    pdf_envelope_valid: boolean;
    original_pdf_sha256: string;
    expected_signed_pdf_sha256: string;
    actual_signed_pdf_sha256: string;
    matches_immutable_receipt: boolean;
  };
  digital_signature_presence: {
    present: boolean;
    inspection_indeterminate?: boolean;
    signature_count: number;
    profile: string;
    overall_offline_pades_status: string;
  };
  final_revision_coverage: {
    status: string;
    covers_whole_document: boolean;
    modification_level: string;
  };
  certificate_identity: VerificationReportCertificateIdentity | null;
  cryptographic_validity: {
    status: string;
    intact: boolean;
    valid: boolean;
  };
  trust_chain: {
    status: string;
    trust_roots_configured: boolean;
    trusted_by_configured_root: boolean;
    is_test_or_lab_pki: boolean | null;
  };
  time_validity: {
    status: string;
    signer_reported_time_utc: string | null;
    cert_not_before_utc: string | null;
    cert_not_after_utc: string | null;
  };
  revocation: {
    status: string;
    checked_online: boolean;
  };
  tsa: {
    status: string;
    present: boolean;
    time_utc: string | null;
  };
  titansign_electronic_evidence: {
    present: boolean;
    signature_mode: string;
    manifest_sha256: string | null;
    projection_status: string | null;
    participants_count: number;
    identification_levels: string[];
  };
  identification_limits: string;
  disclaimers: string[];
  legal_qualification_claimed: boolean;
}

export interface AuthorizedPdfDownload {
  blob: Blob;
  sha256: string;
}

export interface DossierSignatureParticipant {
  participant_id: string;
  role: string;
  signer_ref: string;
  position: number;
  signed?: boolean;
  consumed_at?: string | null;
  evidence_id?: string | null;
  is_next_turn?: boolean;
}

export interface DossierLatestPaperScan {
  scan_id: string;
  scan_sha256: string;
  scan_size_bytes: number;
  status: string;
  uploaded_by_current_actor: boolean;
}

export interface DossierSignatureCustomer {
  id: string;
  display_name: string;
}

export interface DossierSignatureContext {
  activity: TitanSignActivity;
  dossier_id: string;
  customer?: DossierSignatureCustomer | null;
  document_id: string | null;
  document_type: string | null;
  template_key: string | null;
  document_sha256: string | null;
  revision_id: string | null;
  event_id: string | null;
  workflow_stage?: string;
  active_request: IssuedSignatureRequest | null;
  participants: DossierSignatureParticipant[];
  latest_paper_scan: DossierLatestPaperScan | null;
  history: DossierEvidenceEntry[];
  capabilities: {
    can_issue: boolean;
    can_review_scan: boolean;
    can_capture: boolean;
    can_finalize?: boolean;
  };
}

export class TitanSignApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string) {
    super(`TitanSign API error ${status}: ${code}`);
    this.name = 'TitanSignApiError';
    this.status = status;
    this.code = code;
  }
}

export interface TitanSignApiClient extends RemoteInvitationApi {
  getStatus(): Promise<TitanSignRuntimeFlags>;
  issueRequest(input: {
    activity: TitanSignActivity;
    dossier_id: string;
    document_id: string;
    revision_id?: string | null;
    event_id?: string | null;
  }): Promise<IssuedSignatureRequest>;
  issueCaptureChallenge(
    requestId: string,
    participantId: string,
    documentSha256: string,
    clientConfirmation?: ClientCounterConfirmation,
  ): Promise<CaptureChallenge>;
  submitVisualCapture(
    sessionId: string,
    encodedVisualJson: string,
    challengeToken: string,
    idempotencyKey: string,
    consentSha256: string,
  ): Promise<VisualSubmissionResult>;
  finalizeRequest?(requestId: string): Promise<FinalizeRequestResult>;
  uploadPaperScan(requestId: string, pdfFile: Blob): Promise<UploadedPaperScan>;
  reviewPaperScan(
    requestId: string,
    input: { scan_id: string; decision: 'approved' | 'rejected'; note: string },
  ): Promise<PaperScanReviewResult>;
  getDossierContext?(
    activity: TitanSignActivity,
    dossierId: string,
  ): Promise<DossierSignatureContext>;
  getDossierHistory(
    activity: TitanSignActivity,
    dossierId: string,
  ): Promise<DossierEvidenceEntry[]>;
  getVerifiedPdfMetadata(requestId: string): Promise<VerifiedPdfMetadata>;
  getVerificationReport?(requestId: string): Promise<VerificationReport>;
  downloadAuthorizedPdf(
    requestId: string,
    kind: 'original' | 'signed',
  ): Promise<AuthorizedPdfDownload>;
}

function readCsrfCookie(): string | null {
  if (typeof document === 'undefined' || !document.cookie) return null;
  for (const part of document.cookie.split(';')) {
    const [rawName, ...rest] = part.trim().split('=');
    if (rawName === 'csrftoken') {
      return decodeURIComponent(rest.join('='));
    }
  }
  return null;
}

export function createTitanSignApiClient(
  baseUrl = '/api/v1/signatures',
  fetchImpl: typeof fetch = fetch,
): TitanSignApiClient {
  const root = baseUrl.replace(/\/+$/, '');

  async function parseErrorCode(response: Response): Promise<string> {
    try {
      const payload: unknown = await response.json();
      if (
        payload &&
        typeof payload === 'object' &&
        'code' in payload &&
        typeof payload.code === 'string'
      ) {
        return payload.code;
      }
    } catch {
      // Ignore non-JSON error bodies
    }
    return 'signature_request_failed';
  }

  async function requestJson<T>(
    path: string,
    options: {
      method: 'GET' | 'POST';
      body?: unknown;
      rawBody?: string;
      extraHeaders?: Record<string, string>;
    } = { method: 'GET' },
  ): Promise<T> {
    const headers: Record<string, string> = {
      Accept: 'application/json',
      ...(options.extraHeaders ?? {}),
    };
    let serialized: string | undefined;
    if (options.method === 'POST') {
      headers['Content-Type'] = 'application/json';
      const csrf = readCsrfCookie();
      if (csrf) headers['X-CSRFToken'] = csrf;
      serialized = options.rawBody ?? JSON.stringify(options.body ?? {});
    }
    const response = await fetchImpl(`${root}${path}`, {
      method: options.method,
      credentials: 'same-origin',
      headers,
      body: serialized,
    });
    if (!response.ok) {
      throw new TitanSignApiError(response.status, await parseErrorCode(response));
    }
    return (await response.json()) as T;
  }

  return {
    async listRemoteInvitations(requestId) {
      const result = await requestJson<{ invitations: RemoteInvitationRow[] }>(remoteInvitationPath(requestId));
      if (!Array.isArray(result.invitations)) throw new Error('signature_invalid_response');
      return result.invitations;
    },
    issueRemoteInvitation(requestId, input) {
      return requestJson<RemoteInvitationIssued>(remoteInvitationPath(requestId), { method: 'POST', body: input });
    },
    revokeRemoteInvitation(requestId, invitationId) {
      return requestJson<{ invitation_id: string; state: string }>(remoteInvitationPath(requestId, invitationId), { method: 'POST', body: {} });
    },
    async getStatus() {
      const data = await requestJson<{ flags: TitanSignRuntimeFlags }>('/status/');
      return data.flags;
    },
    issueRequest(input) {
      return requestJson<IssuedSignatureRequest>('/requests/issue/', {
        method: 'POST',
        body: {
          activity: input.activity,
          dossier_id: input.dossier_id,
          document_id: input.document_id,
          ...(input.revision_id !== undefined ? { revision_id: input.revision_id } : {}),
          ...(input.event_id !== undefined ? { event_id: input.event_id } : {}),
        },
      });
    },
    issueCaptureChallenge(requestId, participantId, documentSha256, clientConfirmation) {
      return requestJson<CaptureChallenge>(
        `/requests/${encodeURIComponent(requestId)}/participants/${encodeURIComponent(participantId)}/capture/challenge/`,
        {
          method: 'POST',
          body: {
            document_sha256: documentSha256,
            ...(clientConfirmation ? { client_confirmation: clientConfirmation } : {}),
          },
        },
      );
    },
    submitVisualCapture(sessionId, encodedVisualJson, challengeToken, idempotencyKey, consentSha256) {
      return requestJson<VisualSubmissionResult>(
        `/sessions/${encodeURIComponent(sessionId)}/capture/submit/`,
        {
          method: 'POST',
          rawBody: encodedVisualJson,
          extraHeaders: {
            'X-TitanSign-Challenge': challengeToken,
            'X-TitanSign-Consent-SHA256': consentSha256,
            'Idempotency-Key': idempotencyKey,
          },
        },
      );
    },
    finalizeRequest(requestId) {
      return requestJson<FinalizeRequestResult>(
        `/requests/${encodeURIComponent(requestId)}/finalize/`,
        { method: 'POST', body: {} },
      );
    },
    async uploadPaperScan(requestId, pdfFile) {
      const headers: Record<string, string> = {
        Accept: 'application/json',
        'Content-Type': 'application/pdf',
      };
      const csrf = readCsrfCookie();
      if (csrf) headers['X-CSRFToken'] = csrf;
      const response = await fetchImpl(
        `${root}/requests/${encodeURIComponent(requestId)}/paper-scan/upload/`,
        {
          method: 'POST',
          credentials: 'same-origin',
          headers,
          body: pdfFile,
        },
      );
      if (!response.ok) {
        throw new TitanSignApiError(response.status, await parseErrorCode(response));
      }
      return (await response.json()) as UploadedPaperScan;
    },
    reviewPaperScan(requestId, input) {
      return requestJson<PaperScanReviewResult>(
        `/requests/${encodeURIComponent(requestId)}/paper-scan/review/`,
        { method: 'POST', body: input },
      );
    },
    getDossierContext(activity, dossierId) {
      return requestJson<DossierSignatureContext>(
        `/dossiers/${encodeURIComponent(activity)}/${encodeURIComponent(dossierId)}/context/`,
      );
    },
    async getDossierHistory(activity, dossierId) {
      const data = await requestJson<{ entries: DossierEvidenceEntry[] }>(
        `/dossiers/${encodeURIComponent(activity)}/${encodeURIComponent(dossierId)}/history/`,
      );
      return data.entries;
    },
    getVerifiedPdfMetadata(requestId) {
      return requestJson<VerifiedPdfMetadata>(
        `/requests/${encodeURIComponent(requestId)}/verified-pdf/`,
      );
    },
    getVerificationReport(requestId) {
      return requestJson<VerificationReport>(
        `/requests/${encodeURIComponent(requestId)}/verification-report/`,
      );
    },
    async downloadAuthorizedPdf(requestId, kind) {
      const response = await fetchImpl(
        `${root}/requests/${encodeURIComponent(requestId)}/pdf/${encodeURIComponent(kind)}/`,
        {
          method: 'GET',
          credentials: 'same-origin',
          headers: { Accept: 'application/pdf' },
        },
      );
      if (!response.ok) {
        throw new TitanSignApiError(response.status, await parseErrorCode(response));
      }
      const blob = await response.blob();
      const sha256 = response.headers.get('X-TitanSign-PDF-SHA256') ?? '';
      return { blob, sha256 };
    },
  };
}
