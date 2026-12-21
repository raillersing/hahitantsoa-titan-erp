export type InventoryItemKind = "material" | "article" | "material_pack";

export type InventoryItem = {
  id: string;
  name: string;
  kind: InventoryItemKind;
  description: string;
  code?: string;
  section?: string;
  unit?: string;
  purchase_price?: string | null;
  rental_price?: string | null;
  breakage_price?: string | null;
  reported_inventory_quantity?: number;
  reported_damaged_quantity?: number;
  low_stock_threshold?: number;
  image_url?: string;
  is_active?: boolean;
  is_deleted?: boolean;
  stock_summary?: {
    reported_inventory_quantity: number;
    reported_damaged_quantity: number;
    current_stock: number;
    available_stock: number;
    reserved_stock: number;
    out_stock: number;
    return_stock: number;
    damaged_lost_stock: number;
    healthy_stock?: number;
    historical_out_stock?: number;
    historical_return_stock?: number;
    availability_blocked?: boolean;
    reservation_basis?: "whole_reference" | "quantity";
    physical_status?: "inactive" | "out_of_stock" | "low" | "in_stock";
    low_stock_threshold?: number;
    as_of?: string;
    period_start_at?: string;
    period_end_at?: string;
    stock_anomalies?: string[];
  };
};

export type Customer = {
  id: string;
  public_reference?: string;
  display_name: string;
  lifecycle_status?: "prospect" | "client";
  party_type?: "individual" | "company";
  email: string;
  phone: string;
  contact_points?: CustomerContactPoint[];
  address: string;
  civilite?: string;
  birth_date?: string | null;
  birth_place?: string;
  id_type?: string;
  id_number?: string;
  id_issue_date?: string | null;
  id_issue_place?: string;
  id_duplicata_date?: string | null;
  id_duplicata_place?: string;
  nif?: string;
  stat?: string;
  rcs?: string;
  representative_name?: string;
  representative_role?: string;
  notes: string;
  is_active: boolean;
  prospect_request_type?: string;
  prospect_interest_domain?: string;
  prospect_requested_date?: string | null;
  prospect_budget?: string;
  prospect_next_follow_up?: string | null;
  prospect_status?: string;
  prospect_status_changed_at?: string | null;
  prospect_status_reason?: string;
  prospect_follow_up_owner?: string | null;
  created_at: string;
  updated_at: string;
  is_deleted: boolean;
  deleted_at: string | null;
  created_by: string | null;
  updated_by: string | null;
  reservation_count?: number;
  event_count?: number;
  current_dossier_count?: number;
  closed_dossier_count?: number;
  draft_dossier_count?: number;
  cancelled_dossier_count?: number;
  document_count?: number;
  last_activity_at?: string | null;
};

export type CustomerContactPoint = {
  id?: string;
  kind: "email" | "phone";
  value: string;
  label?: string;
  is_primary?: boolean;
};

export type CustomerCreatePayload = {
  idempotency_key?: string;
  display_name: string;
  lifecycle_status?: "prospect" | "client";
  party_type?: "individual" | "company";
  email?: string;
  phone?: string;
  contact_points?: CustomerContactPoint[];
  address?: string;
  civilite?: string;
  birth_date?: string | null;
  birth_place?: string;
  id_type?: string;
  id_number?: string;
  id_issue_date?: string | null;
  id_issue_place?: string;
  id_duplicata_date?: string | null;
  id_duplicata_place?: string;
  nif?: string;
  stat?: string;
  rcs?: string;
  representative_name?: string;
  representative_role?: string;
  notes?: string;
  is_active?: boolean;
  prospect_request_type?: string;
  prospect_interest_domain?: string;
  prospect_requested_date?: string | null;
  prospect_budget?: string;
  prospect_next_follow_up?: string | null;
};

export type CustomerUpdatePayload = {
  display_name?: string;
  email?: string;
  phone?: string;
  address?: string;
  civilite?: string;
  birth_date?: string | null;
  birth_place?: string;
  id_type?: string;
  id_number?: string;
  id_issue_date?: string | null;
  id_issue_place?: string;
  id_duplicata_date?: string | null;
  id_duplicata_place?: string;
  nif?: string;
  stat?: string;
  rcs?: string;
  representative_name?: string;
  representative_role?: string;
  notes?: string;
  is_active?: boolean;
};

export type DesiredDateBusinessScope = "titan" | "hahitantsoa";
export type DesiredDateInterestKind = "material" | "material_pack" | "local" | "service";
export type DesiredDateWaitlistStatus = "new" | "contacted" | "converted" | "lost" | "cancelled";
export type DesiredDateWaitlistTransition = "contact" | "convert" | "lose" | "cancel";

export type DesiredDateWaitlistEntry = {
  id: string;
  customer_id: string;
  business_scope: DesiredDateBusinessScope;
  preferred_dates: string[];
  flexible_start: string | null;
  flexible_end: string | null;
  interest_kind: DesiredDateInterestKind;
  quantity: number;
  responsible_id: string;
  status: DesiredDateWaitlistStatus;
  created_at: string;
  updated_at: string;
};

export type DesiredDateWaitlistCreatePayload = {
  business_scope: DesiredDateBusinessScope;
  preferred_dates?: string[];
  flexible_start?: string;
  flexible_end?: string;
  interest_kind: DesiredDateInterestKind;
  quantity: number;
  responsible_id: string;
};

export type VisitReason = "simple_visit" | "prospect" | "other";
export type VisitStatus = "scheduled" | "completed" | "cancelled";

export type VisitResponsible = {
  id: string;
  display_name: string;
};

export type VisitAppointment = {
  id: string;
  customer_id: string;
  customer_display_name: string;
  reason: VisitReason;
  scheduled_at: string;
  responsible_id: string;
  responsible_username: string;
  location: string;
  notes: string;
  status: VisitStatus;
  reminder_at: string | null;
  reminder_sent_at: string | null;
  completed_at: string | null;
  cancelled_at: string | null;
  created_at: string;
  updated_at: string;
};

export type VisitAppointmentPayload = {
  customer_id: string;
  reason: VisitReason;
  scheduled_at: string;
  responsible_id: string;
  location?: string;
  notes?: string;
  reminder_at?: string | null;
};

export type VisitAppointmentQueryParams = {
  customer_id?: string;
  responsible_id?: string;
  status?: VisitStatus;
  scheduled_after?: string;
  scheduled_before?: string;
};

export type HahitantsoaDiscoveryConcept =
  | "event"
  | "venue"
  | "local"
  | "room"
  | "hall"
  | "material"
  | "article"
  | "furniture"
  | "service";

export type HahitantsoaDiscoveryItem = {
  concept: HahitantsoaDiscoveryConcept;
  label: string;
};

export type HahitantsoaDiscoveryResponse = {
  items: HahitantsoaDiscoveryItem[];
  count: number;
};

export type ReservationAvailabilitySummary = {
  start_at: string;
  end_at: string;
  available_item_count: number;
  available_preview_count: number;
  available_item_kinds: InventoryItemKind[];
};

export type ReservationAvailableItemPreview = {
  inventory_item_id: string;
  inventory_item_name: string;
  inventory_item_kind: InventoryItemKind;
  start_at: string;
  end_at: string;
  status: "available";
  available_quantity?: number;
};

export type ReservationItemAvailabilityStatus =
  | "available"
  | "unavailable"
  | "invalid";

export type ReservationItemAvailabilityPreview = {
  inventory_item_id: string;
  inventory_item_name: string;
  inventory_item_kind: InventoryItemKind;
  start_at: string;
  end_at: string;
  status: ReservationItemAvailabilityStatus;
  conflict_count: number;
  available_quantity?: number;
};

export type ReservationDraftLineInput = {
  inventory_item_id: string;
  quantity: number;
  notes?: string;
};

export type DossierPackageSelectionInput = {
  package_id: string;
  quantity: number;
};

export type DossierPackageSelection = {
  package_id: string;
  package_name: string;
  quantity: number;
  unit_price: string;
  line_total: string;
  composition: { inventory_item: string; quantity: number }[];
};

export type ReservationDraftCreatePayload = {
  customer_id: string;
  public_reference?: string;
  start_at: string;
  end_at: string;
  notes?: string;
  delivery_fee?: number;
  discount_amount?: number;
  discount_reason?: string;
  lines: ReservationDraftLineInput[];
  package_selections?: DossierPackageSelectionInput[];
};

export type ReservationDraftUpdatePayload = {
  customer_id?: string;
  public_reference?: string;
  start_at?: string;
  end_at?: string;
  notes?: string;
  delivery_fee?: number;
  discount_amount?: number;
  discount_reason?: string;
  lines?: ReservationDraftLineInput[];
  package_selections?: DossierPackageSelectionInput[];
};

export type ReservationDraftLine = {
  id: string;
  inventory_item_id: string;
  inventory_item_name: string;
  inventory_item_kind: InventoryItemKind;
  quantity: number;
  unit_rental_price?: string;
  notes: string;
};

export type DossierCommercialStatus = "draft" | "proforma_requested" | "proforma_issued" | "proforma_expired" | "contract_issued" | "contract_expired" | "contract_signed" | "confirmation_pending" | "confirmation_incomplete" | "confirmed" | "cancelled" | "archived";

export type ReservationDraft = {
  commercial_status?: DossierCommercialStatus;
  proforma_requested_at?: string | null;
  id: string;
  public_reference: string;
  status: "draft" | "confirmed" | "cancelled";
  customer_id: string;
  customer_display_name: string;
  start_at: string;
  end_at: string;
  notes: string;
  subtotal_amount?: string;
  delivery_fee?: string;
  discount_amount?: string;
  discount_reason?: string;
  total_amount?: string;
  required_deposit_amount?: string;
  contract_signed_at: string | null;
  contract_signed_by_id: string | null;
  required_deposit_received_at: string | null;
  required_deposit_received_by_id: string | null;
  confirmed_at: string | null;
  confirmed_by_id: string | null;
  cancelled_at: string | null;
  cancelled_by_id: string | null;
  lines: ReservationDraftLine[];
  package_selections?: DossierPackageSelection[];
  created_at: string;
  updated_at: string;
  created_by_id?: string | null;
  created_by_username?: string | null;
  created_by_display_name?: string | null;
};

export type ReservationDraftAmendment = {
  id: string;
  reservation_draft: string;
  reason: string;
  notes: string;
  document_instance_id: string | null;
  created_at: string;
  created_by: string | null;
};

export type ReservationDraftAmendmentCreatePayload = {
  reason: string;
  notes?: string;
  changed_lines?: Array<{
    inventory_item_id: string;
    quantity: number;
    notes?: string;
  }>;
};

export type ReservationDraftMutationResult = {
  status: ReservationDraft["status"];
  public_reference: string;
  reservation_draft: ReservationDraft;
};

export type ReservationDraftConfirmResult = ReservationDraftMutationResult & {
  blocked_item_count: number;
};

export type HahitantsoaEventDraftLineInput = {
  inventory_item_id: string;
  quantity: number;
  notes?: string;
};

export type BareRentalCompositionItem = { label: string; quantity: number };

export type HahitantsoaEventDraftCreatePayload = {
  bare_rental_composition?: BareRentalCompositionItem[];
  customer_id: string;
  public_reference?: string;
  event_name: string;
  event_type?: HahitantsoaEventType;
  rental_type?: "bare" | "logistics";
  duration_option?: HahitantsoaDurationOption;
  guest_count?: number;
  space_rental_amount?: number;
  required_deposit_amount?: number;
  venue_name?: string;
  location_details?: string;
  service_notes?: string;
  start_at: string;
  end_at: string;
  notes?: string;
  lines: HahitantsoaEventDraftLineInput[];
  package_selections?: DossierPackageSelectionInput[];
};

export type HahitantsoaCommercialTerms = {
  bare_rental_composition?: BareRentalCompositionItem[];
  base_space_rental_amount: string;
  included_guest_count: number;
  excess_guest_amount: string;
  bare_deposit_amount: string;
  logistics_deposit_amount: string;
  contract_validity_days: number;
  night_option_1_amount: string;
  night_option_2_amount: string;
  night_security_amount: string;
  caution_amount: string;
  updated_at: string;
};

export type HahitantsoaCommercialTermsUpdatePayload = Omit<
  HahitantsoaCommercialTerms,
  "updated_at"
>;

export type HahitantsoaPaymentSchedule = {
  space_rental_amount: string;
  logistics_amount: string;
  total_amount: string;
  deposit_amount: string;
  remaining_after_deposit: string;
  first_installment_amount: string;
  second_installment_amount: string;
  first_installment_due_on: string;
  second_installment_due_on: string;
  night_security_amount?: string;
};

export type HahitantsoaEventDraftUpdatePayload = {
  bare_rental_composition?: BareRentalCompositionItem[];
  customer_id?: string;
  public_reference?: string;
  event_name?: string;
  event_type?: HahitantsoaEventType;
  rental_type?: "bare" | "logistics";
  duration_option?: HahitantsoaDurationOption;
  guest_count?: number;
  space_rental_amount?: number;
  required_deposit_amount?: number;
  venue_name?: string;
  location_details?: string;
  service_notes?: string;
  start_at?: string;
  end_at?: string;
  notes?: string;
  lines?: HahitantsoaEventDraftLineInput[];
  package_selections?: DossierPackageSelectionInput[];
};

export type HahitantsoaEventDraftLine = {
  id: string;
  inventory_item_id: string;
  inventory_item_name: string;
  inventory_item_kind: InventoryItemKind;
  quantity: number;
  unit_rental_price?: string | null;
  total_price?: string | null;
  notes: string;
};

export type HahitantsoaEventDraft = {
  prerequisite_status?: HahitantsoaEventDraftPrerequisiteStatus;
  commercial_status?: DossierCommercialStatus;
  proforma_requested_at?: string | null;
  contract_signed_at?: string | null;
  confirmed_at?: string | null;
  bare_rental_composition?: BareRentalCompositionItem[];
  id: string;
  public_reference: string;
  status: "draft" | "confirmed" | "cancelled" | "archived";
  cancellation_reason?: string;
  cancelled_at?: string | null;
  cancelled_by?: string | null;
  customer_id: string;
  customer_display_name: string;
  event_name: string;
  event_type?: HahitantsoaEventType;
  rental_type?: "bare" | "logistics";
  duration_option?: HahitantsoaDurationOption;
  guest_count?: number;
  space_rental_amount?: string;
  total_amount?: string | null;
  required_deposit_amount?: string;
  payment_schedule?: HahitantsoaPaymentSchedule;
  night_security_amount?: string;
  venue_name: string;
  location_details: string;
  service_notes: string;
  start_at: string;
  end_at: string;
  notes: string;
  lines: HahitantsoaEventDraftLine[];
  package_selections?: DossierPackageSelection[];
  created_at: string;
  updated_at: string;
  created_by_id?: string | null;
  created_by_username?: string | null;
  created_by_display_name?: string | null;
};

export type HahitantsoaEventType =
  | "wedding"
  | "engagement"
  | "civil_wedding"
  | "baptism"
  | "birthday"
  | "reception"
  | "seminar"
  | "corporate"
  | "conference"
  | "workshop"
  | "family"
  | "other";

export type HahitantsoaDurationOption = "day" | "night_1" | "night_2";

export type HahitantsoaEventDraftAvailabilityLinePreview = {
  event_draft_line_id: string;
  quantity: number;
  inventory_item_id: string;
  inventory_item_name: string;
  inventory_item_kind: InventoryItemKind;
  status: "available" | "unavailable";
  conflict_count: number;
};

export type HahitantsoaEventDraftAvailabilityPreview = {
  event_draft_id: string;
  public_reference: string;
  start_at: string;
  end_at: string;
  line_count: number;
  available_line_count: number;
  unavailable_line_count: number;
  lines: HahitantsoaEventDraftAvailabilityLinePreview[];
};

export type HahitantsoaEventDraftConfirmationPreflight = {
  event_draft_id: string;
  public_reference: string;
  status: string;
  can_confirm: boolean;
  blockers: string[];
  active_line_count: number;
  unavailable_line_count: number;
  prerequisite_status: HahitantsoaEventDraftPrerequisiteStatus;
};

export type HahitantsoaEventDraftPrerequisiteStatusItem = {
  status: string;
  label: string;
  truth_present: boolean;
  marker_present: boolean;
  source_id: string | null;
  recorded_at: string | null;
};

export type HahitantsoaEventDraftPrerequisiteStatus = {
  contract: HahitantsoaEventDraftPrerequisiteStatusItem;
  deposit: HahitantsoaEventDraftPrerequisiteStatusItem;
  ready_for_confirmation: boolean;
};

export type HahitantsoaEventDraftAmendmentPreflight = {
  event_draft_id: string;
  public_reference: string;
  status: string;
  can_amend: boolean;
  blockers: string[];
  active_line_count: number;
};

export type HahitantsoaEventDraftConfirmationResult = {
  status: string;
  public_reference: string;
  blocked_item_count: number;
  event_draft: HahitantsoaEventDraft;
};

export type HahitantsoaEventDraftAmendmentRequestLine = {
  id: string;
  inventory_item_id: string;
  inventory_item_name: string;
  inventory_item_kind: InventoryItemKind;
  quantity: number;
  notes: string;
};

export type HahitantsoaEventDraftAmendmentRequest = {
  id: string;
  event_draft_id: string;
  status: "draft" | "applied";
  reason: string;
  notes: string;
  changed_start_at: string | null;
  changed_end_at: string | null;
  changed_event_name: string;
  changed_event_type: string;
  changed_rental_type?: string;
  changed_duration_option?: HahitantsoaDurationOption;
  changed_guest_count?: number | null;
  changed_space_rental_amount?: string | null;
  changed_venue_name: string;
  changed_location_details: string;
  changed_service_notes: string;
  changed_notes: string;
  lines: HahitantsoaEventDraftAmendmentRequestLine[];
  amendment_sequence: number | null;
  document_instance_id: string | null;
  source_contract_document_id: string | null;
  applied_at: string | null;
  applied_by: number | null;
  created_at: string;
  updated_at: string;
};

export type HahitantsoaEventDraftAmendmentRequestCreatePayload = {
  reason?: string;
  notes?: string;
  changed_event_name?: string;
  changed_event_type?: HahitantsoaEventType;
  changed_rental_type?: string;
  changed_duration_option?: HahitantsoaDurationOption;
  changed_guest_count?: number | null;
  changed_space_rental_amount?: string | null;
  changed_venue_name?: string;
  changed_location_details?: string;
  changed_service_notes?: string;
  changed_notes?: string;
};

export type HahitantsoaEventDraftAmendmentRequestUpdatePayload = {
  reason?: string;
  notes?: string;
  changed_event_name?: string;
  changed_event_type?: HahitantsoaEventType;
  changed_rental_type?: string;
  changed_duration_option?: HahitantsoaDurationOption;
  changed_guest_count?: number | null;
  changed_space_rental_amount?: string | null;
  changed_venue_name?: string;
  changed_location_details?: string;
  changed_service_notes?: string;
  changed_notes?: string;
};

export type HahitantsoaEventDraftAmendmentRequestLineCreatePayload = {
  inventory_item_id: string;
  quantity: number;
  notes?: string;
};

export type HahitantsoaEventDraftAmendmentRequestLineUpdatePayload = {
  inventory_item_id?: string;
  quantity?: number;
  notes?: string;
};

export type HahitantsoaEventDraftAmendmentRequestAvailabilityLinePreview = {
  amendment_request_line_id: string;
  quantity: number;
  inventory_item_id: string;
  inventory_item_name: string;
  inventory_item_kind: InventoryItemKind;
  status: "available" | "unavailable";
  conflict_count: number;
};

export type HahitantsoaEventDraftAmendmentRequestAvailabilityPreview = {
  amendment_request_id: string;
  event_draft_id: string;
  public_reference: string;
  status: string;
  start_at: string;
  end_at: string;
  line_count: number;
  available_line_count: number;
  unavailable_line_count: number;
  lines: HahitantsoaEventDraftAmendmentRequestAvailabilityLinePreview[];
};

export type DocumentTemplateDefinition = {
  key: string;
  business_scope: "titan" | "hahitantsoa" | "shared";
  document_type: string;
  label: string;
  version: string;
  status: string;
  source_kind: string;
  source_reference: string;
  template_path: string;
  preview_path: string;
  validated_by_client: boolean;
  notes: string;
  workflow_usage?: string[];
};

export type DocumentTemplateCreatePayload = {
  code: string;
  name: string;
  description?: string;
  family?: string;
  business_scope: "titan" | "hahitantsoa";
  document_type: string;
  status?: "draft" | "active" | "archived";
};

export type DocumentTemplateCRUD = {
  id: string;
  code: string;
  name: string;
  description: string;
  family: string;
  business_scope: string;
  document_type: string;
  status: string;
};

export type DocumentTemplateVersion = {
  id: string;
  template: string;
  version: string;
  status: "draft" | "active" | "archived";
  body_html: string;
  header_html?: string;
  footer_html?: string;
  css?: string;
  variables_schema?: Record<string, any>;
  created_at: string;
};

export type DocumentTemplateVersionCreatePayload = {
  template: string;
  version: string;
  body_html: string;
  header_html?: string;
  footer_html?: string;
  css?: string;
  variables_schema?: Record<string, any>;
  status?: "draft" | "active" | "archived";
};

export type DocumentInstanceContractWarning = {
  field?: string;
  label?: string;
  code?: string;
  message?: string;
};

export type DocumentInstanceCustomerContactPointSnapshot = {
  kind: string;
  value: string;
  label: string;
};

export type DocumentInstance = {
  id: string;
  reservation_draft: string | null;
  hahitantsoa_event_draft?: string | null;
  customer: string;
  template_key: string;
  template_version: string;
  template_label: string;
  business_scope: string;
  document_type: string;
  template_status: string;
  template_source_kind: string;
  template_source_reference: string;
  template_path: string;
  template_preview_path: string;
  template_validated_by_client: boolean;
  template_notes: string;
  document_reference?: string;
  reservation_public_reference: string;
  reservation_status: string;
  customer_display_name: string;
  customer_email: string;
  customer_phone: string;
  customer_address: string;
  customer_civilite?: string;
  customer_birth_date?: string | null;
  customer_birth_place?: string;
  customer_id_type?: string;
  customer_id_number?: string;
  customer_id_issue_date?: string | null;
  customer_id_issue_place?: string;
  customer_id_duplicata_date?: string | null;
  customer_id_duplicata_place?: string;
  customer_nif?: string;
  customer_stat?: string;
  customer_rcs?: string;
  customer_representative_name?: string;
  customer_representative_role?: string;
  customer_contact_points_snapshot?: DocumentInstanceCustomerContactPointSnapshot[];
  contract_warnings?: DocumentInstanceContractWarning[];
  contract_revision?: { proposal_id: string; revision: number; state: "proposed" | "effective" | "superseded" | "obsolete"; request_id: string | null; applied_at: string | null } | null;
  operational_contract_binding?: { application_id: string; revision: number } | null;
  amendment_sequence?: number | null;
  proforma_validity_days?: number | null;
  document_date?: string | null;
  issued_at?: string | null;
  status: "prepared" | "generated" | "issued" | "voided";
  prepared_at: string;
  prepared_by: string;
  voided_at: string | null;
  voided_by: string | null;
  void_reason: string;
  content_checksum: string;
  storage_path: string;
  generated_content_size_bytes: number;
  pdf_storage_path?: string | null;
  pdf_generated_at?: string | null;
  pdf_content_checksum?: string | null;
  valid_until: string | null;
  notes: string;
  created_at: string;
  updated_at: string;
};

export type DocumentInstanceCreatePayload = {
  template_key: string;
  notes?: string;
  document_date?: string;
  bank_profile?: string | null;
};

export type DocumentInstanceListItem = {
  id: string;
  document_type: string;
  business_scope: string;
  template_key: string;
  template_label: string;
  document_reference?: string;
  reservation_public_reference: string;
  reservation_status: string;
  customer_display_name: string;
  customer_email: string;
  customer_phone: string;
  status: "prepared" | "generated" | "issued" | "voided";
  issued_at?: string | null;
  valid_until?: string | null;
  pdf_generated_at?: string | null;
  created_at: string;
  updated_at: string;
  reservation_draft_id: string | null;
  hahitantsoa_event_draft_id: string | null;
  customer_id: string | null;
};

export type UploadedAttachment = {
  id: string;
  customer_id: string | null;
  customer_reference?: string | null;
  reservation_draft_id: string | null;
  hahitantsoa_event_draft_id: string | null;
  category: string;
  label?: string;
  original_name: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  created_at: string;
};

export type DocumentInstancePdfGenerationResult = {
  id: string;
  status: string;
  pdf_storage_path: string;
  pdf_generated_at: string;
  pdf_content_checksum: string;
};



// ---- Payments ----

export type PaymentKind =
  | 'deposit'
  | 'balance'
  | 'caution'
  | 'night_security'
  | 'refund'
  | 'owner_injection'
  | 'investor_injection'
  | 'date_reservation'
  | 'other';

export type PaymentCreateKind = Exclude<PaymentKind, 'refund'>;

export type PaymentMethod =
  | 'cash'
  | 'bank_transfer'
  | 'mobile_money'
  | 'cheque'
  | 'virement'
  | 'mvola'
  | 'orange_money'
  | 'taptap_send'
  | 'versement'
  | 'other';

export type PaymentStatus = 'pending' | 'confirmed' | 'failed' | 'cancelled' | 'reconciled';

export type Payment = {
  id: string;
  reservation_draft: string | null;
  hahitantsoa_event_draft: string | null;
  receipt_document: DocumentInstance | null;
  refund_obligation: string | null;
  billing_refund_obligation: string | null;
  payment_kind: PaymentKind;
  payment_method: PaymentMethod;
  payment_status: PaymentStatus;
  amount: string;
  paid_at: string | null;
  external_reference: string;
  bank_name?: string;
  check_number?: string;
  source_label: string;
  notes: string;
  confirmed_at: string | null;
  confirmed_by: string | null;
  created_at: string;
  updated_at: string;
};

export type PaymentCreatePayload = {
  reservation_draft?: string | null;
  hahitantsoa_event_draft?: string | null;
  payment_kind: PaymentCreateKind;
  payment_method: PaymentMethod;
  payment_status?: PaymentStatus;
  amount: string;
  external_reference?: string;
  bank_name?: string;
  check_number?: string;
  source_label?: string;
  notes?: string;
};

export type PaymentConfirmPayload = {
  paid_at?: string;
  external_reference?: string;
  bank_name?: string;
  check_number?: string;
  notes?: string;
};

export type DepositRecordingPayload = {
  reservation_draft?: string | null;
  hahitantsoa_event_draft?: string | null;
  payment_method: PaymentMethod;
  payment_kind?: PaymentKind;
  amount: string;
  paid_at?: string;
  external_reference?: string;
  bank_name?: string;
  check_number?: string;
  notes?: string;
  idempotency_key: string;
};

export type RefundPaymentCreatePayload = {
  refund_obligation_id: string;
  notes?: string;
  payment_method?: PaymentMethod;
  auto_confirm?: boolean;
};

export type RefundPaymentConfirmPayload = {
  notes?: string;
};

export type DepositRecordingResult = {
  payment: Payment;
  replayed: boolean;
  reservation_draft_id?: string;
  reservation_draft_status?: string;
  hahitantsoa_event_draft_id?: string;
  hahitantsoa_event_draft_status?: string;
};

export type PaymentActionPayload = {
  notes?: string;
};

export type PaymentWhatsAppReminder = {
  business_scope: 'titan' | 'hahitantsoa';
  draft_id: string;
  reference: string;
  customer_name: string;
  customer_phone: string;
  event_label: string;
  start_at: string;
  end_at: string;
  confirmed_payment_count: number;
  confirmed_amount: string;
  refunded_amount: string;
  net_amount: string;
  payments: Array<{
    id: string;
    kind: string;
    method: string;
    amount: string;
    status: PaymentStatus;
    paid_at: string | null;
    external_reference: string;
  }>;
  message: string;
  whatsapp_url: string | null;
  whatsapp_available: boolean;
};

// ---- Logistics & Delivery ----

export type LogisticsEventType = 'delivery' | 'pickup' | 'preparation' | 'handover';
export type LogisticsOperationKind = 'outbound' | 'return';

export type TitanClosedDay = {
  id: string;
  date: string;
  label: string;
};

export type LogisticsEventStatus = 'planned' | 'dispatched' | 'completed' | 'cancelled';

export type LogisticsEventItemLine = {
  id: string;
  logistics_event: string;
  inventory_item: string;
  inventory_item_name: string;
  inventory_item_kind: InventoryItemKind;
  quantity: number;
  notes: string;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
};

export type HandoverSignatureStatus = 'pending' | 'received' | 'exception';

export type LogisticsEvent = {
  id: string;
  reservation_draft: string | null;
  hahitantsoa_event_draft: string | null;
  dossier_reference?: string;
  customer_name?: string;
  delivery_note_reference?: string | null;
  delivery_note_status?: string | null;
  domain?: 'hahitantsoa' | 'titan' | 'general' | string;
  event_type: LogisticsEventType;
  operation: LogisticsOperationKind;
  status: LogisticsEventStatus;
  scheduled_at: string | null;
  executed_at: string | null;
  address: string;
  contact_name: string;
  contact_phone: string;
  notes: string;
  signature_required: boolean;
  signature_received: boolean;
  signature_status: HandoverSignatureStatus;
  signature_exception_reason: string;
  signed_document_file: string;
  signed_document_hash: string;
  signed_by_client_name: string;
  signed_by: string | null;
  signed_at: string | null;
  item_lines: LogisticsEventItemLine[];
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
};

export type LogisticsEventTransitionPayload = {
  new_status: LogisticsEventStatus;
  executed_at?: string | null;
  notes?: string;
};

export type LogisticsEventItemLineCreatePayload = {
  inventory_item_id: string;
  quantity: number;
  notes?: string;
};

export type LogisticsEventCompletePassationPayload = {
  signed_at?: string | null;
  notes?: string;
};

export type LogisticsEventCreatePayload = {
  reservation_draft?: string;
  hahitantsoa_event_draft?: string;
  event_type: LogisticsEventType;
  operation?: LogisticsOperationKind;
  scheduled_at?: string | null;
  address?: string;
  contact_name?: string;
  contact_phone?: string;
  notes?: string;
  signature_required?: boolean;
};

export type LogisticsEventUpdatePayload = Partial<{
  event_type: LogisticsEventType;
  scheduled_at: string | null;
  executed_at: string | null;
  address: string;
  contact_name: string;
  contact_phone: string;
  notes: string;
  signature_required: boolean;
}>;

export type LogisticsEventCompletePassationResponse = {
  event: LogisticsEvent;
  document_instance_id: string;
};

export type LogisticsEventSignatureUpdatePayload = {
  signature_status: 'pending' | 'received' | 'exception';
  signed_by_client_name?: string;
  signature_exception_reason?: string;
  signed_document_file?: string;
};

// ---- Returns Handling ----

export type ReturnOperationStatus = 'draft' | 'validated';

export type InventoryReturnOperationLine = {
  id: string;
  inventory_item: string;
  expected_quantity: number;
  conforming_quantity?: number;
  breakage_quantity?: number;
  returned_quantity: number;
  damaged_quantity: number;
  missing_quantity: number;
  condition_status: 'intact' | 'damaged' | 'missing' | 'mixed';
  notes: string;
  intact_quantity: number;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
};

export type InventoryReturnOperation = {
  id: string;
  reservation_draft: string | null;
  hahitantsoa_event_draft: string | null;
  dossier_reference?: string;
  customer_name?: string;
  delivery_note_reference?: string | null;
  return_note_reference?: string | null;
  domain?: 'hahitantsoa' | 'titan' | 'general' | string;
  logistics_event: string | null;
  document_instance: string | null;
  status: ReturnOperationStatus;
  notes: string;
  validated_at: string | null;
  validated_by: string | null;
  lines: InventoryReturnOperationLine[];
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
};

export type InventoryReturnOperationLineCreatePayload = {
  inventory_item: string;
  expected_quantity: number;
  returned_quantity: number;
  damaged_quantity?: number;
  missing_quantity?: number;
  condition_status: InventoryReturnOperationLine["condition_status"];
  notes?: string;
};

export type InventoryReturnOperationCreatePayload = {
  reservation_draft?: string | null;
  hahitantsoa_event_draft?: string | null;
  logistics_event?: string | null;
  document_instance?: string | null;
  notes?: string;
  idempotency_key?: string;
  lines: InventoryReturnOperationLineCreatePayload[];
};

// ---- Damage & Loss ----

export type SettlementStatus = 'draft' | 'validated' | 'cancelled';

export type SettlementLineKind = 'damage' | 'loss' | 'repair' | 'non_inventory_damage' | 'other';

export type SettlementAmountSource = 'manual' | 'inventory_default' | 'pricing_table' | 'override';

export type InventoryDamageLossSettlementLine = {
  id: string;
  return_operation_line: string | null;
  manual_label: string;
  settlement_line_kind: SettlementLineKind;
  quantity: number;
  unit_amount: number;
  amount_source: SettlementAmountSource;
  total_amount: number;
  notes: string;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
};

export type InventoryDamageLossSettlement = {
  id: string;
  return_operation: string;
  document_instance: string | null;
  settlement_status: SettlementStatus;
  damage_loss_total: number;
  caution_available: number;
  caution_applied: number;
  refund_due: number;
  excess_due: number;
  notes: string;
  validated_at: string | null;
  validated_by: string | null;
  lines: InventoryDamageLossSettlementLine[];
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
};

export type InventoryDamageLossSettlementLineCreatePayload = {
  return_operation_line?: string | null;
  manual_label?: string;
  settlement_line_kind: SettlementLineKind;
  quantity: number;
  unit_amount: string;
  amount_source?: SettlementAmountSource;
  notes?: string;
};

export type InventoryDamageLossSettlementCreatePayload = {
  return_operation: string;
  document_instance?: string | null;
  notes?: string;
  lines: InventoryDamageLossSettlementLineCreatePayload[];
};

export type InventoryDamageLossExcessReceivable = {
  id: string;
  amount: number | string;
  status: "pending_invoice" | "invoiced" | "cancelled";
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
};

export type InventoryDamageLossSettlementExecution = {
  id: string;
  settlement: string;
  status: "draft" | "executed" | "cancelled";
  executed_at: string | null;
  executed_by: string | null;
  damage_loss_total_snapshot: number | string;
  caution_available_snapshot: number | string;
  caution_applied_snapshot: number | string;
  refund_due_snapshot: number | string;
  excess_due_snapshot: number | string;
  notes: string;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
  refund_obligation?: {
    id: string;
    amount: number | string;
    status: string;
    receipt_document_id?: string | null;
    payment_id?: string | null;
  } | null;
  excess_receivable: InventoryDamageLossExcessReceivable | null;
};

export type ReservationCloseoutSummary = {
  reservation_draft_id: string;
  status: string;
  contract_signed: boolean;
  deposit_received: boolean;
  confirmed: boolean;
  cancelled: boolean;
  billing: { invoice_count: number; total_amount: number | string; open_amount: number | string; settled_amount: number | string };
  payments: { payment_count: number; total_received: number | string };
  logistics: { event_count: number; planned_count: number; dispatched_count: number; completed_count: number; cancelled_count: number; delivery_count: number; pickup_count: number; preparation_count: number; handover_count: number };
  returns: { return_count: number; settlement_count: number; settlement_draft_count: number; settlement_validated_count: number; total_damage_loss: number | string; total_excess_due: number | string; total_refund_due: number | string };
  financial: { total_invoiced: number | string; total_paid: number | string; total_settled: number | string; total_refunded: number | string; total_cashbox_in: number | string; total_cashbox_out: number | string; net_balance: number | string; coherence_status: string; coherence_detail: string } | null;
  closeout_id: string | null;
  closeout_status: "open" | "closed";
  closed_at: string | null;
  replayed: boolean;
};

export type HahitantsoaEventCloseoutSummary = {
  event_draft_id: string;
  status: string;
  confirmed: boolean;
  billing_invoice_count: number;
  open_invoice_count: number;
  payment_count: number;
  unreconciled_external_payment_count: number;
  logistics_event_count: number;
  incomplete_logistics_event_count: number;
  return_count: number;
  unresolved_return_count: number;
  signature_exception_required: boolean;
  signature_exception_reason: string;
  closeout_id: string | null;
  closeout_status: "open" | "closed";
  closed_at: string | null;
  replayed: boolean;
};

export type LifecycleStep = {
  key: string;
  label: string;
  status: "done" | "pending";
  occurred_at: string | null;
};

export type LifecycleSummary = {
  domain: "titan" | "hahitantsoa";
  dossier_id: string;
  public_reference: string;
  status: string;
  next_action: string;
  blockers: string[];
  owner_id: string | null;
  steps: LifecycleStep[];
};

// ---- Inventory Stock Movements (live backend — /api/v1/inventory/stock-movements/) ----

export type InventoryStockMovementType =
  | 'outbound_delivery'
  | 'inbound_return'
  | 'adjustment_in'
  | 'adjustment_out'
  | 'damage'
  | 'loss'
  | 'other';

export type InventoryStockMovementDirection = 'inbound' | 'outbound';

export type InventoryStockMovement = {
  id: string;
  inventory_item: string;
  storage_location?: string | null;
  reservation_draft: string | null;
  hahitantsoa_event_draft?: string | null;
  dossier_reference?: string;
  domain?: 'hahitantsoa' | 'titan' | 'general' | string;
  movement_type: InventoryStockMovementType;
  direction: InventoryStockMovementDirection;
  quantity: number;
  source_label: string;
  notes: string;
  effective_at: string;
  validated_at: string;
  validated_by: string | null;
  created_at: string;
  updated_at: string;
};

// ---- Billing Invoices (live backend — /api/v1/billing/invoices/) ----

export type BillingInvoiceStatus = 'open' | 'settled' | 'cancelled';

export type BillingInvoiceSettlement = {
  id: string;
  payment: Payment;
  amount: string;
  settled_at: string;
  settled_by: string | null;
  notes: string;
  created_at: string;
  updated_at: string;
};

export type BillingInvoice = {
  id: string;
  excess_receivable: string | null;
  document_instance: DocumentInstance | null;
  reservation_draft: string | null;
  hahitantsoa_event_draft: string | null;
  source_kind: string;
  invoice_status: BillingInvoiceStatus;
  amount: string;
  issued_at: string;
  settled_at: string | null;
  settled_by: string | null;
  notes: string;
  settlement: BillingInvoiceSettlement | null;
  refund_obligation: BillingRefundObligation | null;
  installments: BillingInvoiceInstallment[];
  credit_notes?: BillingCreditNote[];
  installment_lifecycle: string;
  suggested_due_dates: { j30: string; j10: string } | null;
  closeout_status: string;
  amount_settled: string;
  amount_refunded: string;
  remaining_balance: string;
  created_at: string;
  updated_at: string;
};

export type BillingInstallmentStatus = 'unpaid' | 'partially_paid' | 'paid';

export type BillingInstallmentAllocation = {
  id: string;
  payment: Payment;
  amount: string;
  allocated_at: string;
  allocated_by: string | null;
  notes: string;
  created_at: string;
  updated_at: string;
};

export type BillingInvoiceInstallment = {
  id: string;
  invoice: string;
  amount: string;
  paid_amount: string;
  due_at: string;
  status: BillingInstallmentStatus;
  notes: string;
  allocations: BillingInstallmentAllocation[];
  is_overdue: boolean;
  created_at: string;
  updated_at: string;
};

export type BillingRefundObligationStatus = 'pending' | 'executed';

export type BillingRefundObligation = {
  id: string;
  invoice: string;
  refund_amount: string;
  document_instance: DocumentInstance | null;
  refund_payment: Payment | null;
  status: BillingRefundObligationStatus;
  executed_at: string | null;
  executed_by: string | null;
  notes: string;
  created_at: string;
  updated_at: string;
};

export type BillingCreditNoteStatus = 'issued' | 'applied' | 'cancelled';

export type BillingCreditNote = {
  id: string;
  invoice: string;
  invoice_detail: BillingInvoice | null;
  amount: string;
  reason: string;
  status: BillingCreditNoteStatus;
  issued_at: string;
  applied_at: string | null;
  applied_by: string | null;
  notes: string;
  created_at: string;
  updated_at: string;
};

export type BillingInvoiceSettlePayload = {
  payment: string;
  notes?: string;
};

export type BillingInvoiceInstallmentScheduleCreatePayload = {
  installments: Array<{ amount: string; due_at: string }>;
  notes?: string;
};

export type BillingInstallmentAllocatePayload = {
  payment: string;
  notes?: string;
};

export type BillingInvoiceCorrectPayload = {
  notes?: string;
};

export type BillingRefundObligationExecutePayload = {
  notes?: string;
};

export type BillingCreditNoteIssuePayload = {
  amount: string;
  reason: string;
  notes?: string;
};

// ---- Cashbox ----

export type CashboxMovementDirection = "cash_in" | "cash_out";

export type CashboxMovement = {
  id: string;
  session: string;
  direction: CashboxMovementDirection;
  amount: string | number;
  payment: Payment | null;
  billing_invoice: BillingInvoice | null;
  billing_refund_obligation: BillingRefundObligation | null;
  moved_at: string;
  moved_by: string | number | null;
  note: string;
  created_at: string;
  updated_at: string;
};

export type CashboxClosureAttempt = {
  id: string;
  theoretical_amount: string | number;
  actual_amount: string | number;
  variance_amount: string | number;
  variance_justification: string;
  submitted_at: string;
  submitted_by: string | number | null;
  submission_idempotency_key: string;
  validated_at?: string | null;
  validated_by?: string | number | null;
};

export type CashboxReopenEvent = {
  id: string;
  closure_attempt: string;
  reason: string;
  reopened_at: string;
  reopened_by: string | number | null;
  idempotency_key: string;
};

export type CashboxSessionStatus =
  | "open"
  | "count_submitted"
  | "validated_closed"
  | "legacy_terminal";

export type CashboxSession = {
  id: string;
  cash_account?: string | null;
  operator: string | number;
  opening_amount?: string | number;
  status?: CashboxSessionStatus;
  opened_at: string;
  opened_by: string | number | null;
  closed_at: string | null;
  closed_by: string | number | null;
  opening_note: string;
  closing_note: string;
  net_amount: string | number;
  theoretical_amount?: string | number;
  movements: CashboxMovement[];
  closure_attempts?: CashboxClosureAttempt[];
  reopen_events?: CashboxReopenEvent[];
  created_at: string;
  updated_at: string;
};

export type CashboxSessionOpenPayload = {
  operator: string | number;
  opening_amount?: string | number;
  opening_note?: string;
  cash_account?: string | null;
};

export type CashboxSessionClosePayload = {
  closing_note?: string;
};

export type CashboxCountSubmitPayload = {
  actual_amount: string | number;
  variance_justification?: string;
  idempotency_key: string;
};

export type CashboxCountValidatePayload = {
  idempotency_key: string;
};

export type CashboxSessionReopenPayload = {
  reason: string;
  idempotency_key: string;
};

export type CashboxMovementCreatePayload = {
  direction: CashboxMovementDirection;
  amount: string | number;
  payment?: string | null;
  billing_invoice?: string | null;
  billing_refund_obligation?: string | null;
  note?: string;
};

// ---- Identity / Role Management (live backend — /api/v1/identity/) ----

export type User = {
  id: string;
  username: string;
  email: string;
  first_name: string;
  last_name: string;
  display_name: string;
  is_active: boolean;
  is_staff: boolean;
  last_login: string | null;
  date_joined: string;
  role_names: string[];
  role_slugs?: string[];
  capabilities?: Record<string, boolean>;
  base_capabilities?: Record<string, boolean>;
  assigned_role_slugs?: string[];
  group_role_slugs?: string[];
};

export type UserCreatePayload = {
  username: string;
  email?: string;
  first_name?: string;
  last_name?: string;
  password: string;
  role_slugs?: string[];
};

export type UserUpdatePayload = {
  first_name?: string;
  last_name?: string;
  email?: string;
  is_active?: boolean;
  role_slugs?: string[];
};

export type ApplicationRole = {
  id: string;
  name: string;
  slug: string;
  capabilities?: Record<string, boolean>;
  assignable?: boolean;
  description: string;
  is_system_managed: boolean;
  is_active: boolean;
  created_at: string;
  updated_at: string;
};

export type UserRoleAssignment = {
  id: string;
  user_id: string;
  role: ApplicationRole;
  assigned_by_id: string | null;
  assigned_at: string;
  revoked_at: string | null;
  is_active: boolean;
  notes: string;
  created_at: string;
  updated_at: string;
};

export type RoleQueryParams = {
  name?: string;
  is_system_managed?: boolean;
  is_active?: boolean;
};

export type RoleAssignmentQueryParams = {
  user_id?: string;
  role_id?: string;
  assigned_after?: string;
  assigned_before?: string;
  is_active?: boolean;
};

export type AssignRolePayload = {
  user_id: string;
  role_id: string;
  notes?: string;
};

// ---- Device Sessions & Connection Logs ----

export type DeviceType = "desktop" | "mobile" | "tablet" | "unknown";

export type UserDeviceSession = {
  id: string;
  user_id: string;
  username: string;
  display_name: string;
  device_type: DeviceType;
  device_name: string;
  os_name: string;
  browser_name: string;
  client_platform?: string;
  ip_address: string;
  logged_in_at: string;
  last_seen_at: string;
  is_active: boolean;
  is_online: boolean;
  is_current: boolean;
  revoked_at?: string | null;
  revoked_by?: string | null;
  revocation_reason?: string;
};

export type ConcurrentUserSummary = {
  user_id: string;
  username: string;
  display_name: string;
  active_devices_count: number;
  devices: string[];
};

export type IdentitySessionsListResponse = {
  total_active_sessions: number;
  users_with_concurrent_sessions: ConcurrentUserSummary[];
  results: UserDeviceSession[];
};

export type UserPersonalSessionsResponse = {
  has_concurrent_sessions: boolean;
  active_sessions_count: number;
  current_session_id?: string | null;
  sessions: UserDeviceSession[];
};

export type SessionQueryParams = {
  user_id?: string;
  is_active?: boolean;
  has_concurrent?: boolean;
  device_type?: DeviceType;
  search?: string;
};

export type RevokeRolePayload = {
  notes?: string;
};

// ---- Audit Events (live backend — /api/v1/audit/) ----

export type AuditEvent = {
  id: string;
  actor_id: string | null;
  actor_username?: string | null;
  actor_display_name?: string | null;
  action: string;
  target_type: string;
  target_id: string;
  metadata: Record<string, string | number | boolean | null | Record<string, unknown> | unknown[]>;
  created_at: string;
};

export type AuditEventPage = {
  count: number;
  page: number;
  page_size: number;
  total_pages: number;
  results: AuditEvent[];
};

export type AuditEventQueryParams = {
  action?: string;
  target_type?: string;
  target_id?: string;
  actor_id?: string;
  created_after?: string;
  created_before?: string;
  search?: string;
  page?: number;
  page_size?: number;
};

export type StockMovementCreatePayload = {
  inventory_item: string;
  storage_location?: string | null;
  reservation_draft?: string | null;
  movement_type: InventoryStockMovementType;
  direction: InventoryStockMovementDirection;
  quantity: number;
  source_label?: string;
  notes?: string;
  effective_at?: string;
};

export type HahitantsoaVenue = {
  id: string;
  name: string;
  type: string;
  capacity?: string | number;
  active: boolean;
  note?: string;
  price?: number;
  usage?: string;
  volet?: string;
  is_default?: boolean;
  isDefault?: boolean;
};

export type HahitantsoaVenueOccupancyStatus = "option" | "reserved";

export type HahitantsoaVenueOccupancy = {
  public_reference: string;
  venue_name: string;
  start_at: string;
  end_at: string;
  occupancy_status: HahitantsoaVenueOccupancyStatus;
};

export type HahitantsoaVenueOccupancyResponse = {
  items: HahitantsoaVenueOccupancy[];
  count: number;
};

export type HahitantsoaServiceCategory =
  | 'drapery'
  | 'starry_sky'
  | 'scenography'
  | 'special_effects'
  | 'technical_facility'
  | 'other';

export type HahitantsoaServicePricingType =
  | 'flat_fee'
  | 'per_line'
  | 'per_unit'
  | 'on_quote';

export type HahitantsoaService = {
  id: string;
  name: string;
  category: HahitantsoaServiceCategory;
  category_display?: string;
  pricing_type: HahitantsoaServicePricingType;
  pricing_type_display?: string;
  desc: string;
  price: number;
  unit_label?: string;
  image_url?: string;
  features?: string[];
  is_external_fee?: boolean;
  active: boolean;
};

export type HahitantsoaServiceCreatePayload = {
  name: string;
  category?: HahitantsoaServiceCategory;
  pricing_type?: HahitantsoaServicePricingType;
  desc?: string;
  price?: number;
  unit_label?: string;
  image_url?: string;
  features?: string[];
  is_external_fee?: boolean;
  active?: boolean;
};

// ---- Notifications ----

export type NotificationType = 'payment' | 'stock' | 'import' | 'reservation' | 'system';

export type NotificationSeverity = 'info' | 'warning' | 'success' | 'error';

export type SystemNotification = {
  id: string;
  notification_type: NotificationType;
  title: string;
  message: string;
  severity: NotificationSeverity;
  is_read: boolean;
  link: string;
  created_at: string;
};

export type BugReport = {
  id: string;
  reporter: string;
  reporter_username: string;
  title: string;
  description: string;
  severity: "low" | "medium" | "high" | "critical";
  status: "new" | "in_progress" | "resolved";
  page_url: string;
  user_agent: string;
  error_message: string;
  correlation_id: string;
  created_at: string;
  updated_at: string;
};

export type BugReportCreatePayload = {
  title: string;
  description: string;
  severity?: BugReport["severity"];
  page_url?: string;
  user_agent?: string;
  error_message?: string;
  correlation_id?: string;
};

// ---- Import Excel ----

export type ImportJobStatus = 'uploading' | 'mapping' | 'previewing' | 'validating' | 'importing' | 'completed' | 'failed';

export type ImportJob = {
  id: string;
  filename: string;
  status: ImportJobStatus;
  column_mapping: Record<string, string>;
  total_rows: number;
  valid_rows: number;
  error_rows: number;
  error_log: Array<{ row: number; error: string }>;
  target_model: string;
  created_at: string;
};

// ---- Material Packages ----

export type MaterialPackageLine = {
  id: string;
  inventory_item: string;
  inventory_item_name: string;
  quantity: number;
  created_at: string;
};

export type MaterialPackage = {
  id: string;
  name: string;
  description: string;
  price: number;
  image_url?: string;
  is_active: boolean;
  lines: MaterialPackageLine[];
  created_at: string;
  updated_at: string;
};

export type MaterialPackageCreatePayload = {
  name: string;
  description?: string;
  price?: number;
  image_url?: string;
  is_active?: boolean;
  lines?: Array<{ inventory_item: string; quantity: number }>;
};

export type MaterialPackageUpdatePayload = {
  name?: string;
  description?: string;
  price?: number;
  image_url?: string;
  is_active?: boolean;
  lines?: Array<{ inventory_item: string; quantity: number }>;
};

// ---- Procurement ----

export type PurchaseOrderStatus = "pending" | "received" | "cancelled";

export type PurchaseOrder = {
  id: string;
  reference: string;
  supplier_name: string;
  subject: string;
  amount: string;
  status: PurchaseOrderStatus;
  notes: string;
  created_at: string;
  updated_at: string;
};

export type PurchaseOrderCreatePayload = {
  supplier_name: string;
  subject?: string;
  amount: string;
  status?: PurchaseOrderStatus;
  notes?: string;
};

export type QuickExpenseCategory = "office" | "transport" | "catering" | "maintenance" | "other";

export type QuickExpense = {
  id: string;
  amount: string;
  category: QuickExpenseCategory;
  description: string;
  recorded_by: string;
  recorded_by_display: string;
  created_at: string;
};

export type QuickExpenseCreatePayload = {
  amount: string;
  category?: QuickExpenseCategory;
  description?: string;
};

// ---- Finance / Bank profiles ----

export type BankProfile = {
  id: string;
  account_id: string;
  business_scope: "titan" | "hahitantsoa";
  account_code: string;
  bank_name: string;
  branch: string;
  account_holder: string;
  account_number: string;
  rib: string;
  iban: string;
  swift_bic: string;
  is_default_for_documents: boolean;
  created_at: string;
  updated_at: string;
};

export type BankProfileCreatePayload = {
  account?: string;
  business_scope?: "titan" | "hahitantsoa";
  account_code?: string;
  account_label?: string;
  bank_name: string;
  account_holder: string;
  branch?: string;
  account_number?: string;
  rib?: string;
  iban?: string;
  swift_bic?: string;
  is_default_for_documents?: boolean;
};

export type BankProfileUpdatePayload = {
  bank_name?: string;
  account_holder?: string;
  branch?: string;
  account_number?: string;
  rib?: string;
  iban?: string;
  swift_bic?: string;
  is_default_for_documents?: boolean;
};

export type PaymentReminderDispatch = {
  id: string;
  reservation_draft: string | null;
  hahitantsoa_event_draft: string | null;
  reminder_key: string;
  message: string;
  whatsapp_url: string;
  prepared_by: string | null;
  prepared_at: string;
  created_at: string;
  reminder: PaymentWhatsAppReminder;
};

// ---- Legacy Client type kept for backward compatibility ----

export type Client = {
  id: string;
  initials: string;
  name: string;
  email: string;
  phone: string;
  type: "Particulier" | "Entreprise";
  status: "Prospect" | "Client" | "Inactif";
  colorClass: string;
  civilite?: "Monsieur" | "Madame" | "";
  firstName?: string;
  lastName?: string;
  birthDate?: string;
  birthPlace?: string;
  idType?: "CIN" | "Passeport";
  idNumber?: string;
  idIssueDate?: string;
  idIssuePlace?: string;
  idDuplicataDate?: string;
  idDuplicataPlace?: string;
  address?: string;
  idPhotoUrl?: string;
  nif?: string;
  stat?: string;
  rcs?: string;
  repFirstName?: string;
  repLastName?: string;
  repRole?: string;
  notes?: string;
  reservationCount?: number;
  eventCount?: number;
  currentDossierCount?: number;
  closedDossierCount?: number;
  draftDossierCount?: number;
  cancelledDossierCount?: number;
  documentCount?: number;
  prospectStatus?: string;
  prospectStatusChangedAt?: string | null;
  prospectStatusReason?: string;
  prospectNextFollowUp?: string | null;
};

// ---- HR & Payroll ----

export type EmployeeStatus = "active" | "on_leave" | "inactive";

export type Employee = {
  id: string;
  first_name: string;
  last_name: string;
  full_name: string;
  role: string;
  status: EmployeeStatus;
  assignment: string;
  salary: number;
  created_at: string;
  updated_at: string;
};

export type EmployeeCreatePayload = {
  first_name: string;
  last_name: string;
  role: string;
  status?: EmployeeStatus;
  assignment?: string;
  salary?: number;
};

export type EmployeeUpdatePayload = Partial<EmployeeCreatePayload>;

export type PaySlipStatus = "draft" | "validated" | "paid";

export type PaySlip = {
  id: string;
  employee: string;
  employee_name: string;
  period: string;
  gross_salary: number;
  deductions: number;
  net_salary: number;
  status: PaySlipStatus;
  created_at: string;
};

export type PaySlipCreatePayload = {
  employee: string;
  period: string;
  gross_salary?: number;
  deductions?: number;
  net_salary?: number;
  status?: PaySlipStatus;
};

export type AdvanceRequestStatus = "pending" | "approved" | "rejected";

export type AdvanceRequest = {
  id: string;
  employee: string;
  employee_name: string;
  amount: number;
  reason: string;
  status: AdvanceRequestStatus;
  created_at: string;
};

export type AdvanceRequestCreatePayload = {
  employee: string;
  amount: number;
  reason?: string;
  status?: AdvanceRequestStatus;
};

export type LeaveRequestStatus = "pending" | "approved" | "rejected";

export type LeaveRequest = {
  id: string;
  employee: string;
  employee_name: string;
  start_date: string;
  end_date: string;
  reason: string;
  status: LeaveRequestStatus;
  created_at: string;
};

export type ReportCategory = "reservations" | "sales_billing" | "payments" | "prospects" | "logistics" | "inventory" | "documents";

export type ReportKpi = {
  key: string;
  label: string;
  value: number | string;
  previous_value?: number | string;
  previous_period_label?: string;
  trend_pct?: number;
  unit?: string;
  format?: "number" | "money" | "percent";
};

export type ReportCategoryResponse = {
  category: ReportCategory;
  period: string;
  kpis: ReportKpi[];
};

export type ReportKpiResponse = ReportKpi & {
  category: ReportCategory;
  period: string;
};

export type CommercialTimelineEvent = {
  date: string;
  type: string;
  title: string;
  description: string;
  metadata?: Record<string, any>;
};

export type LeaveRequestCreatePayload = {
  employee: string;
  start_date: string;
  end_date: string;
  reason?: string;
  status?: LeaveRequestStatus;
};

export type PayrollRuleSetStatus = "draft" | "pending_review" | "active" | "archived";

export type PayrollRuleSet = {
  id: string;
  status: PayrollRuleSetStatus;
  label: string;
  effective_from: string;
  effective_until: string | null;
  source_reference: string;
  validation_note: string;
  irsa_brackets: Array<Record<string, string>>;
  irsa_minimum: string | null;
  irsa_abatement: string | null;
  dependent_allowance: string | null;
  contribution_base_definition: string;
  cnaps_employee_rate: string | null;
  cnaps_employer_rate: string | null;
  ostie_employee_rate: string | null;
  ostie_employer_rate: string | null;
  fmfp_rate: string | null;
  contribution_cap: string | null;
  overtime_rules: Record<string, unknown>;
  payslip_contexture: Record<string, unknown>;
  dns_format: Record<string, unknown>;
  ostie_format: Record<string, unknown>;
  collective_agreement: Record<string, unknown>;
  field_confirmations: Record<string, { status: "missing" | "proposed" | "confirmed"; source?: string; confirmed_at?: string; confirmed_by?: string }>;
  completeness_errors: Record<string, string>;
  created_at: string;
  updated_at: string;
};

export type PayrollRuleSetCreatePayload = Omit<
  PayrollRuleSet,
  "id" | "status" | "field_confirmations" | "completeness_errors" | "created_at" | "updated_at"
>;

export type NumberingSequenceBrand = "titan" | "hahitantsoa";

export type NumberingSequenceType = "proforma" | "invoice" | "delivery_note";

export type NumberingSequence = {
  id: string;
  brand: NumberingSequenceBrand;
  sequence_type?: NumberingSequenceType;
  year: number;
  prefix: string;
  next_number: number;
  padding: number;
  suffix_template: string;
  preview_next?: string;
  created_at: string;
  updated_at: string;
};

export type NumberingSequenceConfigurePayload = {
  brand: NumberingSequenceBrand;
  sequence_type?: NumberingSequenceType;
  year: number;
  next_number: number;
  prefix?: string;
  padding?: number;
  suffix_template?: string;
};

export type NumberingSequencePreviewResponse = {
  brand: string;
  sequence_type?: string;
  year: number;
  next_reference: string;
  next_number: number;
  prefix: string;
};
