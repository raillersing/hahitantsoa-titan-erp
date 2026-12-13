/** Typed REST client for TitanSign ERP API (`/api/v1/signatures/`).
 *
 * Fail-closed: relies strictly on Django session cookies + CSRF header, never
 * fabricates local signatures or mock business data, and surfaces server error
 * codes (`503 signature_unavailable`, `403`, `409 signature_revision_obsolete`).
 */

export type TitanSignActivity = 'titan' | 'hahitantsoa';

export interface TitanSignRuntimeFlags {
  titansign_enabled: boolean;
  employee_capture_enabled: boolean;
  paper_scan_enabled: boolean;
  physical_wacom_enabled: boolean;
  external_provider_enabled: boolean;
  experimental_biometrics_enabled: boolean;
  saas_enabled: boolean;
}

export interface IssuedSignatureRequest {
  request_id: string;
  revision_id: string;
  document_sha256: string;
  policy_sha256: string;
  state: string;
  expires_at: string;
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

export interface TitanSignApiClient {
  getStatus(): Promise<TitanSignRuntimeFlags>;
  issueRequest(input: {
    activity: TitanSignActivity;
    dossier_id: string;
    document_id: string;
    revision_id: string;
    event_id?: string | null;
  }): Promise<IssuedSignatureRequest>;
  uploadPaperScan(
    requestId: string,
    input: { scan_sha256: string; scan_size_bytes: number },
  ): Promise<{ scan_id: string; status: string }>;
  reviewPaperScan(
    requestId: string,
    input: { scan_id: string; decision: 'approved' | 'rejected'; note: string },
  ): Promise<PaperScanReviewResult>;
  getDossierHistory(
    activity: TitanSignActivity,
    dossierId: string,
  ): Promise<DossierEvidenceEntry[]>;
  getVerifiedPdfMetadata(requestId: string): Promise<VerifiedPdfMetadata>;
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

  async function requestJson<T>(
    path: string,
    options: { method: 'GET' | 'POST'; body?: unknown } = { method: 'GET' },
  ): Promise<T> {
    const headers: Record<string, string> = { Accept: 'application/json' };
    let serialized: string | undefined;
    if (options.method === 'POST') {
      headers['Content-Type'] = 'application/json';
      const csrf = readCsrfCookie();
      if (csrf) headers['X-CSRFToken'] = csrf;
      serialized = JSON.stringify(options.body ?? {});
    }
    const response = await fetchImpl(`${root}${path}`, {
      method: options.method,
      credentials: 'same-origin',
      headers,
      body: serialized,
    });
    let payload: unknown = null;
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
    if (!response.ok) {
      const code =
        payload && typeof payload === 'object' && 'code' in payload && typeof payload.code === 'string'
          ? payload.code
          : 'signature_request_failed';
      throw new TitanSignApiError(response.status, code);
    }
    return payload as T;
  }

  return {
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
          revision_id: input.revision_id,
          ...(input.event_id !== undefined ? { event_id: input.event_id } : {}),
        },
      });
    },
    uploadPaperScan(requestId, input) {
      return requestJson<{ scan_id: string; status: string }>(
        `/requests/${encodeURIComponent(requestId)}/paper-scan/upload/`,
        { method: 'POST', body: input },
      );
    },
    reviewPaperScan(requestId, input) {
      return requestJson<PaperScanReviewResult>(
        `/requests/${encodeURIComponent(requestId)}/paper-scan/review/`,
        { method: 'POST', body: input },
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
  };
}
