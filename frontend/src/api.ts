import { DATA_CHANGED_EVENT } from "./liveDataEvents";
import type {
  ApplicationRole,
  IdentitySessionsListResponse,
  UserPersonalSessionsResponse,
  SessionQueryParams,
  UserDeviceSession,
  BillingInvoice,
  BillingInvoiceCorrectPayload,
  BillingInvoiceInstallment,
  BillingInvoiceInstallmentScheduleCreatePayload,
  BillingInvoiceSettlePayload,
  BillingCreditNote,
  BillingCreditNoteIssuePayload,
  BillingInstallmentAllocatePayload,
  BillingRefundObligation,
  BillingRefundObligationExecutePayload,
  CashboxMovement,
  CashboxMovementCreatePayload,
  CashboxSession,
  CashboxSessionClosePayload,
  CashboxSessionOpenPayload,
  CashboxCountSubmitPayload,
  CashboxCountValidatePayload,
  CashboxSessionReopenPayload,
  Customer,
  CustomerCreatePayload,
  CustomerUpdatePayload,
  CommercialTimelineEvent,
  DesiredDateWaitlistCreatePayload,
  DesiredDateWaitlistEntry,
  DesiredDateWaitlistTransition,
  HahitantsoaDiscoveryResponse,
  InventoryItem,
  LogisticsEvent,
  LogisticsEventCompletePassationPayload,
  LogisticsEventCompletePassationResponse,
  LogisticsEventCreatePayload,
  LogisticsEventItemLine,
  LogisticsEventItemLineCreatePayload,
  LogisticsEventTransitionPayload,
  LogisticsEventUpdatePayload,
  TitanClosedDay,
  LogisticsEventSignatureUpdatePayload,
  MaterialPackage,
  MaterialPackageCreatePayload,
  MaterialPackageUpdatePayload,
  ReservationAvailabilitySummary,
  ReservationAvailableItemPreview,
  ReservationDraftConfirmResult,
  ReservationDraft,
  ReservationDraftAmendment,
  ReservationDraftAmendmentCreatePayload,
  ReservationDraftCreatePayload,
  ReservationDraftMutationResult,
  ReservationCloseoutSummary,
  LifecycleSummary,
  ReportCategory,
  ReportCategoryResponse,
  ReservationDraftUpdatePayload,
  ReservationItemAvailabilityPreview,
  RoleAssignmentQueryParams,
  RoleQueryParams,
  UserRoleAssignment,
  NumberingSequence,
  NumberingSequenceBrand,
  NumberingSequenceConfigurePayload,
  NumberingSequencePreviewResponse,
  NumberingSequenceType,
  User,
  UserCreatePayload,
  UserUpdatePayload,
  HahitantsoaEventDraft,
  HahitantsoaEventDraftCreatePayload,
  HahitantsoaEventDraftUpdatePayload,
  HahitantsoaCommercialTerms,
  HahitantsoaCommercialTermsUpdatePayload,
  HahitantsoaEventDraftAvailabilityPreview,
  HahitantsoaEventDraftConfirmationPreflight,
  HahitantsoaEventCloseoutSummary,
  HahitantsoaEventDraftAmendmentPreflight,
  HahitantsoaEventDraftAmendmentRequest,
  HahitantsoaEventDraftAmendmentRequestCreatePayload,
  HahitantsoaEventDraftAmendmentRequestUpdatePayload,
  HahitantsoaEventDraftAmendmentRequestLine,
  HahitantsoaEventDraftAmendmentRequestLineCreatePayload,
  HahitantsoaEventDraftAmendmentRequestLineUpdatePayload,
  HahitantsoaEventDraftAmendmentRequestAvailabilityPreview,
  InventoryDamageLossSettlement,
  InventoryDamageLossSettlementCreatePayload,
  InventoryDamageLossSettlementExecution,
  InventoryReturnOperation,
  InventoryReturnOperationCreatePayload,
  DocumentTemplateDefinition,
  DocumentTemplateCreatePayload,
  DocumentTemplateVersion,
  DocumentTemplateVersionCreatePayload,
  DocumentInstance,
  DocumentInstanceListItem,
  DocumentInstanceCreatePayload,
  DocumentInstancePdfGenerationResult,
  UploadedAttachment,
  AuditEvent,
  AuditEventQueryParams,
  Payment,
  BankProfile,
  DepositRecordingPayload,
  DepositRecordingResult,
  BankProfileCreatePayload,
  BankProfileUpdatePayload,
  PaymentWhatsAppReminder,
  PaymentReminderDispatch,
  PaymentActionPayload,
  PaymentCreatePayload,
  PaymentConfirmPayload,
  RefundPaymentCreatePayload,
  RefundPaymentConfirmPayload,
  HahitantsoaVenue,
  HahitantsoaVenueOccupancyResponse,
  HahitantsoaService,
  VisitAppointment,
  VisitAppointmentPayload,
  VisitAppointmentQueryParams,
  VisitResponsible,
} from "./types";


export class ApiError extends Error {
  status: number;
  errors: Record<string, string[]>;

  constructor(message: string, status: number, errors: Record<string, string[]> = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.errors = errors;
  }
}

export const SESSION_REVALIDATION_EVENT = "erp:session-revalidation-required";

function requestSessionRevalidation(status: number): void {
  if ((status === 401 || status === 403) && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(SESSION_REVALIDATION_EVENT, { detail: { status } }));
  }
}

async function parseErrorResponse(
  response: Response,
): Promise<{ message: string; errors: Record<string, string[]> }> {
  let message = "The requested data could not be loaded.";
  let errors: Record<string, string[]> = {};
  try {
    const errorData = await response.json();
    if (errorData && typeof errorData === "object") {
      if (typeof errorData.detail === "string") {
        message = errorData.detail;
      } else {
        const parts: string[] = [];
        for (const [key, value] of Object.entries(errorData)) {
          if (Array.isArray(value)) {
            const strArray = value.map(String);
            errors[key] = strArray;
            parts.push(`${key}: ${strArray.join(", ")}`);
          } else if (typeof value === "string") {
            errors[key] = [value];
            parts.push(`${key}: ${value}`);
          }
        }
        if (parts.length > 0) {
          message = parts.join("; ");
        }
      }
    }
  } catch {
    if (response.statusText) {
      message = `${response.statusText} (${response.status})`;
    }
  }
  return { message, errors };
}

async function parseJsonResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    requestSessionRevalidation(response.status);
    const parsed = await parseErrorResponse(response);
    throw new ApiError(parsed.message, response.status, parsed.errors);
  }

  return (await response.json()) as T;
}

async function getAuthenticatedJson<T>(
  url: string,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch(url, {
    credentials: "include",
    cache: "no-store",
    signal,
  });

  return parseJsonResponse<T>(response);
}

function getCsrfToken(): string {
  const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}

async function getCsrfTokenForWrite(signal?: AbortSignal): Promise<string> {
  const existingToken = getCsrfToken();
  if (existingToken) {
    return existingToken;
  }

  await getSession(signal);
  const bootstrappedToken = getCsrfToken();
  if (!bootstrappedToken) {
    throw new Error("La protection CSRF n'a pas pu être initialisée.");
  }
  return bootstrappedToken;
}

async function unsafeAuthenticatedRequest(
  url: string,
  init: RequestInit,
  signal?: AbortSignal,
): Promise<Response> {
  const csrfToken = await getCsrfTokenForWrite(signal);
  const headers = new Headers(init.headers);
  headers.set("X-CSRFToken", csrfToken);

  const response = await fetch(url, {
    ...init,
    credentials: "include",
    headers,
    signal,
  });
  if (response.ok && !url.startsWith("/api/v1/auth/")) {
    window.dispatchEvent(new Event(DATA_CHANGED_EVENT));
  }
  return response;
}

async function postAuthenticatedJson<T>(
  url: string,
  payload: object,
  signal?: AbortSignal,
  options?: { headers?: HeadersInit },
): Promise<T> {
  const response = await unsafeAuthenticatedRequest(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...options?.headers,
    },
    body: JSON.stringify(payload),
  }, signal);

  return parseJsonResponse<T>(response);
}

async function postAuthenticated<T>(url: string, signal?: AbortSignal): Promise<T> {
  const response = await unsafeAuthenticatedRequest(url, { method: "POST" }, signal);
  return parseJsonResponse<T>(response);
}

async function postAuthenticatedMultipart<T>(
  url: string,
  body: FormData,
  signal?: AbortSignal,
): Promise<T> {
  const response = await unsafeAuthenticatedRequest(url, {
    method: "POST",
    body,
  }, signal);
  return parseJsonResponse<T>(response);
}

async function patchAuthenticatedJson<T>(
  url: string,
  payload: object,
  signal?: AbortSignal,
): Promise<T> {
  const response = await unsafeAuthenticatedRequest(url, {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(payload),
  }, signal);

  return parseJsonResponse<T>(response);
}

async function deleteAuthenticated(
  url: string,
  signal?: AbortSignal,
): Promise<void> {
  const response = await unsafeAuthenticatedRequest(url, { method: "DELETE" }, signal);
  if (!response.ok) {
    await parseJsonResponse<unknown>(response);
  }
}

function buildReservationPeriodQuery(startAt: string, endAt: string): string {
  return new URLSearchParams({
    start_at: startAt,
    end_at: endAt,
  }).toString();
}

export function getInventoryItems(
  signal?: AbortSignal,
  includeInactive = false,
  period?: { startAt: string; endAt: string },
): Promise<InventoryItem[]> {
  const query = new URLSearchParams();
  if (includeInactive) query.set("include_inactive", "true");
  if (period) {
    query.set("start_at", period.startAt);
    query.set("end_at", period.endAt);
  }
  const suffix = query.toString();
  return getAuthenticatedJson(`/api/v1/inventory/items/${suffix ? `?${suffix}` : ""}`, signal);
}

export function getInventoryItem(
  id: string,
  signal?: AbortSignal,
): Promise<InventoryItem> {
  return getAuthenticatedJson(`/api/v1/inventory/items/${id}/`, signal);
}

export function createInventoryItem(
  payload: Partial<InventoryItem>,
  signal?: AbortSignal,
): Promise<InventoryItem> {
  return postAuthenticatedJson("/api/v1/inventory/items/", payload, signal);
}

export function updateInventoryItem(
  id: string,
  payload: Partial<InventoryItem>,
  signal?: AbortSignal,
): Promise<InventoryItem> {
  return patchAuthenticatedJson(`/api/v1/inventory/items/${id}/`, payload, signal);
}

export function deleteInventoryItem(id: string, signal?: AbortSignal): Promise<void> {
  return deleteAuthenticated(`/api/v1/inventory/items/${id}/`, signal);
}

export type CashboxSessionQueryParams = {
  operator_id?: string;
  status?: "open" | "closed";
};

export type CashboxMovementQueryParams = {
  session_id?: string;
  direction?: "cash_in" | "cash_out";
};

function buildQuery(params?: Record<string, string | undefined>): string {
  if (!params) {
    return "";
  }

  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value) {
      query.set(key, value);
    }
  }

  const search = query.toString();
  return search ? `?${search}` : "";
}

export function getCashboxSessions(
  params?: CashboxSessionQueryParams,
  signal?: AbortSignal,
): Promise<CashboxSession[]> {
  return getAuthenticatedJson(`/api/v1/cashbox/sessions/${buildQuery(params)}`, signal);
}

export function getCashboxSession(
  id: string,
  signal?: AbortSignal,
): Promise<CashboxSession> {
  return getAuthenticatedJson(`/api/v1/cashbox/sessions/${id}/`, signal);
}

export function openCashboxSession(
  payload: CashboxSessionOpenPayload,
  signal?: AbortSignal,
): Promise<CashboxSession> {
  return postAuthenticatedJson("/api/v1/cashbox/sessions/open/", payload, signal);
}

export function closeCashboxSession(
  id: string,
  payload: CashboxSessionClosePayload,
  signal?: AbortSignal,
): Promise<CashboxSession> {
  return postAuthenticatedJson(`/api/v1/cashbox/sessions/${id}/close/`, payload, signal);
}

export function submitCashboxCount(
  id: string,
  payload: CashboxCountSubmitPayload,
  signal?: AbortSignal,
): Promise<CashboxSession> {
  return postAuthenticatedJson(`/api/v1/cashbox/sessions/${id}/submit-count/`, payload, signal);
}

export function validateCashboxCount(
  id: string,
  payload: CashboxCountValidatePayload,
  signal?: AbortSignal,
): Promise<CashboxSession> {
  return postAuthenticatedJson(`/api/v1/cashbox/sessions/${id}/validate-count/`, payload, signal);
}

export function reopenCashboxSession(
  id: string,
  payload: CashboxSessionReopenPayload,
  signal?: AbortSignal,
): Promise<CashboxSession> {
  return postAuthenticatedJson(`/api/v1/cashbox/sessions/${id}/reopen/`, payload, signal);
}

export function getCashboxMovements(
  params?: CashboxMovementQueryParams,
  signal?: AbortSignal,
): Promise<CashboxMovement[]> {
  return getAuthenticatedJson(`/api/v1/cashbox/movements/${buildQuery(params)}`, signal);
}

export function createCashboxMovement(
  sessionId: string,
  payload: CashboxMovementCreatePayload,
  signal?: AbortSignal,
): Promise<CashboxMovement> {
  return postAuthenticatedJson(`/api/v1/cashbox/sessions/${sessionId}/movements/`, payload, signal);
}

export type CustomerSearchParams = {
  name?: string;
  email?: string;
  phone?: string;
  lifecycle_status?: "prospect" | "client";
  party_type?: "individual" | "company";
};

export function getCustomers(
  params?: CustomerSearchParams,
  signal?: AbortSignal,
): Promise<Customer[]> {
  let url = "/api/v1/customers/";
  if (params) {
    const qs = new URLSearchParams();
    if (params.name) qs.set("name", params.name);
    if (params.email) qs.set("email", params.email);
    if (params.phone) qs.set("phone", params.phone);
    if (params.lifecycle_status) qs.set("lifecycle_status", params.lifecycle_status);
    if (params.party_type) qs.set("party_type", params.party_type);
    const qsStr = qs.toString();
    if (qsStr) url += `?${qsStr}`;
  }
  return getAuthenticatedJson(url, signal);
}

export function getVisitAppointments(
  params?: VisitAppointmentQueryParams,
  signal?: AbortSignal,
): Promise<VisitAppointment[]> {
  return getAuthenticatedJson(`/api/v1/visits/appointments/${buildQuery(params)}`, signal);
}

export function getVisitResponsibles(signal?: AbortSignal): Promise<VisitResponsible[]> {
  return getAuthenticatedJson("/api/v1/visits/responsibles/", signal);
}

export function createVisitAppointment(
  payload: VisitAppointmentPayload,
  signal?: AbortSignal,
): Promise<VisitAppointment> {
  return postAuthenticatedJson("/api/v1/visits/appointments/", payload, signal);
}

export function updateVisitAppointment(
  id: string,
  payload: Partial<VisitAppointmentPayload>,
  signal?: AbortSignal,
): Promise<VisitAppointment> {
  return patchAuthenticatedJson(`/api/v1/visits/appointments/${id}/`, payload, signal);
}

export function completeVisitAppointment(id: string, signal?: AbortSignal): Promise<VisitAppointment> {
  return postAuthenticated(`/api/v1/visits/appointments/${id}/complete/`, signal);
}

export function cancelVisitAppointment(id: string, signal?: AbortSignal): Promise<VisitAppointment> {
  return postAuthenticated(`/api/v1/visits/appointments/${id}/cancel/`, signal);
}

export function getCustomer(
  id: string,
  signal?: AbortSignal,
): Promise<Customer> {
  return getAuthenticatedJson(`/api/v1/customers/${id}/`, signal);
}

export function createCustomer(
  payload: CustomerCreatePayload,
  signal?: AbortSignal,
): Promise<Customer> {
  return postAuthenticatedJson("/api/v1/customers/create/", payload, signal);
}

export function updateCustomer(
  id: string,
  payload: CustomerUpdatePayload,
  signal?: AbortSignal,
): Promise<Customer> {
  return postAuthenticatedJson(
    `/api/v1/customers/${id}/update/`,
    payload,
    signal,
  );
}

export function convertProspectToClient(
  id: string,
  signal?: AbortSignal,
): Promise<Customer> {
  return postAuthenticatedJson(`/api/v1/customers/${id}/convert/`, {}, signal);
}

export function transitionProspectStatus(
  id: string,
  payload: {
    prospect_status: string;
    reason?: string;
    next_follow_up?: string | null;
    follow_up_owner_id?: string | null;
  },
  signal?: AbortSignal,
): Promise<Customer> {
  return postAuthenticatedJson(`/api/v1/customers/${id}/prospect-status/`, payload, signal);
}

export function getCustomerTimeline(
  id: string,
  signal?: AbortSignal,
): Promise<CommercialTimelineEvent[]> {
  return getAuthenticatedJson(`/api/v1/customers/${id}/timeline/`, signal);
}

export function getReportCategory(
  category: ReportCategory,
  period?: string,
  signal?: AbortSignal,
): Promise<ReportCategoryResponse> {
  const query = period ? `?period=${encodeURIComponent(period)}` : "";
  return getAuthenticatedJson<unknown>(`/api/v1/reports/${category}/${query}`, signal).then(
    (response) => normalizeReportCategoryResponse(response, category, period),
  );
}

export interface TabularExportParams {
  scope?: "all" | "titan" | "hahitantsoa" | string;
  start_date?: string;
  end_date?: string;
  method?: string;
}

export async function downloadTabularExport(
  exportType: "sales" | "payments" | "cautions" | "breakage",
  params: TabularExportParams = {},
): Promise<void> {
  const query = new URLSearchParams({ format: "csv" });
  if (params.scope && params.scope !== "all") query.set("scope", params.scope);
  if (params.start_date) query.set("start_date", params.start_date);
  if (params.end_date) query.set("end_date", params.end_date);
  if (params.method && params.method !== "all") query.set("method", params.method);

  const response = await fetch(`/api/v1/reports/exports/${exportType}/?${query.toString()}`, {
    credentials: "include",
  });

  if (!response.ok) {
    if (response.status === 401 || response.status === 403) {
      throw new Error("Vous n'avez pas l'autorisation d'exporter ce document.");
    }
    throw new Error(`Erreur lors du téléchargement de l'export (${response.status}).`);
  }

  const disposition = response.headers.get("Content-Disposition");
  let filename = `export-${exportType}-${new Date().toISOString().slice(0, 10)}.csv`;
  if (disposition) {
    const match = disposition.match(/filename="?([^";]+)"?/);
    if (match && match[1]) {
      filename = match[1];
    }
  }

  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

const REPORT_KPI_LABELS: Record<string, string> = {
  reservation_created: "Réservations créées",
  reservation_confirmed: "Réservations confirmées",
  reservation_cancelled: "Réservations annulées",
  reservation_scope_split: "Répartition des volets",
  revenue_invoiced: "Chiffre d’affaires facturé",
  revenue_collected: "Chiffre d’affaires encaissé",
  revenue_outstanding: "Solde restant dû",
  credit_note_total: "Avoirs émis",
  refund_total: "Remboursements",
  payment_method_split: "Répartition des moyens de paiement",
  payment_due_date: "Échéances impayées",
  payment_interim: "Paiements intermédiaires",
  payment_reconciled: "Paiements rapprochés",
  prospect_funnel: "Entonnoir prospects",
  prospect_conversion_rate: "Taux de conversion",
  prospect_delay: "Délai de conversion",
  prospect_overdue_recall: "Relances prospects en retard",
  logistics_prepared: "Opérations préparées",
  logistics_delivered: "Opérations livrées",
  logistics_returned: "Opérations retournées",
  logistics_delay: "Retards logistiques",
  logistics_exception: "Exceptions logistiques",
  inventory_available: "Stock disponible",
  inventory_reserved: "Stock réservé",
  inventory_dispatched: "Stock sorti",
  inventory_returned: "Stock retourné",
  inventory_utilization: "Taux d’utilisation du stock",
  inventory_breakage: "Casse inventaire",
  inventory_loss: "Pertes inventaire",
  doc_contract: "Contrats",
  doc_amendment: "Avenants",
  doc_delivery_note: "Bons de livraison",
  doc_missing_signature: "Signatures manquantes",
};

function reportKpiLabel(key: string): string {
  return REPORT_KPI_LABELS[key] ?? key.replaceAll("_", " ");
}

function reportKpiValue(value: unknown): string | number {
  if (typeof value === "number" || typeof value === "string") return value;
  if (!value || typeof value !== "object") return "—";
  return Object.entries(value as Record<string, unknown>)
    .map(([entryKey, entryValue]) => `${entryKey}: ${String(entryValue)}`)
    .join(" · ");
}

function reportKpiFormat(key: string): "money" | "percent" | "number" | undefined {
  if (key.includes("revenue") || key.includes("refund") || key.includes("credit_note") || key.includes("payment_interim") || key.includes("payment_reconciled")) {
    return "money";
  }
  if (key.includes("rate") || key.includes("utilization")) return "percent";
  if (key.includes("split") || key.includes("funnel")) return undefined;
  return "number";
}

function normalizeReportCategoryResponse(
  response: unknown,
  fallbackCategory: ReportCategory,
  fallbackPeriod?: string,
): ReportCategoryResponse {
  if (!response || typeof response !== "object") {
    throw new Error("Le format du rapport reçu est invalide.");
  }
  const payload = response as {
    category?: ReportCategory;
    period?: string;
    kpis?: unknown;
  };
  if (Array.isArray(payload.kpis)) {
    return {
      category: payload.category ?? fallbackCategory,
      period: payload.period ?? fallbackPeriod ?? "month",
      kpis: payload.kpis as ReportCategoryResponse["kpis"],
    };
  }
  if (!payload.kpis || typeof payload.kpis !== "object") {
    throw new Error("Le format des indicateurs du rapport est invalide.");
  }
  const kpis = Object.entries(payload.kpis as Record<string, unknown>).map(([key, rawValue]) => {
    const details = rawValue && typeof rawValue === "object" ? rawValue as Record<string, unknown> : {};
    return {
      key,
      label: reportKpiLabel(key),
      value: reportKpiValue(details.value ?? rawValue),
      previous_value: details.previous_period_value === undefined ? undefined : reportKpiValue(details.previous_period_value),
      trend_pct: typeof details.trend_percentage === "number" ? details.trend_percentage : undefined,
      format: reportKpiFormat(key),
    };
  });
  return {
    category: payload.category ?? fallbackCategory,
    period: payload.period ?? fallbackPeriod ?? "month",
    kpis,
  };
}

export async function deleteCustomer(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  const response = await unsafeAuthenticatedRequest(`/api/v1/customers/${id}/delete/`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: "{}",
  }, signal);
  if (!response.ok) {
    const parsed = await parseErrorResponse(response);
    throw new ApiError(parsed.message, response.status, parsed.errors);
  }
}

export function getDesiredDateWaitlistEntries(
  customerId: string,
  signal?: AbortSignal,
): Promise<DesiredDateWaitlistEntry[]> {
  return getAuthenticatedJson(`/api/v1/customers/${encodeURIComponent(customerId)}/desired-dates/`, signal);
}

export function getDesiredDateWaitlistEntry(
  customerId: string,
  entryId: string,
  signal?: AbortSignal,
): Promise<DesiredDateWaitlistEntry> {
  return getAuthenticatedJson(
    `/api/v1/customers/${encodeURIComponent(customerId)}/desired-dates/${encodeURIComponent(entryId)}/`,
    signal,
  );
}

export function createDesiredDateWaitlistEntry(
  customerId: string,
  payload: DesiredDateWaitlistCreatePayload,
  signal?: AbortSignal,
): Promise<DesiredDateWaitlistEntry> {
  return postAuthenticatedJson(
    `/api/v1/customers/${encodeURIComponent(customerId)}/desired-dates/`,
    payload,
    signal,
  );
}

export function transitionDesiredDateWaitlistEntry(
  customerId: string,
  entryId: string,
  transition: DesiredDateWaitlistTransition,
  signal?: AbortSignal,
): Promise<DesiredDateWaitlistEntry> {
  return postAuthenticatedJson(
    `/api/v1/customers/${encodeURIComponent(customerId)}/desired-dates/${encodeURIComponent(entryId)}/${transition}/`,
    {},
    signal,
  );
}

export async function checkEndpointPermission(
  endpoint: string,
  method: string = "OPTIONS",
  signal?: AbortSignal,
): Promise<boolean> {
  try {
    const response = await fetch(endpoint, {
      method,
      credentials: "include",
      signal,
    });
    return response.ok;
  } catch {
    return false;
  }
}

export async function checkCustomerWritePermission(
  signal?: AbortSignal,
): Promise<boolean> {
  try {
    const response = await fetch("/api/v1/customers/create/", {
      method: "OPTIONS",
      credentials: "include",
      signal,
    });
    return response.ok;
  } catch {
    return false;
  }
}

export function getHahitantsoaDiscoveryItems(
  signal?: AbortSignal,
): Promise<HahitantsoaDiscoveryResponse> {
  return getAuthenticatedJson("/api/v1/hahitantsoa/discovery-items/", signal);
}

export function getHahitantsoaVenueOccupancy(
  startAt: string,
  endAt: string,
  venueName?: string,
  signal?: AbortSignal,
): Promise<HahitantsoaVenueOccupancyResponse> {
  const query = new URLSearchParams(buildReservationPeriodQuery(startAt, endAt));
  if (venueName !== undefined) {
    query.set("venue_name", venueName);
  }
  return getAuthenticatedJson(`/api/v1/hahitantsoa/venue-occupancy/?${query}`, signal);
}

export function getReservationAvailabilitySummary(
  startAt: string,
  endAt: string,
): Promise<ReservationAvailabilitySummary> {
  const query = buildReservationPeriodQuery(startAt, endAt);
  return getAuthenticatedJson(
    `/api/v1/reservations/availability-summary/?${query}`,
  );
}

export function getReservationAvailableItemPreviews(
  startAt: string,
  endAt: string,
  signal?: AbortSignal,
): Promise<ReservationAvailableItemPreview[]> {
  const query = buildReservationPeriodQuery(startAt, endAt);
  return getAuthenticatedJson(
    `/api/v1/reservations/available-item-previews/?${query}`,
    signal,
  );
}

export function getReservationItemAvailabilityPreview(
  inventoryItemId: string,
  startAt: string,
  endAt: string,
): Promise<ReservationItemAvailabilityPreview> {
  const query = buildReservationPeriodQuery(startAt, endAt);
  return getAuthenticatedJson(
    `/api/v1/reservations/items/${inventoryItemId}/availability-preview/?${query}`,
  );
}

export function getReservationDrafts(
  customerId?: string,
  signal?: AbortSignal,
): Promise<ReservationDraft[]> {
  let url = "/api/v1/reservations/drafts/";
  if (customerId) {
    url += `?customer_id=${encodeURIComponent(customerId)}`;
  }
  return getAuthenticatedJson(url, signal);
}

export function registerProformaRequest(domain: "titan", id: string): Promise<ReservationDraft>;
export function registerProformaRequest(domain: "hahitantsoa", id: string): Promise<HahitantsoaEventDraft>;
export function registerProformaRequest(domain: "titan" | "hahitantsoa", id: string): Promise<ReservationDraft | HahitantsoaEventDraft> {
  const prefix = domain === "titan" ? "/api/v1/reservations/drafts/" : "/api/v1/hahitantsoa/event-drafts/";
  return postAuthenticatedJson(`${prefix}${encodeURIComponent(id)}/proforma-request/`, {});
}

export function getReservationDraft(
  draftId: string,
  signal?: AbortSignal,
): Promise<ReservationDraft> {
  return getAuthenticatedJson(
    `/api/v1/reservations/drafts/${draftId}/`,
    signal,
  );
}

export function getReservationDraftLifecycle(
  draftId: string,
  signal?: AbortSignal,
): Promise<LifecycleSummary> {
  return getAuthenticatedJson(
    `/api/v1/reservations/drafts/${encodeURIComponent(draftId)}/lifecycle/`,
    signal,
  );
}

export function getReservationDraftAmendments(
  draftId: string,
  signal?: AbortSignal,
): Promise<ReservationDraftAmendment[]> {
  return getAuthenticatedJson(
    `/api/v1/reservations/drafts/${encodeURIComponent(draftId)}/amendments/`,
    signal,
  );
}

export function createReservationDraftAmendment(
  draftId: string,
  payload: ReservationDraftAmendmentCreatePayload,
  signal?: AbortSignal,
): Promise<ReservationDraftAmendment> {
  return postAuthenticatedJson(
    `/api/v1/reservations/drafts/${encodeURIComponent(draftId)}/amendments/`,
    payload,
    signal,
  );
}

export function createReservationDraft(
  payload: ReservationDraftCreatePayload,
): Promise<ReservationDraft> {
  return postAuthenticatedJson("/api/v1/reservations/drafts/", payload);
}

export function updateReservationDraft(
  draftId: string,
  payload: ReservationDraftUpdatePayload,
): Promise<ReservationDraft> {
  return patchAuthenticatedJson(
    `/api/v1/reservations/drafts/${draftId}/`,
    payload,
  );
}

export function markReservationDraftContractSigned(
  draftId: string,
  signal?: AbortSignal,
): Promise<ReservationDraftMutationResult> {
  return postAuthenticatedJson(
    `/api/v1/reservations/drafts/${draftId}/contract-signed/`,
    {},
    signal,
  );
}

export function markReservationDraftRequiredDepositReceived(
  draftId: string,
  signal?: AbortSignal,
): Promise<ReservationDraftMutationResult> {
  return postAuthenticatedJson(
    `/api/v1/reservations/drafts/${draftId}/required-deposit-received/`,
    {},
    signal,
  );
}

export function confirmReservationDraft(
  draftId: string,
  signal?: AbortSignal,
): Promise<ReservationDraftConfirmResult> {
  return postAuthenticatedJson(
    `/api/v1/reservations/drafts/${draftId}/confirm/`,
    {},
    signal,
  );
}

export function cancelReservationDraft(
  draftId: string,
  payload: { reason?: string } = {},
  signal?: AbortSignal,
): Promise<ReservationDraft> {
  return postAuthenticatedJson(
    `/api/v1/reservations/drafts/${draftId}/cancel/`,
    payload,
    signal,
  );
}

export function deleteReservationDraft(
  draftId: string,
  signal?: AbortSignal,
): Promise<void> {
  return postAuthenticatedJson(
    `/api/v1/reservations/drafts/${encodeURIComponent(draftId)}/delete/`,
    {},
    signal,
  ).then(() => undefined);
}

export async function getDocumentArtifactHtml(
  documentInstanceId: string,
  signal?: AbortSignal,
): Promise<string> {
  const response = await fetch(
    `/api/v1/documents/instances/${documentInstanceId}/artifact/`,
    {
      credentials: "include",
      signal,
    },
  );

  if (response.status === 401 || response.status === 403) {
    throw new Error(
      "The private artifact preview requires an authenticated session with document access.",
    );
  }

  if (response.status === 404) {
    throw new Error(
      "No generated HTML artifact was found for this document instance.",
    );
  }

  if (!response.ok) {
    throw new Error("The requested document artifact could not be loaded.");
  }

  return response.text();
}

export async function getDocumentInstancePdfBlob(
  documentInstanceId: string,
  signal?: AbortSignal,
): Promise<Blob> {
  const response = await fetch(
    `/api/v1/documents/instances/${documentInstanceId}/pdf/`,
    {
      credentials: "include",
      signal,
    },
  );

  if (response.status === 401 || response.status === 403) {
    throw new ApiError(
      "The PDF preview requires an authenticated session with document access.",
      response.status,
    );
  }

  if (response.status === 404) {
    throw new ApiError("No generated PDF artifact was found for this document instance.", 404);
  }

  if (!response.ok) {
    throw new ApiError("The requested PDF artifact could not be loaded.", response.status);
  }

  return response.blob();
}

export function getHahitantsoaEventDrafts(
  customerId?: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraft[]> {
  let url = "/api/v1/hahitantsoa/event-drafts/";
  if (customerId) {
    url += `?customer=${encodeURIComponent(customerId)}`;
  }
  return getAuthenticatedJson(url, signal);
}

export function getHahitantsoaCommercialTerms(
  signal?: AbortSignal,
): Promise<HahitantsoaCommercialTerms> {
  return getAuthenticatedJson("/api/v1/hahitantsoa/commercial-terms/", signal);
}

export function updateHahitantsoaCommercialTerms(
  payload: HahitantsoaCommercialTermsUpdatePayload,
  signal?: AbortSignal,
): Promise<HahitantsoaCommercialTerms> {
  return patchAuthenticatedJson(
    "/api/v1/hahitantsoa/commercial-terms/",
    payload,
    signal,
  );
}

export function getHahitantsoaEventDraft(
  draftId: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraft> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/`,
    signal,
  );
}

export function createHahitantsoaEventDraft(
  payload: HahitantsoaEventDraftCreatePayload,
): Promise<HahitantsoaEventDraft> {
  return postAuthenticatedJson("/api/v1/hahitantsoa/event-drafts/", payload);
}

export function updateHahitantsoaEventDraft(
  draftId: string,
  payload: HahitantsoaEventDraftUpdatePayload,
): Promise<HahitantsoaEventDraft> {
  return patchAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/`,
    payload,
  );
}

export async function deleteHahitantsoaEventDraft(
  draftId: string,
): Promise<void> {
  const response = await unsafeAuthenticatedRequest(`/api/v1/hahitantsoa/event-drafts/${draftId}/`, {
    method: "DELETE",
  });
  if (!response.ok) {
    const parsed = await parseErrorResponse(response);
    throw new ApiError(parsed.message, response.status, parsed.errors);
  }
}

export function getHahitantsoaEventDraftAvailabilityPreview(
  draftId: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraftAvailabilityPreview> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/availability-preview/`,
    signal,
  );
}

export function getHahitantsoaEventDraftConfirmationPreflight(
  draftId: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraftConfirmationPreflight> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/confirmation-preflight/`,
    signal,
  );
}

export function getHahitantsoaEventDraftAmendmentPreflight(
  draftId: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraftAmendmentPreflight> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-preflight/`,
    signal,
  );
}

export function confirmHahitantsoaEventDraft(
  draftId: string,
  signal?: AbortSignal,
): Promise<{ status: string; public_reference: string; blocked_item_count: number; event_draft: HahitantsoaEventDraft }> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/confirm/`,
    {},
    signal,
  );
}

export function cancelHahitantsoaEventDraft(
  draftId: string,
  reason: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraft> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/cancel/`,
    { reason },
    signal,
  );
}

export function resumeHahitantsoaEventDraft(
  draftId: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraft> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/resume/`,
    {},
    signal,
  );
}

export function markHahitantsoaEventDraftRequiredDepositReceived(
  draftId: string,
  signal?: AbortSignal,
): Promise<{ status: string; public_reference: string; event_draft: HahitantsoaEventDraft }> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/required-deposit-received/`,
    {},
    signal,
  );
}

export function markHahitantsoaEventDraftContractSigned(
  draftId: string,
  signal?: AbortSignal,
): Promise<{ status: string; public_reference: string; event_draft: HahitantsoaEventDraft }> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/contract-signed/`,
    {},
    signal,
  );
}

export function getHahitantsoaEventDraftAmendmentRequests(
  draftId: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraftAmendmentRequest[]> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-requests/`,
    signal,
  );
}

export function createHahitantsoaEventDraftAmendmentRequest(
  draftId: string,
  payload: HahitantsoaEventDraftAmendmentRequestCreatePayload,
  signal?: AbortSignal,
): Promise<{ amendment_request: HahitantsoaEventDraftAmendmentRequest }> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-requests/`,
    payload,
    signal,
  );
}

export function updateHahitantsoaEventDraftAmendmentRequest(
  draftId: string,
  amendmentRequestId: string,
  payload: HahitantsoaEventDraftAmendmentRequestUpdatePayload,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraftAmendmentRequest> {
  return patchAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-requests/${amendmentRequestId}/`,
    payload,
    signal,
  );
}

export function applyHahitantsoaEventDraftAmendmentRequest(
  draftId: string,
  amendmentRequestId: string,
  signal?: AbortSignal,
): Promise<{ amendment_request: HahitantsoaEventDraftAmendmentRequest }> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-requests/${amendmentRequestId}/apply/`,
    {},
    signal,
  );
}

export function getHahitantsoaEventDraftAmendmentRequest(
  draftId: string,
  amendmentRequestId: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraftAmendmentRequest> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-requests/${amendmentRequestId}/`,
    signal,
  );
}

export function getHahitantsoaEventDraftAmendmentRequestLines(
  draftId: string,
  amendmentRequestId: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraftAmendmentRequestLine[]> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-requests/${amendmentRequestId}/lines/`,
    signal,
  );
}

export function createHahitantsoaEventDraftAmendmentRequestLine(
  draftId: string,
  amendmentRequestId: string,
  payload: HahitantsoaEventDraftAmendmentRequestLineCreatePayload,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraftAmendmentRequestLine> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-requests/${amendmentRequestId}/lines/`,
    payload,
    signal,
  );
}

export function updateHahitantsoaEventDraftAmendmentRequestLine(
  draftId: string,
  amendmentRequestId: string,
  lineId: string,
  payload: HahitantsoaEventDraftAmendmentRequestLineUpdatePayload,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraftAmendmentRequestLine> {
  return patchAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-requests/${amendmentRequestId}/lines/${lineId}/`,
    payload,
    signal,
  );
}

export async function deleteHahitantsoaEventDraftAmendmentRequestLine(
  draftId: string,
  amendmentRequestId: string,
  lineId: string,
): Promise<void> {
  const response = await unsafeAuthenticatedRequest(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-requests/${amendmentRequestId}/lines/${lineId}/`,
    {
      method: "DELETE",
    },
  );
  if (!response.ok) {
    const parsed = await parseErrorResponse(response);
    throw new ApiError(parsed.message, response.status, parsed.errors);
  }
}

export function getHahitantsoaEventDraftAmendmentRequestAvailabilityPreflight(
  draftId: string,
  amendmentRequestId: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraftAmendmentRequestAvailabilityPreview> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/amendment-requests/${amendmentRequestId}/availability-preflight/`,
    signal,
  );
}

export function getDocumentTemplates(
  signal?: AbortSignal,
): Promise<DocumentTemplateDefinition[]> {
  return getAuthenticatedJson<
    | DocumentTemplateDefinition[]
    | { items: DocumentTemplateDefinition[]; count: number }
  >("/api/v1/documents/templates/", signal).then((payload) =>
    Array.isArray(payload) ? payload : payload.items,
  );
}

export async function getDocumentTemplatePreview(
  templateKey: string,
  signal?: AbortSignal,
  showVariables = false,
  partyType: "individual" | "company" = "individual",
): Promise<string> {
  const params = new URLSearchParams({ party_type: partyType });
  if (showVariables) params.set("show_variables", "1");
  const query = `?${params.toString()}`;
  const response = await fetch(
    `/api/v1/documents/templates/${encodeURIComponent(templateKey)}/preview/${query}`,
    { credentials: "include", signal },
  );
  if (!response.ok) {
    requestSessionRevalidation(response.status);
    const parsed = await parseErrorResponse(response);
    throw new ApiError(parsed.message, response.status, parsed.errors);
  }
  return response.text();
}

export async function getHahitantsoaEventDraftDocumentPreview(
  eventDraftId: string,
  templateKey: string,
  signal?: AbortSignal,
): Promise<string> {
  const params = new URLSearchParams({ template_key: templateKey });
  const response = await fetch(
    `/api/v1/hahitantsoa/event-drafts/${encodeURIComponent(eventDraftId)}/documents/preview/?${params.toString()}`,
    { credentials: "include", signal },
  );
  if (!response.ok) {
    requestSessionRevalidation(response.status);
    const parsed = await parseErrorResponse(response);
    throw new ApiError(parsed.message, response.status, parsed.errors);
  }
  return response.text();
}

export async function getReservationDraftDocumentPreview(
  reservationDraftId: string,
  templateKey: string,
  signal?: AbortSignal,
): Promise<string> {
  const params = new URLSearchParams({ template_key: templateKey });
  const response = await fetch(
    `/api/v1/reservations/drafts/${encodeURIComponent(reservationDraftId)}/document-preview/?${params.toString()}`,
    { credentials: "include", signal },
  );
  if (!response.ok) {
    requestSessionRevalidation(response.status);
    const parsed = await parseErrorResponse(response);
    throw new ApiError(parsed.message, response.status, parsed.errors);
  }
  return response.text();
}

export function createDocumentTemplate(
  payload: DocumentTemplateCreatePayload,
  signal?: AbortSignal,
): Promise<DocumentTemplateDefinition> {
  return postAuthenticatedJson("/api/v1/documents/document-templates/", payload, signal);
}

export function deleteDocumentTemplate(
  templateId: string,
  signal?: AbortSignal,
): Promise<void> {
  return unsafeAuthenticatedRequest(`/api/v1/documents/document-templates/${encodeURIComponent(templateId)}/`, {
    method: "DELETE",
  }, signal).then((response) => {
    if (!response.ok) {
      throw new Error(`Suppression échouée (${response.status})`);
    }
  });
}

export function getDocumentTemplateVersions(
  templateId?: string,
  signal?: AbortSignal,
): Promise<DocumentTemplateVersion[]> {
  const url = templateId
    ? `/api/v1/documents/document-template-versions/?template=${encodeURIComponent(templateId)}`
    : "/api/v1/documents/document-template-versions/";
  return getAuthenticatedJson(url, signal);
}

export function createDocumentTemplateVersion(
  payload: DocumentTemplateVersionCreatePayload,
  signal?: AbortSignal,
): Promise<DocumentTemplateVersion> {
  return postAuthenticatedJson("/api/v1/documents/document-template-versions/", payload, signal);
}

export function activateDocumentTemplateVersion(
  id: string,
  signal?: AbortSignal,
): Promise<DocumentTemplateVersion> {
  return postAuthenticatedJson(`/api/v1/documents/document-template-versions/${id}/activate/`, {}, signal);
}

export function getReservationDraftDocumentInstances(
  reservationDraftId: string,
  signal?: AbortSignal,
): Promise<DocumentInstance[]> {
  return getAuthenticatedJson(
    `/api/v1/documents/reservation-drafts/${reservationDraftId}/instances/`,
    signal,
  );
}

export function getDocumentInstances(
  params?: {
    document_type?: string;
    business_scope?: string;
    status?: string;
    customer_id?: string;
    date_from?: string;
    date_to?: string;
    search?: string;
    ordering?: string;
  },
  signal?: AbortSignal,
): Promise<DocumentInstanceListItem[]> {
  const qs = new URLSearchParams();
  if (params?.document_type) qs.set("document_type", params.document_type);
  if (params?.business_scope) qs.set("business_scope", params.business_scope);
  if (params?.status) qs.set("status", params.status);
  if (params?.customer_id) qs.set("customer_id", params.customer_id);
  if (params?.date_from) qs.set("date_from", params.date_from);
  if (params?.date_to) qs.set("date_to", params.date_to);
  if (params?.search) qs.set("search", params.search);
  if (params?.ordering) qs.set("ordering", params.ordering);
  const query = qs.toString();
  return getAuthenticatedJson(
    `/api/v1/documents/instances/${query ? `?${query}` : ""}`,
    signal,
  );
}

export function uploadAttachment(
  file: File,
  category: string,
  scope: {
    customerId?: string;
    reservationDraftId?: string;
    hahitantsoaEventDraftId?: string;
  },
  signal?: AbortSignal,
  label?: string,
): Promise<UploadedAttachment> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("category", category);
  if (label?.trim()) formData.append("label", label.trim());
  if (scope.customerId) formData.append("customer_id", scope.customerId);
  if (scope.reservationDraftId) formData.append("reservation_draft_id", scope.reservationDraftId);
  if (scope.hahitantsoaEventDraftId) formData.append("hahitantsoa_event_draft_id", scope.hahitantsoaEventDraftId);
  return postAuthenticatedMultipart<UploadedAttachment>("/api/v1/documents/attachments/", formData, signal);
}

export function getCustomerAttachments(
  customerId: string,
  signal?: AbortSignal,
): Promise<UploadedAttachment[]> {
  return getAuthenticatedJson(
    `/api/v1/documents/attachments/?customer_id=${encodeURIComponent(customerId)}`,
    signal,
  );
}

export function getDossierAttachments(
  domain: "titan" | "hahitantsoa",
  id: string,
  signal?: AbortSignal,
): Promise<UploadedAttachment[]> {
  const key = domain === "titan" ? "reservation_draft_id" : "hahitantsoa_event_draft_id";
  return getAuthenticatedJson(`/api/v1/documents/attachments/?${key}=${encodeURIComponent(id)}`, signal);
}

export type LibraryAttachment = UploadedAttachment & {
  customer_name: string;
  dossier_reference: string;
};

export function getAttachmentLibrary(
  filters: { scope: string; search: string; category: string; offset: number },
  signal?: AbortSignal,
): Promise<{ count: number; results: LibraryAttachment[] }> {
  const query = new URLSearchParams({
    scope: filters.scope, search: filters.search, category: filters.category,
    offset: String(filters.offset), limit: "25",
  });
  return getAuthenticatedJson(`/api/v1/documents/attachments/library/?${query}`, signal);
}

export async function downloadAttachment(
  id: string,
  signal?: AbortSignal,
): Promise<Blob> {
  const response = await fetch(`/api/v1/documents/attachments/${id}/download/`, {
    credentials: "include",
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    requestSessionRevalidation(response.status);
    const parsed = await parseErrorResponse(response);
    throw new ApiError(parsed.message, response.status, parsed.errors);
  }
  return response.blob();
}

export function deleteAttachment(id: string, signal?: AbortSignal): Promise<void> {
  return unsafeAuthenticatedRequest(`/api/v1/documents/attachments/${id}/`, {
    method: "DELETE",
  }, signal).then(response => {
    if (!response.ok) return parseJsonResponse<void>(response);
  });
}

export function createReservationDraftDocumentInstance(
  reservationDraftId: string,
  payload: DocumentInstanceCreatePayload,
  signal?: AbortSignal,
): Promise<DocumentInstance> {
  return postAuthenticatedJson(
    `/api/v1/documents/reservation-drafts/${reservationDraftId}/instances/`,
    payload,
    signal,
  );
}

export function getReservationDraftDocumentInstance(
  reservationDraftId: string,
  id: string,
  signal?: AbortSignal,
): Promise<DocumentInstance> {
  return getAuthenticatedJson(
    `/api/v1/documents/reservation-drafts/${reservationDraftId}/instances/${id}/`,
    signal,
  );
}
export function generateReservationDraftDocumentInstance(
  reservationDraftId: string,
  id: string,
  signal?: AbortSignal,
): Promise<DocumentInstance> {
  return postAuthenticatedJson(
    `/api/v1/documents/reservation-drafts/${reservationDraftId}/instances/${id}/generate/`,
    {},
    signal,
  );
}

export function generateReservationDraftDocumentInstancePdf(
  reservationDraftId: string,
  id: string,
  signal?: AbortSignal,
): Promise<DocumentInstancePdfGenerationResult> {
  return postAuthenticatedJson(
    `/api/v1/documents/reservation-drafts/${reservationDraftId}/instances/${id}/generate-pdf/`,
    {},
    signal,
  );
}

export function convertProformaToContract(
  documentInstanceId: string,
  signal?: AbortSignal,
): Promise<DocumentInstance> {
  return postAuthenticatedJson(
    `/api/v1/documents/instances/${documentInstanceId}/convert-to-contract/`,
    {},
    signal,
  );
}

export function voidProforma(
  documentInstanceId: string,
  reason: string = "",
  signal?: AbortSignal,
): Promise<DocumentInstance> {
  return postAuthenticatedJson(
    `/api/v1/documents/instances/${documentInstanceId}/void/`,
    { reason },
    signal,
  );
}

export function overrideDocumentInstanceContent(
  documentInstanceId: string,
  htmlContent: string,
  signal?: AbortSignal,
): Promise<DocumentInstance> {
  return postAuthenticatedJson(
    `/api/v1/documents/instances/${documentInstanceId}/override-content/`,
    { html_content: htmlContent },
    signal,
  );
}

// ---- Hahitantsoa Event Draft Documents ----

export function getHahitantsoaEventDraftDocumentInstances(
  eventDraftId: string,
  signal?: AbortSignal,
): Promise<DocumentInstance[]> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${eventDraftId}/documents/`,
    signal,
  );
}

export function createHahitantsoaEventDraftDocumentInstance(
  eventDraftId: string,
  payload: DocumentInstanceCreatePayload,
  signal?: AbortSignal,
): Promise<DocumentInstance> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${eventDraftId}/documents/`,
    payload,
    signal,
  );
}

export function getHahitantsoaEventDraftDocumentInstance(
  eventDraftId: string,
  id: string,
  signal?: AbortSignal,
): Promise<DocumentInstance> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${eventDraftId}/documents/${id}/`,
    signal,
  );
}

export function generateHahitantsoaEventDraftDocumentInstance(
  eventDraftId: string,
  id: string,
  signal?: AbortSignal,
): Promise<DocumentInstance> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${eventDraftId}/documents/${id}/generate/`,
    {},
    signal,
  );
}

export function generateHahitantsoaEventDraftDocumentInstancePdf(
  eventDraftId: string,
  id: string,
  signal?: AbortSignal,
): Promise<DocumentInstancePdfGenerationResult> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${eventDraftId}/documents/${id}/generate-pdf/`,
    {},
    signal,
  );
}

// ---- Payments ----
export function getPayments(
  reservationDraftIdOrSignal?: string | AbortSignal,
  signal?: AbortSignal,
): Promise<Payment[]> {
  if (typeof reservationDraftIdOrSignal === "string") {
    return getAuthenticatedJson(
      `/api/v1/payments/?reservation_draft_id=${encodeURIComponent(reservationDraftIdOrSignal)}`,
      signal,
    );
  }
  return getAuthenticatedJson("/api/v1/payments/", reservationDraftIdOrSignal);
}

export function getHahitantsoaEventDraftPayments(
  eventDraftId: string,
  signal?: AbortSignal,
): Promise<Payment[]> {
  return getAuthenticatedJson(
    `/api/v1/payments/?hahitantsoa_event_draft_id=${encodeURIComponent(eventDraftId)}`,
    signal,
  );
}

export function getPaymentWhatsAppReminder(
  draftId: string,
  businessScope: 'titan' | 'hahitantsoa',
  signal?: AbortSignal,
): Promise<PaymentWhatsAppReminder> {
  const query = businessScope === 'titan'
    ? `reservation_draft_id=${encodeURIComponent(draftId)}`
    : `hahitantsoa_event_draft_id=${encodeURIComponent(draftId)}`;
  return getAuthenticatedJson(`/api/v1/payments/reminder/whatsapp/?${query}`, signal);
}

export function preparePaymentReminderDispatch(
  draftId: string,
  businessScope: 'titan' | 'hahitantsoa',
  reminderKey = 'payment_due',
  signal?: AbortSignal,
): Promise<PaymentReminderDispatch> {
  const payload = businessScope === 'titan'
    ? { reservation_draft_id: draftId, reminder_key: reminderKey }
    : { hahitantsoa_event_draft_id: draftId, reminder_key: reminderKey };
  return postAuthenticatedJson('/api/v1/notifications/payment-reminders/', payload, signal);
}

export function createPayment(
  payload: PaymentCreatePayload,
  signal?: AbortSignal,
): Promise<Payment> {
  return postAuthenticatedJson('/api/v1/payments/', payload, signal);
}

export function recordConfirmedDeposit(
  payload: DepositRecordingPayload,
  signal?: AbortSignal,
): Promise<DepositRecordingResult> {
  return postAuthenticatedJson('/api/v1/payments/deposits/record/', payload, signal);
}

export function getPayment(
  id: string,
  signal?: AbortSignal,
): Promise<Payment> {
  return getAuthenticatedJson(`/api/v1/payments/${id}/`, signal);
}

export function confirmPayment(
  id: string,
  payload: PaymentConfirmPayload,
  signal?: AbortSignal,
): Promise<Payment> {
  return postAuthenticatedJson(`/api/v1/payments/${id}/confirm/`, payload, signal);
}

export function cancelPayment(
  id: string,
  payload: PaymentActionPayload = {},
  signal?: AbortSignal,
): Promise<Payment> {
  return postAuthenticatedJson(`/api/v1/payments/${id}/cancel/`, payload, signal);
}

export function reconcilePayment(
  id: string,
  payload: PaymentActionPayload = {},
  signal?: AbortSignal,
): Promise<Payment> {
  return postAuthenticatedJson(`/api/v1/payments/${id}/reconcile/`, payload, signal);
}

export function createRefundPayment(
  payload: RefundPaymentCreatePayload,
  signal?: AbortSignal,
): Promise<Payment> {
  return postAuthenticatedJson('/api/v1/payments/refund/', payload, signal);
}

export function confirmRefundPayment(
  id: string,
  payload: RefundPaymentConfirmPayload = {},
  signal?: AbortSignal,
): Promise<Payment> {
  return postAuthenticatedJson(`/api/v1/payments/${id}/refund-confirm/`, payload, signal);
}
// ---- Billing Invoices ----

export function getBillingInvoices(
  reservationDraftIdOrSignal?: string | AbortSignal,
  signal?: AbortSignal,
): Promise<BillingInvoice[]> {
  if (typeof reservationDraftIdOrSignal === "string") {
    return getAuthenticatedJson(
      `/api/v1/billing/invoices/?reservation_draft_id=${encodeURIComponent(reservationDraftIdOrSignal)}`,
      signal,
    );
  }
  return getAuthenticatedJson("/api/v1/billing/invoices/", reservationDraftIdOrSignal);
}

export function getHahitantsoaEventDraftBillingInvoices(
  eventDraftId: string,
  signal?: AbortSignal,
): Promise<BillingInvoice[]> {
  return getAuthenticatedJson(
    `/api/v1/billing/invoices/?hahitantsoa_event_draft_id=${encodeURIComponent(eventDraftId)}`,
    signal,
  );
}

export function getBillingInvoice(id: string, signal?: AbortSignal): Promise<BillingInvoice> {
  return getAuthenticatedJson(`/api/v1/billing/invoices/${id}/`, signal);
}

export function settleBillingInvoice(
  id: string,
  payload: BillingInvoiceSettlePayload,
  signal?: AbortSignal,
): Promise<BillingInvoice> {
  return postAuthenticatedJson(`/api/v1/billing/invoices/${id}/settle/`, payload, signal);
}

export function cancelBillingInvoice(
  id: string,
  notes: string = "",
  signal?: AbortSignal,
): Promise<BillingInvoice> {
  return postAuthenticatedJson(`/api/v1/billing/invoices/${id}/cancel/`, { notes }, signal);
}

export function createBillingInvoiceInstallments(
  id: string,
  payload: BillingInvoiceInstallmentScheduleCreatePayload,
  signal?: AbortSignal,
): Promise<BillingInvoiceInstallment[]> {
  return postAuthenticatedJson(`/api/v1/billing/invoices/${id}/installments/`, payload, signal);
}

export function allocateBillingInstallment(
  id: string,
  payload: BillingInstallmentAllocatePayload,
  signal?: AbortSignal,
): Promise<BillingInvoiceInstallment> {
  return postAuthenticatedJson(`/api/v1/billing/installments/${id}/allocate/`, payload, signal);
}

export function correctBillingInvoice(
  id: string,
  payload: BillingInvoiceCorrectPayload,
  signal?: AbortSignal,
): Promise<BillingRefundObligation> {
  return postAuthenticatedJson(`/api/v1/billing/invoices/${id}/correct/`, payload, signal);
}

export function executeBillingRefundObligation(
  id: string,
  payload: BillingRefundObligationExecutePayload,
  signal?: AbortSignal,
): Promise<BillingRefundObligation> {
  return postAuthenticatedJson(`/api/v1/billing/refund-obligations/${id}/execute/`, payload, signal);
}

export function getBillingCreditNotes(
  invoiceId: string,
  signal?: AbortSignal,
): Promise<BillingCreditNote[]> {
  return getAuthenticatedJson(`/api/v1/billing/invoices/${invoiceId}/credit-notes/`, signal);
}

export function issueBillingCreditNote(
  invoiceId: string,
  payload: BillingCreditNoteIssuePayload,
  signal?: AbortSignal,
): Promise<BillingCreditNote> {
  return postAuthenticatedJson(`/api/v1/billing/invoices/${invoiceId}/credit-notes/`, payload, signal);
}

export function getBillingCreditNote(
  invoiceId: string,
  creditNoteId: string,
  signal?: AbortSignal,
): Promise<BillingCreditNote> {
  return getAuthenticatedJson(`/api/v1/billing/invoices/${invoiceId}/credit-notes/${creditNoteId}/`, signal);
}

export function cancelBillingCreditNote(
  invoiceId: string,
  creditNoteId: string,
  notes: string = "",
  signal?: AbortSignal,
): Promise<BillingCreditNote> {
  return postAuthenticatedJson(
    `/api/v1/billing/invoices/${invoiceId}/credit-notes/${creditNoteId}/cancel/`,
    { notes },
    signal,
  );
}
// ---- Inventory Stock Movements ----

export function getStockMovements(
  signal?: AbortSignal,
): Promise<import('./types').InventoryStockMovement[]> {
  return getAuthenticatedJson('/api/v1/inventory/stock-movements/', signal);
}

export function getInventoryStorageLocations(
  signal?: AbortSignal,
): Promise<Array<{ id: string; name: string }>> {
  return getAuthenticatedJson('/api/v1/inventory/storage-locations/', signal);
}

export function createStockMovement(
  payload: import('./types').StockMovementCreatePayload,
  signal?: AbortSignal,
): Promise<import('./types').InventoryStockMovement> {
  return postAuthenticatedJson('/api/v1/inventory/stock-movements/', payload, signal);
}
// ---- Logistics Events ----

export function getLogisticsEvents(
  reservationDraftIdOrSignal?: string | AbortSignal,
  signal?: AbortSignal,
): Promise<LogisticsEvent[]> {
  if (typeof reservationDraftIdOrSignal === "string") {
    return getAuthenticatedJson(
      `/api/v1/logistics/events/?reservation_draft_id=${encodeURIComponent(reservationDraftIdOrSignal)}`,
      signal,
    );
  }
  return getAuthenticatedJson("/api/v1/logistics/events/", reservationDraftIdOrSignal);
}

export function getHahitantsoaEventDraftLogisticsEvents(
  eventDraftId: string,
  signal?: AbortSignal,
): Promise<LogisticsEvent[]> {
  return getAuthenticatedJson(
    `/api/v1/logistics/events/?hahitantsoa_event_draft_id=${encodeURIComponent(eventDraftId)}`,
    signal,
  );
}

export function getTitanClosedDays(
  year?: number,
  signal?: AbortSignal,
): Promise<TitanClosedDay[]> {
  const suffix = year ? `?year=${year}` : "";
  return getAuthenticatedJson(`/api/v1/logistics/closed-days/${suffix}`, signal);
}

export function transitionLogisticsEvent(
  id: string,
  payload: LogisticsEventTransitionPayload,
  signal?: AbortSignal,
): Promise<LogisticsEvent> {
  return postAuthenticatedJson(`/api/v1/logistics/events/${id}/transition/`, payload, signal);
}

export function createLogisticsEvent(
  payload: LogisticsEventCreatePayload,
  signal?: AbortSignal,
): Promise<LogisticsEvent> {
  return postAuthenticatedJson("/api/v1/logistics/events/create/", payload, signal);
}

export function updateLogisticsEvent(
  id: string,
  payload: LogisticsEventUpdatePayload,
  signal?: AbortSignal,
): Promise<LogisticsEvent> {
  return postAuthenticatedJson(`/api/v1/logistics/events/${id}/update/`, payload, signal);
}

export function getLogisticsEvent(
  id: string,
  signal?: AbortSignal,
): Promise<LogisticsEvent> {
  return getAuthenticatedJson(`/api/v1/logistics/events/${id}/`, signal);
}

export function getLogisticsEventItemLines(
  id: string,
  signal?: AbortSignal,
): Promise<LogisticsEventItemLine[]> {
  return getAuthenticatedJson(`/api/v1/logistics/events/${id}/lines/`, signal);
}

export function addLogisticsEventItemLine(
  id: string,
  payload: LogisticsEventItemLineCreatePayload,
  signal?: AbortSignal,
): Promise<LogisticsEventItemLine> {
  return postAuthenticatedJson(`/api/v1/logistics/events/${id}/lines/add/`, payload, signal);
}

export async function removeLogisticsEventItemLine(
  id: string,
  lineId: string,
  signal?: AbortSignal,
): Promise<void> {
  const response = await unsafeAuthenticatedRequest(`/api/v1/logistics/events/${id}/lines/${lineId}/remove/`, {
    method: "POST",
  }, signal);
  if (!response.ok) {
    const parsed = await parseErrorResponse(response);
    throw new ApiError(parsed.message, response.status, parsed.errors);
  }
}

export function completeLogisticsPassation(
  id: string,
  payload: LogisticsEventCompletePassationPayload,
  signal?: AbortSignal,
): Promise<LogisticsEventCompletePassationResponse> {
  return postAuthenticatedJson(`/api/v1/logistics/events/${id}/complete-passation/`, payload, signal);
}

export function updateLogisticsEventSignature(
  id: string,
  payload: LogisticsEventSignatureUpdatePayload,
  signal?: AbortSignal,
): Promise<LogisticsEvent> {
  return postAuthenticatedJson(`/api/v1/logistics/events/${id}/signature/`, payload, signal);
}
// ---- Return Operations ----

export function getReturnOperations(
  signal?: AbortSignal,
): Promise<InventoryReturnOperation[]> {
  return getAuthenticatedJson('/api/v1/inventory/return-operations/', signal);
}

export function createReturnOperation(
  payload: InventoryReturnOperationCreatePayload,
  signal?: AbortSignal,
): Promise<InventoryReturnOperation> {
  return postAuthenticatedJson('/api/v1/inventory/return-operations/', payload, signal);
}

export function validateReturnOperation(
  id: string,
  signal?: AbortSignal,
): Promise<InventoryReturnOperation> {
  return postAuthenticatedJson(`/api/v1/inventory/return-operations/${id}/validate/`, {}, signal);
}
// ---- Damage & Loss Settlements ----

export function getDamageLossSettlements(
  signal?: AbortSignal,
): Promise<InventoryDamageLossSettlement[]> {
  return getAuthenticatedJson('/api/v1/inventory/damage-loss-settlements/', signal);
}

export function createDamageLossSettlement(
  payload: InventoryDamageLossSettlementCreatePayload,
  signal?: AbortSignal,
): Promise<InventoryDamageLossSettlement> {
  return postAuthenticatedJson('/api/v1/inventory/damage-loss-settlements/', payload, signal);
}

export function validateDamageLossSettlement(
  id: string,
  signal?: AbortSignal,
): Promise<InventoryDamageLossSettlement> {
  return postAuthenticatedJson(`/api/v1/inventory/damage-loss-settlements/${id}/validate/`, {}, signal);
}

export function getDamageLossSettlementExecutions(
  settlementId?: string,
  signal?: AbortSignal,
): Promise<InventoryDamageLossSettlementExecution[]> {
  const query = settlementId ? `?settlement=${encodeURIComponent(settlementId)}` : "";
  return getAuthenticatedJson(`/api/v1/inventory/damage-loss-settlement-executions/${query}`, signal);
}

export function createDamageLossSettlementExecution(
  settlementId: string,
  signal?: AbortSignal,
): Promise<InventoryDamageLossSettlementExecution> {
  return postAuthenticatedJson(
    "/api/v1/inventory/damage-loss-settlement-executions/",
    { settlement: settlementId },
    signal,
  );
}

export function executeDamageLossSettlementExecution(
  executionId: string,
  signal?: AbortSignal,
): Promise<InventoryDamageLossSettlementExecution> {
  return postAuthenticatedJson(
    `/api/v1/inventory/damage-loss-settlement-executions/${executionId}/execute/`,
    {},
    signal,
  );
}

export function generateExcessReceivableInvoice(
  excessReceivableId: string,
  signal?: AbortSignal,
): Promise<DocumentInstance> {
  return postAuthenticatedJson(
    `/api/v1/inventory/excess-receivables/${excessReceivableId}/generate-invoice/`,
    {},
    signal,
  );
}

export function getReservationDraftCloseoutSummary(
  reservationDraftId: string,
  signal?: AbortSignal,
): Promise<ReservationCloseoutSummary> {
  return getAuthenticatedJson(
    `/api/v1/reservations/drafts/${reservationDraftId}/closeout/`,
    signal,
  );
}

export function closeReservationDraft(
  reservationDraftId: string,
  idempotencyKey: string,
  signal?: AbortSignal,
): Promise<ReservationCloseoutSummary> {
  return postAuthenticatedJson(
    `/api/v1/reservations/drafts/${reservationDraftId}/closeout/execute/`,
    {},
    signal,
    { headers: { "Idempotency-Key": idempotencyKey } },
  );
}

export function getHahitantsoaEventDraftCloseoutSummary(
  eventDraftId: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventCloseoutSummary> {
  return getAuthenticatedJson(`/api/v1/hahitantsoa/event-drafts/${eventDraftId}/closeout/`, signal);
}

export function getHahitantsoaEventDraftLifecycle(
  eventDraftId: string,
  signal?: AbortSignal,
): Promise<LifecycleSummary> {
  return getAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${encodeURIComponent(eventDraftId)}/lifecycle/`,
    signal,
  );
}

export function closeHahitantsoaEventDraft(
  eventDraftId: string,
  idempotencyKey: string,
  signatureExceptionReason = "",
  signal?: AbortSignal,
): Promise<HahitantsoaEventCloseoutSummary> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${eventDraftId}/closeout/execute/`,
    { signature_exception_reason: signatureExceptionReason },
    signal,
    { headers: { "Idempotency-Key": idempotencyKey } },
  );
}

// ---- Identity / Role Management ----

function buildRoleQuery(params?: RoleQueryParams): string {
  if (!params) return "";
  const qs = new URLSearchParams();
  if (params.name) qs.set("name", params.name);
  if (params.is_system_managed !== undefined)
    qs.set("is_system_managed", String(params.is_system_managed));
  if (params.is_active !== undefined)
    qs.set("is_active", String(params.is_active));
  const qsStr = qs.toString();
  return qsStr ? `?${qsStr}` : "";
}

function buildRoleAssignmentQuery(params?: RoleAssignmentQueryParams): string {
  if (!params) return "";
  const qs = new URLSearchParams();
  if (params.user_id) qs.set("user_id", params.user_id);
  if (params.role_id) qs.set("role_id", params.role_id);
  if (params.assigned_after) qs.set("assigned_after", params.assigned_after);
  if (params.assigned_before) qs.set("assigned_before", params.assigned_before);
  if (params.is_active !== undefined)
    qs.set("is_active", String(params.is_active));
  const qsStr = qs.toString();
  return qsStr ? `?${qsStr}` : "";
}

export function getRoles(
  params?: RoleQueryParams,
  signal?: AbortSignal,
): Promise<ApplicationRole[]> {
  return getAuthenticatedJson(
    `/api/v1/identity/roles/${buildRoleQuery(params)}`,
    signal,
  );
}

export function getRoleAssignments(
  params?: RoleAssignmentQueryParams,
  signal?: AbortSignal,
): Promise<UserRoleAssignment[]> {
  return getAuthenticatedJson(
    `/api/v1/identity/assignments/${buildRoleAssignmentQuery(params)}`,
    signal,
  );
}

export async function checkIdentityWritePermission(
  signal?: AbortSignal,
): Promise<boolean> {
  return checkEndpointPermission("/api/v1/identity/roles/", "OPTIONS", signal);
}

export function getUsers(
  search?: string,
  signal?: AbortSignal,
): Promise<User[]> {
  let url = "/api/v1/identity/users/";
  if (search) {
    url += `?search=${encodeURIComponent(search)}`;
  }
  return getAuthenticatedJson(url, signal);
}

export function createUser(
  payload: UserCreatePayload,
  signal?: AbortSignal,
): Promise<User> {
  return postAuthenticatedJson("/api/v1/identity/users/", payload, signal);
}

export function updateUser(
  id: string | number,
  payload: UserUpdatePayload,
  signal?: AbortSignal,
): Promise<User> {
  return patchAuthenticatedJson(`/api/v1/identity/users/${id}/`, payload, signal);
}

export function resetUserPassword(
  id: string | number,
  newPassword: string,
  signal?: AbortSignal,
): Promise<{ detail: string }> {
  return postAuthenticatedJson(
    `/api/v1/identity/users/${id}/reset-password/`,
    { new_password: newPassword },
    signal,
  );
}

export function getApplicationRoles(
  signal?: AbortSignal,
): Promise<ApplicationRole[]> {
  return getRoles(undefined, signal);
}

export function createApplicationRole(
  payload: { name: string; slug: string; description?: string; is_active?: boolean },
  signal?: AbortSignal,
): Promise<ApplicationRole> {
  return postAuthenticatedJson("/api/v1/identity/roles/", payload, signal);
}

function buildSessionQuery(params?: SessionQueryParams): string {
  if (!params) return "";
  const qs = new URLSearchParams();
  if (params.user_id) qs.set("user_id", params.user_id);
  if (typeof params.is_active === "boolean") qs.set("is_active", String(params.is_active));
  if (typeof params.has_concurrent === "boolean") qs.set("has_concurrent", String(params.has_concurrent));
  if (params.device_type) qs.set("device_type", params.device_type);
  if (params.search) qs.set("search", params.search);
  const q = qs.toString();
  return q ? `?${q}` : "";
}

export function getIdentitySessions(
  params?: SessionQueryParams,
  signal?: AbortSignal,
): Promise<IdentitySessionsListResponse> {
  return getAuthenticatedJson(
    `/api/v1/identity/sessions/${buildSessionQuery(params)}`,
    signal,
  );
}

export function getMyDeviceSessions(
  signal?: AbortSignal,
): Promise<UserPersonalSessionsResponse> {
  return getAuthenticatedJson("/api/v1/identity/sessions/me/", signal);
}

export function revokeDeviceSession(
  sessionId: string,
  signal?: AbortSignal,
): Promise<{ detail: string; session_id: string }> {
  return postAuthenticatedJson(
    `/api/v1/identity/sessions/${sessionId}/revoke/`,
    {},
    signal,
  );
}

export function revokeAllOtherDeviceSessions(
  signal?: AbortSignal,
): Promise<{ detail: string; revoked_count: number }> {
  return postAuthenticatedJson(
    "/api/v1/identity/sessions/revoke-others/",
    {},
    signal,
  );
}

function buildAuditQuery(params?: AuditEventQueryParams): string {
  if (!params) return "";
  const qs = new URLSearchParams();
  if (params.action) qs.set("action", params.action);
  if (params.target_type) qs.set("target_type", params.target_type);
  if (params.target_id) qs.set("target_id", params.target_id);
  if (params.actor_id) qs.set("actor_id", params.actor_id);
  if (params.created_after) qs.set("created_after", params.created_after);
  if (params.created_before) qs.set("created_before", params.created_before);
  if (params.search) qs.set("search", params.search);
  if (params.page) qs.set("page", String(params.page));
  if (params.page_size) qs.set("page_size", String(params.page_size));
  const qsStr = qs.toString();
  return qsStr ? `?${qsStr}` : "";
}

export function getAuditEvents(
  params?: AuditEventQueryParams,
  signal?: AbortSignal,
): Promise<AuditEvent[]> {
  return getAuthenticatedJson(`/api/v1/audit/events/${buildAuditQuery(params)}`, signal);
}

export function getAuditEventsPage(
  params: AuditEventQueryParams,
  signal?: AbortSignal,
): Promise<import("./types").AuditEventPage> {
  return getAuthenticatedJson(
    `/api/v1/audit/events/${buildAuditQuery({ page: 1, page_size: 50, ...params })}`,
    signal,
  );
}

export function getAuditEvent(id: string, signal?: AbortSignal): Promise<AuditEvent> {
  return getAuthenticatedJson(`/api/v1/audit/events/${id}/`, signal);
}

// ---- Permission helpers for FE-A gating ----

export async function checkReturnsWritePermission(
  signal?: AbortSignal,
): Promise<boolean> {
  return checkEndpointPermission("/api/v1/inventory/return-operations/", "OPTIONS", signal);
}

export async function checkDamageLossWritePermission(
  signal?: AbortSignal,
): Promise<boolean> {
  return checkEndpointPermission("/api/v1/inventory/damage-loss-settlements/", "OPTIONS", signal);
}

// ---- Auth ----

export type SessionUser = {
  id: string;
  username: string;
  display_name: string;
  is_staff: boolean;
  roles: string[];
  capabilities?: Record<string, boolean>;
  reportCategories?: ReportCategory[];
};

export type SessionStateResponse =
  | { authenticated: false; user: null }
  | { authenticated: true; user: SessionUser };

export function getSession(signal?: AbortSignal): Promise<SessionStateResponse> {
  return getAuthenticatedJson("/api/v1/auth/session/", signal);
}

export async function login(
  username: string,
  password: string,
  signal?: AbortSignal,
): Promise<SessionStateResponse> {
  const response = await unsafeAuthenticatedRequest("/api/v1/auth/login/", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ username, password }),
  }, signal);

  return parseJsonResponse<SessionStateResponse>(response);
}

export async function logout(signal?: AbortSignal): Promise<void> {
  const response = await unsafeAuthenticatedRequest("/api/v1/auth/logout/", {
    method: "POST",
  }, signal);
  if (!response.ok) {
    const parsed = await parseErrorResponse(response);
    throw new ApiError(parsed.message, response.status, parsed.errors);
  }
}

export async function checkAuth(signal?: AbortSignal): Promise<SessionStateResponse> {
  return getSession(signal);
}

export function getHahitantsoaVenues(signal?: AbortSignal): Promise<HahitantsoaVenue[]> {
  return getAuthenticatedJson("/api/v1/hahitantsoa/venues/", signal);
}

export function createHahitantsoaVenue(
  payload: Partial<HahitantsoaVenue>,
  signal?: AbortSignal,
): Promise<HahitantsoaVenue> {
  return postAuthenticatedJson("/api/v1/hahitantsoa/venues/", payload, signal);
}

export function updateHahitantsoaVenue(
  id: string,
  payload: Partial<HahitantsoaVenue>,
  signal?: AbortSignal,
): Promise<HahitantsoaVenue> {
  return patchAuthenticatedJson(`/api/v1/hahitantsoa/venues/${id}/`, payload, signal);
}

export function getHahitantsoaServices(
  optionsOrSignal?: { category?: string; active?: boolean; signal?: AbortSignal } | AbortSignal,
): Promise<HahitantsoaService[]> {
  let signal: AbortSignal | undefined;
  const params = new URLSearchParams();

  if (optionsOrSignal instanceof AbortSignal) {
    signal = optionsOrSignal;
  } else if (optionsOrSignal) {
    signal = optionsOrSignal.signal;
    if (optionsOrSignal.category) {
      params.set("category", optionsOrSignal.category);
    }
    if (optionsOrSignal.active !== undefined) {
      params.set("active", String(optionsOrSignal.active));
    }
  }

  const query = params.toString();
  const url = query ? `/api/v1/hahitantsoa/services/?${query}` : "/api/v1/hahitantsoa/services/";
  return getAuthenticatedJson(url, signal);
}

export function createHahitantsoaService(
  payload: Partial<HahitantsoaService>,
  signal?: AbortSignal,
): Promise<HahitantsoaService> {
  return postAuthenticatedJson("/api/v1/hahitantsoa/services/", payload, signal);
}

export function updateHahitantsoaService(
  id: string,
  payload: Partial<HahitantsoaService>,
  signal?: AbortSignal,
): Promise<HahitantsoaService> {
  return patchAuthenticatedJson(`/api/v1/hahitantsoa/services/${id}/`, payload, signal);
}

export function deleteHahitantsoaService(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  return deleteAuthenticated(`/api/v1/hahitantsoa/services/${id}/`, signal);
}


// ---- Notifications ----

import type { BugReport, BugReportCreatePayload, SystemNotification } from "./types";

export function getNotifications(
  unreadOnly?: boolean,
  signal?: AbortSignal,
): Promise<SystemNotification[]> {
  const query = unreadOnly ? "?unread_only=true" : "";
  return getAuthenticatedJson(`/api/v1/notifications/${query}`, signal);
}

export function markNotificationRead(
  id: string,
  isRead: boolean,
  signal?: AbortSignal,
): Promise<SystemNotification> {
  return patchAuthenticatedJson(`/api/v1/notifications/${id}/read/`, { is_read: isRead }, signal);
}

export function markAllNotificationsRead(
  signal?: AbortSignal,
): Promise<{ marked_read: number }> {
  return postAuthenticatedJson("/api/v1/notifications/mark-all-read/", {}, signal);
}

export function getBugReports(signal?: AbortSignal): Promise<BugReport[]> {
  return getAuthenticatedJson("/api/v1/notifications/bug-reports/", signal);
}

export function createBugReport(
  payload: BugReportCreatePayload,
  signal?: AbortSignal,
): Promise<BugReport> {
  return postAuthenticatedJson("/api/v1/notifications/bug-reports/", payload, signal);
}

export function updateBugReportStatus(
  id: string,
  status: BugReport["status"],
  signal?: AbortSignal,
): Promise<BugReport> {
  return patchAuthenticatedJson(`/api/v1/notifications/bug-reports/${id}/status/`, { status }, signal);
}

export function getPaymentReminderDispatch(
  id: string,
  signal?: AbortSignal,
): Promise<PaymentReminderDispatch> {
  return getAuthenticatedJson(`/api/v1/notifications/payment-reminders/${encodeURIComponent(id)}/`, signal);
}

// ---- Import Excel ----

import type { ImportJob } from "./types";

export async function uploadImportFile(
  file: File,
  targetModel: string = "inventory_item",
  signal?: AbortSignal,
): Promise<ImportJob> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("target_model", targetModel);

  const csrfToken = getCsrfToken();
  const response = await fetch("/api/v1/import/", {
    method: "POST",
    credentials: "include",
    headers: {
      "X-CSRFToken": csrfToken,
    },
    body: formData,
    signal,
  });

  return parseJsonResponse<ImportJob>(response);
}

export function getImportJobs(
  signal?: AbortSignal,
): Promise<ImportJob[]> {
  return getAuthenticatedJson("/api/v1/import/", signal);
}

export function updateImportMapping(
  id: string,
  columnMapping: Record<string, string>,
  signal?: AbortSignal,
): Promise<ImportJob> {
  return patchAuthenticatedJson(`/api/v1/import/${id}/mapping/`, { column_mapping: columnMapping }, signal);
}

export function validateImport(
  id: string,
  signal?: AbortSignal,
): Promise<ImportJob> {
  return postAuthenticatedJson(`/api/v1/import/${id}/validate/`, {}, signal);
}

// ---- Blacklist (/api/v1/blacklist/) ----

export type BlacklistedIntervenant = {
  id: string;
  name: string;
  note: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
};

export function getBlacklistedIntervenants(
  signal?: AbortSignal,
): Promise<BlacklistedIntervenant[]> {
  return getAuthenticatedJson("/api/v1/blacklist/", signal);
}

export function createBlacklistedIntervenant(
  payload: { name: string; note?: string },
  signal?: AbortSignal,
): Promise<BlacklistedIntervenant> {
  return postAuthenticatedJson("/api/v1/blacklist/", payload, signal);
}

export function updateBlacklistedIntervenant(
  id: string,
  payload: Partial<{ name: string; note: string; is_active: boolean }>,
  signal?: AbortSignal,
): Promise<BlacklistedIntervenant> {
  return patchAuthenticatedJson(`/api/v1/blacklist/${id}/`, payload, signal);
}

export function deleteBlacklistedIntervenant(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  return unsafeAuthenticatedRequest(`/api/v1/blacklist/${id}/`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  }, signal).then(() => undefined);
}

// ---- Material Packages (/api/v1/material-packages/) ----

export function getMaterialPackages(
  signal?: AbortSignal,
  params?: { include_inactive?: boolean; is_active?: boolean },
): Promise<MaterialPackage[]> {
  const query = new URLSearchParams();
  if (params?.include_inactive !== undefined) {
    query.set("include_inactive", String(params.include_inactive));
  }
  if (params?.is_active !== undefined) {
    query.set("is_active", String(params.is_active));
  }
  const queryString = query.toString() ? `?${query.toString()}` : "";
  return getAuthenticatedJson(`/api/v1/material-packages/${queryString}`, signal);
}

export function getMaterialPackage(
  id: string,
  signal?: AbortSignal,
): Promise<MaterialPackage> {
  return getAuthenticatedJson(`/api/v1/material-packages/${id}/`, signal);
}

export function createMaterialPackage(
  payload: MaterialPackageCreatePayload,
  signal?: AbortSignal,
): Promise<MaterialPackage> {
  return postAuthenticatedJson("/api/v1/material-packages/", payload, signal);
}

export function updateMaterialPackage(
  id: string,
  payload: MaterialPackageUpdatePayload,
  signal?: AbortSignal,
): Promise<MaterialPackage> {
  return patchAuthenticatedJson(`/api/v1/material-packages/${id}/`, payload, signal);
}

export function deleteMaterialPackage(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  return unsafeAuthenticatedRequest(`/api/v1/material-packages/${id}/`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  }, signal).then(() => undefined);
}

// ---- HR & Payroll (/api/v1/hr/) ----

import type {
  Employee,
  EmployeeCreatePayload,
  PaySlip,
  PaySlipCreatePayload,
  AdvanceRequest,
  AdvanceRequestCreatePayload,
  LeaveRequest,
  LeaveRequestCreatePayload,
  PayrollRuleSet,
  PayrollRuleSetCreatePayload,
} from "./types";

export function getPayrollRuleSets(signal?: AbortSignal): Promise<PayrollRuleSet[]> {
  return getAuthenticatedJson("/api/v1/hr/rule-sets/", signal);
}

export function getCurrentPayrollRuleSet(
  effectiveOn?: string,
  signal?: AbortSignal,
): Promise<PayrollRuleSet> {
  const query = effectiveOn ? `?effective_on=${encodeURIComponent(effectiveOn)}` : "";
  return getAuthenticatedJson(`/api/v1/hr/rule-sets/current/${query}`, signal);
}

export function createPayrollRuleSet(
  payload: PayrollRuleSetCreatePayload,
  signal?: AbortSignal,
): Promise<PayrollRuleSet> {
  return postAuthenticatedJson("/api/v1/hr/rule-sets/", payload, signal);
}

export function updatePayrollRuleSet(
  id: string,
  payload: Partial<PayrollRuleSetCreatePayload>,
  signal?: AbortSignal,
): Promise<PayrollRuleSet> {
  return patchAuthenticatedJson(`/api/v1/hr/rule-sets/${id}/`, payload, signal);
}

export function submitPayrollRuleSet(id: string, signal?: AbortSignal): Promise<PayrollRuleSet> {
  return postAuthenticatedJson(`/api/v1/hr/rule-sets/${id}/submit/`, {}, signal);
}

export function activatePayrollRuleSet(id: string, signal?: AbortSignal): Promise<PayrollRuleSet> {
  return postAuthenticatedJson(`/api/v1/hr/rule-sets/${id}/activate/`, {}, signal);
}

export function archivePayrollRuleSet(id: string, signal?: AbortSignal): Promise<PayrollRuleSet> {
  return postAuthenticatedJson(`/api/v1/hr/rule-sets/${id}/archive/`, {}, signal);
}

export function duplicatePayrollRuleSet(id: string, signal?: AbortSignal): Promise<PayrollRuleSet> {
  return postAuthenticatedJson(`/api/v1/hr/rule-sets/${id}/duplicate/`, {}, signal);
}

export function confirmPayrollRuleSetFields(
  id: string,
  fields: Record<string, Record<string, string>>,
  signal?: AbortSignal,
): Promise<PayrollRuleSet> {
  return postAuthenticatedJson(`/api/v1/hr/rule-sets/${id}/confirm-fields/`, { fields }, signal);
}

export function previewPayrollRuleSet(
  id: string,
  gross_salary: string,
  signal?: AbortSignal,
): Promise<{ simulation_only: boolean; gross_salary: string; employee_cnaps: string; employee_ostie: string; employer_fmfp: string; irsa: string; net_before_other_deductions: string }> {
  return postAuthenticatedJson(`/api/v1/hr/rule-sets/${id}/preview/`, { gross_salary }, signal);
}

export function normalizeEmployee(raw: any): Employee {
  return {
    ...raw,
    salary: raw.salary != null ? Number(raw.salary) || 0 : undefined,
  };
}

export function normalizePaySlip(raw: any): PaySlip {
  return {
    ...raw,
    gross_salary: Number(raw.gross_salary) || 0,
    deductions: Number(raw.deductions) || 0,
    net_salary: Number(raw.net_salary) || 0,
  };
}

export function normalizeAdvanceRequest(raw: any): AdvanceRequest {
  return {
    ...raw,
    amount: Number(raw.amount) || 0,
  };
}

export async function getEmployees(
  params?: { status?: string; role?: string; assignment?: string },
  signal?: AbortSignal,
): Promise<Employee[]> {
  let url = "/api/v1/hr/employees/";
  if (params) {
    const qs = new URLSearchParams();
    if (params.status) qs.set("status", params.status);
    if (params.role) qs.set("role", params.role);
    if (params.assignment) qs.set("assignment", params.assignment);
    const qsStr = qs.toString();
    if (qsStr) url += `?${qsStr}`;
  }
  const data = await getAuthenticatedJson<Employee[]>(url, signal);
  return Array.isArray(data) ? data.map(normalizeEmployee) : [];
}

export async function getEmployee(
  id: string,
  signal?: AbortSignal,
): Promise<Employee> {
  const data = await getAuthenticatedJson<Employee>(`/api/v1/hr/employees/${id}/`, signal);
  return normalizeEmployee(data);
}

export function createEmployee(
  payload: EmployeeCreatePayload,
  signal?: AbortSignal,
): Promise<Employee> {
  return postAuthenticatedJson("/api/v1/hr/employees/", payload, signal);
}

export function updateEmployee(
  id: string,
  payload: Partial<EmployeeCreatePayload>,
  signal?: AbortSignal,
): Promise<Employee> {
  return patchAuthenticatedJson(`/api/v1/hr/employees/${id}/`, payload, signal);
}

export async function deleteEmployee(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  await unsafeAuthenticatedRequest(`/api/v1/hr/employees/${id}/`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  }, signal);
}

export async function getPaySlips(
  params?: { employee?: string; period?: string },
  signal?: AbortSignal,
): Promise<PaySlip[]> {
  let url = "/api/v1/hr/payslips/";
  if (params) {
    const qs = new URLSearchParams();
    if (params.employee) qs.set("employee", params.employee);
    if (params.period) qs.set("period", params.period);
    const qsStr = qs.toString();
    if (qsStr) url += `?${qsStr}`;
  }
  const data = await getAuthenticatedJson<PaySlip[]>(url, signal);
  return Array.isArray(data) ? data.map(normalizePaySlip) : [];
}

export function createPaySlip(
  payload: PaySlipCreatePayload,
  signal?: AbortSignal,
): Promise<PaySlip> {
  return postAuthenticatedJson("/api/v1/hr/payslips/", payload, signal);
}

export async function getAdvanceRequests(
  params?: { employee?: string; status?: string },
  signal?: AbortSignal,
): Promise<AdvanceRequest[]> {
  let url = "/api/v1/hr/advances/";
  if (params) {
    const qs = new URLSearchParams();
    if (params.employee) qs.set("employee", params.employee);
    if (params.status) qs.set("status", params.status);
    const qsStr = qs.toString();
    if (qsStr) url += `?${qsStr}`;
  }
  const data = await getAuthenticatedJson<AdvanceRequest[]>(url, signal);
  return Array.isArray(data) ? data.map(normalizeAdvanceRequest) : [];
}

export function createAdvanceRequest(
  payload: AdvanceRequestCreatePayload,
  signal?: AbortSignal,
): Promise<AdvanceRequest> {
  return postAuthenticatedJson("/api/v1/hr/advances/", payload, signal);
}

export function getLeaveRequests(
  params?: { employee?: string; status?: string },
  signal?: AbortSignal,
): Promise<LeaveRequest[]> {
  let url = "/api/v1/hr/leaves/";
  if (params) {
    const qs = new URLSearchParams();
    if (params.employee) qs.set("employee", params.employee);
    if (params.status) qs.set("status", params.status);
    const qsStr = qs.toString();
    if (qsStr) url += `?${qsStr}`;
  }
  return getAuthenticatedJson(url, signal);
}

export function createLeaveRequest(
  payload: LeaveRequestCreatePayload,
  signal?: AbortSignal,
): Promise<LeaveRequest> {
  return postAuthenticatedJson("/api/v1/hr/leaves/", payload, signal);
}

// ---- Procurement (/api/v1/procurement/) ----

import type {
  PurchaseOrder,
  PurchaseOrderCreatePayload,
  QuickExpense,
  QuickExpenseCreatePayload,
} from "./types";

export function getPurchaseOrders(
  params?: { status?: string },
  signal?: AbortSignal,
): Promise<PurchaseOrder[]> {
  let url = "/api/v1/procurement/purchase-orders/";
  if (params?.status) {
    url += `?status=${encodeURIComponent(params.status)}`;
  }
  return getAuthenticatedJson(url, signal);
}

export function getPurchaseOrder(
  id: string,
  signal?: AbortSignal,
): Promise<PurchaseOrder> {
  return getAuthenticatedJson(`/api/v1/procurement/purchase-orders/${id}/`, signal);
}

export function createPurchaseOrder(
  payload: PurchaseOrderCreatePayload,
  signal?: AbortSignal,
): Promise<PurchaseOrder> {
  return postAuthenticatedJson("/api/v1/procurement/purchase-orders/", payload, signal);
}

export function updatePurchaseOrder(
  id: string,
  payload: Partial<PurchaseOrderCreatePayload>,
  signal?: AbortSignal,
): Promise<PurchaseOrder> {
  return patchAuthenticatedJson(`/api/v1/procurement/purchase-orders/${id}/`, payload, signal);
}

export async function deletePurchaseOrder(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  await unsafeAuthenticatedRequest(`/api/v1/procurement/purchase-orders/${id}/`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  }, signal);
}

export function getExpenses(
  params?: { category?: string },
  signal?: AbortSignal,
): Promise<QuickExpense[]> {
  let url = "/api/v1/procurement/expenses/";
  if (params?.category) {
    url += `?category=${encodeURIComponent(params.category)}`;
  }
  return getAuthenticatedJson(url, signal);
}

export function getExpense(
  id: string,
  signal?: AbortSignal,
): Promise<QuickExpense> {
  return getAuthenticatedJson(`/api/v1/procurement/expenses/${id}/`, signal);
}

export function createExpense(
  payload: QuickExpenseCreatePayload,
  signal?: AbortSignal,
): Promise<QuickExpense> {
  return postAuthenticatedJson("/api/v1/procurement/expenses/", payload, signal);
}

export async function deleteExpense(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  await unsafeAuthenticatedRequest(`/api/v1/procurement/expenses/${id}/`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  }, signal);
}

export function getBankProfiles(
  businessScope?: 'titan' | 'hahitantsoa',
  signal?: AbortSignal,
): Promise<BankProfile[]> {
  const query = businessScope ? `?business_scope=${encodeURIComponent(businessScope)}` : '';
  return getAuthenticatedJson(`/api/v1/finance/banks/${query}`, signal);
}

export function createBankProfile(
  payload: BankProfileCreatePayload,
  signal?: AbortSignal,
): Promise<BankProfile> {
  return postAuthenticatedJson('/api/v1/finance/banks/', payload, signal);
}

export function updateBankProfile(
  id: string,
  payload: BankProfileUpdatePayload,
  signal?: AbortSignal,
): Promise<BankProfile> {
  return patchAuthenticatedJson(`/api/v1/finance/banks/${id}/`, payload, signal);
}

export function updateReservationDraftPublicReference(
  draftId: string,
  publicReference: string,
  signal?: AbortSignal,
): Promise<ReservationDraft> {
  return postAuthenticatedJson(
    `/api/v1/reservations/drafts/${draftId}/update-reference/`,
    { public_reference: publicReference },
    signal,
  );
}

export function updateHahitantsoaEventDraftPublicReference(
  draftId: string,
  publicReference: string,
  signal?: AbortSignal,
): Promise<HahitantsoaEventDraft> {
  return postAuthenticatedJson(
    `/api/v1/hahitantsoa/event-drafts/${draftId}/update-reference/`,
    { public_reference: publicReference },
    signal,
  );
}

export function getNumberingSequences(
  brand?: NumberingSequenceBrand | string,
  year?: number,
  sequenceType?: NumberingSequenceType | string,
  signal?: AbortSignal,
): Promise<NumberingSequence[]> {
  const params = new URLSearchParams();
  if (brand) params.set("brand", brand);
  if (year) params.set("year", String(year));
  if (sequenceType) params.set("sequence_type", sequenceType);
  const query = params.toString() ? `?${params.toString()}` : "";
  return getAuthenticatedJson(`/api/v1/numbering/sequences/${query}`, signal);
}

export function configureNumberingSequence(
  payload: NumberingSequenceConfigurePayload,
  signal?: AbortSignal,
): Promise<NumberingSequence> {
  return postAuthenticatedJson("/api/v1/numbering/sequences/", payload, signal);
}

export function previewNextPublicReference(
  brand: string,
  year?: number,
  sequenceType?: string,
  signal?: AbortSignal,
): Promise<NumberingSequencePreviewResponse> {
  const params = new URLSearchParams();
  params.set("brand", brand);
  if (year) params.set("year", String(year));
  if (sequenceType) params.set("sequence_type", sequenceType);
  return getAuthenticatedJson(`/api/v1/numbering/sequences/preview-next/?${params.toString()}`, signal);
}

// Private recovery records never allocate a commercial reference.
export interface WizardFile {
  id: string; client_file_key: string; category: string; label: string;
  original_name: string; content_type: string; size_bytes: number; download_url: string;
}
export interface WizardSession {
  id: string; client_key: string; version: number; domain: "titan" | "hahitantsoa" | null;
  step: number; status: "active" | "completed"; updated_at: string;
  state: Record<string, unknown>; files: WizardFile[];
  customer_id?: string | null; reservation_draft_id?: string | null; hahitantsoa_event_draft_id?: string | null;
}
export type WizardSessionMetadata = Omit<WizardSession, "state" | "files">;
export interface WizardWrite {
  domain?: "titan" | "hahitantsoa" | null; step?: number; state?: Record<string, unknown>;
  status?: "active" | "completed"; customer_id?: string | null;
  reservation_draft_id?: string | null; hahitantsoa_event_draft_id?: string | null;
}
const wizardSessionsUrl = "/api/v1/reservations/wizard-sessions/";
export function getWizardSessions(): Promise<WizardSessionMetadata[]> { return getAuthenticatedJson(wizardSessionsUrl, AbortSignal.timeout(10_000)); }
export function getWizardSession(id: string): Promise<WizardSession> { return getAuthenticatedJson(`${wizardSessionsUrl}${id}/`, AbortSignal.timeout(10_000)); }
export function createWizardSession(clientKey: string, value: WizardWrite): Promise<WizardSession> {
  return postAuthenticatedJson(wizardSessionsUrl, { ...value, client_key: clientKey }, AbortSignal.timeout(10_000));
}
export async function updateWizardSession(id: string, version: number, value: WizardWrite): Promise<WizardSession> {
  return parseJsonResponse(await unsafeAuthenticatedRequest(`${wizardSessionsUrl}${id}/`, {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...value, expected_version: version }),
  }, AbortSignal.timeout(10_000)));
}
export function uploadWizardFile(id: string, version: number, key: string, file: File, category: string, label: string): Promise<{ file: WizardFile; version: number }> {
  const body = new FormData();
  body.append("expected_version", String(version)); body.append("client_file_key", key);
  body.append("file", file); body.append("category", category); body.append("label", label);
  return postAuthenticatedMultipart(`${wizardSessionsUrl}${id}/files/`, body, AbortSignal.timeout(10_000));
}
export async function deleteWizardFile(id: string, version: number, fileId: string): Promise<{ version: number }> {
  return parseJsonResponse(await unsafeAuthenticatedRequest(`${wizardSessionsUrl}${id}/files/${fileId}/`, {
    method: "DELETE", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ expected_version: version }),
  }, AbortSignal.timeout(10_000)));
}
export async function downloadWizardFile(sessionId: string, file: WizardFile): Promise<File> {
  const response = await fetch(`${wizardSessionsUrl}${sessionId}/files/${file.id}/download/`, { credentials: "include", cache: "no-store", signal: AbortSignal.timeout(10_000) });
  if (!response.ok) { const error = await parseErrorResponse(response); requestSessionRevalidation(response.status); throw new ApiError(error.message, response.status); }
  return new File([await response.arrayBuffer()], file.original_name, { type: file.content_type });
}

export type WizardDraftPayload = ReservationDraftCreatePayload | HahitantsoaEventDraftCreatePayload;
export interface WizardDraftResult {
  draft: ReservationDraft | HahitantsoaEventDraft;
  version: number;
  proforma_id: string | null;
}
export function createWizardDraft(id: string, version: number, domain: "titan" | "hahitantsoa", payload: WizardDraftPayload, validity: number): Promise<WizardDraftResult> {
  return postAuthenticatedJson(`${wizardSessionsUrl}${id}/draft/`, { expected_version: version, domain, payload, proforma_validity_days: validity }, AbortSignal.timeout(10_000));
}
export function promoteWizardFile(id: string, version: number, fileId: string, target: "customer" | "draft"): Promise<{ attachment: UploadedAttachment; version: number }> {
  return postAuthenticatedJson(`${wizardSessionsUrl}${id}/files/${fileId}/promote/`, { expected_version: version, target }, AbortSignal.timeout(10_000));
}
export function createWizardDischarge(id: string, version: number, payload: DocumentInstanceCreatePayload): Promise<{ document: DocumentInstance; version: number }> {
  return postAuthenticatedJson(`${wizardSessionsUrl}${id}/discharge/`, { expected_version: version, payload }, AbortSignal.timeout(10_000));
}
export function prepareWizardProforma(id: string, version: number, validity: number, options?: { proforma_id?: string; revision_key?: string }): Promise<{ document: DocumentInstance; version: number }> {
  return postAuthenticatedJson(`${wizardSessionsUrl}${id}/proforma/`, { expected_version: version, proforma_validity_days: validity, ...options }, AbortSignal.timeout(10_000));
}

export type ContractScanTarget = {
  can_request_initial_replacement?: boolean;
  proposal_id: string;
  revision: number;
  document_reference: string;
};

export type ContractScanComparison = {
  proposal_id: string;
  revision: number;
  proposal_sha256: string;
  unsigned_document_id: string;
  unsigned_pdf_sha256: string;
  attachment_id: string;
  scan_sha256: string;
  scan_size_bytes: number;
  can_review: boolean;
  review_id: string | null;
  review_status: "pending" | "approved" | "rejected";
  can_apply_initial: boolean;
  can_apply_amendment: boolean;
  application_receipt_id: string | null;
  // Backend role-gated projection. Validate the wire shape before display.
  financial_projection?: unknown;
};

export type ContractScanScope = "titan" | "hahitantsoa";

function contractScanPath(scope: ContractScanScope, dossierId: string) {
  return `/api/v1/documents/contract-scans/${scope}/${encodeURIComponent(dossierId)}/`;
}

export function getContractScanTargets(scope: ContractScanScope, dossierId: string, signal?: AbortSignal) {
  return getAuthenticatedJson<ContractScanTarget[]>(`${contractScanPath(scope, dossierId)}targets/`, signal);
}

function contractScanReviewPath(scope: ContractScanScope, dossierId: string, proposalId: string, attachmentId: string) {
  return `${contractScanPath(scope, dossierId)}${encodeURIComponent(proposalId)}/${encodeURIComponent(attachmentId)}/`;
}

export function getContractScanComparison(scope: ContractScanScope, dossierId: string, proposalId: string, attachmentId: string, signal?: AbortSignal) {
  return getAuthenticatedJson<ContractScanComparison>(contractScanReviewPath(scope, dossierId, proposalId, attachmentId), signal);
}

export function submitContractScanReview(
  scope: ContractScanScope, dossierId: string, comparison: ContractScanComparison,
  decision: { approved: boolean; compared_all_pages: boolean; signer_identity_checked: boolean; review_note: string },
  signal?: AbortSignal,
) {
  return postAuthenticatedJson<ContractScanComparison>(
    contractScanReviewPath(scope, dossierId, comparison.proposal_id, comparison.attachment_id),
    { ...decision, expected_scan_sha256: comparison.scan_sha256, expected_proposal_sha256: comparison.proposal_sha256 },
    signal,
  );
}

export function applyInitialPaperContract(
  scope: ContractScanScope, dossierId: string, proposalId: string, reviewId: string, signal?: AbortSignal,
) {
  return postAuthenticatedJson<{ receipt_id: string; proposal_id: string; revision: number; status: "contract_applied" }>(
    `${contractScanPath(scope, dossierId)}${encodeURIComponent(proposalId)}/apply-initial/`,
    // The immutable review UUID is also the stable operation ID across retries and tabs.
    { review_id: reviewId, operation_id: reviewId },
    signal,
  );
}

export function applyPaperAmendment(
  scope: ContractScanScope, dossierId: string, proposalId: string, reviewId: string, signal?: AbortSignal,
) {
  return postAuthenticatedJson<{ receipt_id: string; proposal_id: string; revision: number; status: "contract_applied" }>(
    `${contractScanPath(scope, dossierId)}${encodeURIComponent(proposalId)}/apply-amendment/`,
    { review_id: reviewId, operation_id: reviewId }, signal,
  );
}

type InitialContractProposalSource =
  | { proforma_id?: string; document_id?: string }
  | { replace_proposal_id: string; replacement_reason: string; document_id?: string };

export function prepareInitialContractProposal(
  scope: ContractScanScope, dossierId: string, source: string | InitialContractProposalSource = {}, signal?: AbortSignal,
) {
  return postAuthenticatedJson<{ proposal_id: string; revision: number; proposal_sha256: string }>(
    `${contractScanPath(scope, dossierId)}prepare-initial/`, typeof source === "string" ? { document_id: source } : source, signal,
  );
}

// Store only an operation UUID and payload fingerprint, never commercial content.
// A tab-scoped pending operation survives reload and reauthentication in that tab.
const pendingAmendmentPreparations = new Map<string, Promise<{ proposal_id: string; revision: number; proposal_sha256: string }>>();

function canonicalAmendmentPayload(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalAmendmentPayload);
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0)
      .map(([key, child]) => [key, canonicalAmendmentPayload(child)]));
  }
  return value;
}

export async function prepareContractAmendment(
  scope: ContractScanScope, dossierId: string,
  candidate: ({ reason: string; notes: string; lines: { inventory_item_id: string; quantity: number; notes: string }[] }
    | { request_id: string }
    | { request: HahitantsoaEventDraftAmendmentRequestCreatePayload; lines: { inventory_item_id: string; quantity: number; notes: string }[] }) & { corrective?: boolean },
  signal?: AbortSignal,
) {
  const payload = JSON.stringify(canonicalAmendmentPayload(candidate));
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(payload));
  const fingerprint = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
  const session = await getSession(signal);
  if (!session.authenticated) throw new Error("Session expirée. Reconnectez-vous.");
  const storageKey = `erp:amendment-preparation:v1:${session.user.id}:${scope}:${dossierId}:${fingerprint}`;
  const inFlight = pendingAmendmentPreparations.get(storageKey);
  if (inFlight) return inFlight;
  const recoverOperation = () => {
    const id = localStorage.getItem(storageKey) ?? crypto.randomUUID();
    // Persist before sending so a reopened tab can recover a lost response.
    localStorage.setItem(storageKey, id);
    return id;
  };
  const pending = Promise.resolve().then(async () => {
    const operationId = navigator.locks
      ? await navigator.locks.request(storageKey, recoverOperation)
      : recoverOperation();
    const result = await postAuthenticatedJson<{ proposal_id: string; revision: number; proposal_sha256: string }>(
      `${contractScanPath(scope, dossierId)}prepare-amendment/`,
      { ...JSON.parse(payload), operation_id: operationId }, signal,
    );
    if (localStorage.getItem(storageKey) === operationId) localStorage.removeItem(storageKey);
    return result;
  }).finally(() => {
    pendingAmendmentPreparations.delete(storageKey);
  });
  pendingAmendmentPreparations.set(storageKey, pending);
  return pending;
}

export type ContractWorkflow = {
  amendment_mode: "legacy" | "versioned" | "blocked";
  initial_proposal_enabled: boolean;
  has_bound_contract: boolean;
  effective_revision: number | null;
};

export type CommercialLedgerEntry = {
  id: string;
  status: string;
  amount: string;
  document_id: string | null;
  application_id: string | null;
};

export type CommercialLedgerInvoice = CommercialLedgerEntry & {
  corrected_invoice_id: string | null;
  credit_notes: CommercialLedgerEntry[];
};

export type CommercialLedger = {
  requires_review: boolean;
  invoices: CommercialLedgerInvoice[];
};

export type CurrentContractFinance = {
  scope: ContractScanScope;
  dossier_id: string;
  application_id: string | null;
  revision: number | null;
  state: "available" | "unversioned" | "requires_review";
  effective_contract_total: string | null;
  commercial_received: string | null;
  executed_commercial_refunds: string | null;
  pending_billing_refunds: string | null;
  commercial_net: string | null;
  remaining_due: string | null;
  overpayment: string | null;
  caution_received: string | null;
  night_security_received: string | null;
  accounting_ledger?: CommercialLedger;
};

export function getCurrentContractFinance(scope: ContractScanScope, dossierId: string, signal?: AbortSignal) {
  return getAuthenticatedJson<CurrentContractFinance>(
    `/api/v1/billing/contract-finance/${scope}/${encodeURIComponent(dossierId)}/`, signal,
  );
}

export function getContractWorkflow(scope: ContractScanScope, dossierId: string, signal?: AbortSignal) {
  return getAuthenticatedJson<ContractWorkflow>(`${contractScanPath(scope, dossierId)}workflow/`, signal);
}

export type PreconfirmationScope = "titan" | "hahitantsoa";

export type PreconfirmationTitanSignRequest = {
  request_id: string;
  revision_id: string;
  document_sha256?: string;
  policy_sha256?: string;
  state: string;
  expires_at: string;
};

export type PreconfirmationIssuance = {
  id: string;
  document_id: string;
  document_reference: string;
  pdf_sha256: string;
  snapshot_sha256: string;
  pdf_size_bytes: number;
  valid_until: string | null;
  issued_at: string;
  titansign_request: PreconfirmationTitanSignRequest | null;
};

export type PreconfirmationApplication = {
  id: string;
  operation_id: string;
  provider: string;
  proof_id: string;
  signed_pdf_sha256: string;
  previous_contract_sha256: string;
  titansign_request_id: string | null;
  titansign_outbox_event_id: string | null;
  applied_at: string;
};

export type PreconfirmationProposal = {
  id: string;
  previous_document_id: string;
  reason: string;
  state: "active" | "issued" | "applied" | "abandoned" | "replaced";
  replacement_id: string | null;
  requested_lines: Record<string, number>;
  previous_terms?: { total_amount: string; required_deposit_amount: string };
  proposed_terms?: {
    total_amount?: string;
    required_deposit_amount?: string;
    lines?: { item_id: string; name: string; quantity: number; unit_price: string }[];
  };
  has_preview?: boolean;
  issuance?: PreconfirmationIssuance | null;
  application?: PreconfirmationApplication | null;
};

type PreconfirmationRevision = {
  eligible: boolean;
  titansign_enabled?: boolean;
  previous_document_id: string | null;
  lines: { item_id: string; name: string; quantity: number }[];
  proposals: PreconfirmationProposal[];
};

function preconfirmationUrl(scope: PreconfirmationScope, dossierId: string) {
  return `/api/v1/documents/preconfirmation/${scope}/${encodeURIComponent(dossierId)}/`;
}

export function getPreconfirmationRevision(
  scope: PreconfirmationScope, dossierId: string, signal?: AbortSignal,
) {
  return getAuthenticatedJson<PreconfirmationRevision>(preconfirmationUrl(scope, dossierId), signal);
}

export function createPreconfirmationProposal(
  scope: PreconfirmationScope,
  dossierId: string,
  payload: {
    operation_id: string;
    previous_document_id: string;
    reason: string;
    replaces_id?: string;
    lines: { item_id: string; quantity: number }[];
  },
) {
  return postAuthenticatedJson<PreconfirmationProposal>(preconfirmationUrl(scope, dossierId), payload);
}

export function abandonPreconfirmationProposal(
  scope: PreconfirmationScope, dossierId: string, proposalId: string, reason: string,
) {
  const url = `${preconfirmationUrl(scope, dossierId)}${encodeURIComponent(proposalId)}/abandon/`;
  return postAuthenticatedJson<PreconfirmationProposal>(url, { reason });
}

export function issuePreconfirmationProposal(
  scope: PreconfirmationScope, dossierId: string, proposalId: string,
) {
  const url = `${preconfirmationUrl(scope, dossierId)}${encodeURIComponent(proposalId)}/issue/`;
  return postAuthenticatedJson<PreconfirmationProposal>(url, {});
}

export function createPreconfirmationTitanSignRequest(
  scope: PreconfirmationScope, dossierId: string, proposalId: string,
) {
  const url = `${preconfirmationUrl(scope, dossierId)}${encodeURIComponent(proposalId)}/titansign-request/`;
  return postAuthenticatedJson<PreconfirmationTitanSignRequest>(url, {});
}

export function preconfirmationPreviewUrl(
  scope: PreconfirmationScope, dossierId: string, proposalId: string,
) {
  return `${preconfirmationUrl(scope, dossierId)}${encodeURIComponent(proposalId)}/preview.pdf`;
}

export function preconfirmationIssuedPdfUrl(
  scope: PreconfirmationScope, dossierId: string, proposalId: string,
) {
  return `${preconfirmationUrl(scope, dossierId)}${encodeURIComponent(proposalId)}/issued.pdf`;
}
