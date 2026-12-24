import ProformaRequestButton from "../components/ProformaRequestButton";
import { DossierAttachmentsPanel } from "../components/DossierAttachmentsPanel";
import { hasAppliedRevision, type AppliedRevisionExpectation } from "../syncAppliedRevision";
import { CurrentContractFinancePanel } from "../components/CurrentContractFinancePanel";
import { useLiveRefresh, optionalLiveRead } from "../useLiveRefresh";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  cancelHahitantsoaEventDraft,
  getContractWorkflow,
  prepareContractAmendment,
  confirmHahitantsoaEventDraft,
  closeHahitantsoaEventDraft,
  createHahitantsoaEventDraftDocumentInstance,
  generateHahitantsoaEventDraftDocumentInstance,
  generateHahitantsoaEventDraftDocumentInstancePdf,
  resumeHahitantsoaEventDraft,
  getHahitantsoaEventDraft,
  getHahitantsoaEventDrafts,
  updateHahitantsoaEventDraft,
  getHahitantsoaEventDraftConfirmationPreflight,
  getHahitantsoaEventDraftCloseoutSummary,
  getHahitantsoaEventDraftLifecycle,
  getHahitantsoaEventDraftDocumentInstances,
  getHahitantsoaEventDraftPayments,
  getHahitantsoaEventDraftAmendmentRequests,
  createHahitantsoaEventDraftAmendmentRequest,
  createHahitantsoaEventDraftAmendmentRequestLine,
  applyHahitantsoaEventDraftAmendmentRequest,
  getInventoryItems,
  getCustomer,
  markHahitantsoaEventDraftContractSigned,
  markHahitantsoaEventDraftRequiredDepositReceived,
  recordConfirmedDeposit,
  getHahitantsoaVenues,
  getHahitantsoaServices,
  getHahitantsoaCommercialTerms,
  getMaterialPackages,
  updateHahitantsoaEventDraftPublicReference,
  getReturnOperations,
  createReturnOperation,
  validateReturnOperation,
  getDamageLossSettlements,
  getDamageLossSettlementExecutions,
  createDamageLossSettlement,
  validateDamageLossSettlement,
} from "../api";
import DocumentArtifactPreviewPanel from "../DocumentArtifactPreviewPanel";
import DocumentLiveEditorModal from "../DocumentLiveEditorModal";
import { DocumentPreview } from "./DocumentPreview";
import { printDocumentHtml } from "./DocumentCanvasViewer";
import PaymentWhatsAppReminderButton from "../PaymentWhatsAppReminderButton";
import LifecycleTimeline, { type LifecycleGuideActionKey } from "./LifecycleTimeline";
import PaymentRegistrationModal from "./PaymentRegistrationModal";
import { useOptionalAuth } from "../AuthContext";
import { capabilitiesForUser } from "../capabilities";
import { ProformaVersionHistoryModal } from "../components/ProformaVersionHistoryModal";
import { buildProformaVersionHistory } from "../proformaVersionHistory";
import { hasContractSignature } from "../syncContractEvidence";
import { DossierCommercialSignatureSection } from "../features/signatures/components/DossierCommercialSignatureSection";
import { PreconfirmationRevisionPanel } from "../features/contractRevision/PreconfirmationRevisionPanel";
import { formatOperationalRevision, listFiscalDocuments, selectFiscalArtifact } from "../syncFiscalDocuments";
import { generateInitialContractRespectingWorkflow } from "../contractGeneration";
import {
  DraftConflictResolutionModal,
  type ConflictResolutionTarget,
} from "./DraftConflictResolutionModal";
import type {
  BareRentalCompositionItem,
  Customer,
  DocumentInstance,
  HahitantsoaEventDraft,
  HahitantsoaEventType,
  HahitantsoaEventDraftConfirmationPreflight,
  HahitantsoaEventCloseoutSummary,
  HahitantsoaEventDraftAmendmentRequest,
  InventoryItem,
  InventoryReturnOperation,
  InventoryDamageLossSettlement,
  InventoryDamageLossSettlementExecution,
  LifecycleSummary,
  Payment,
  PaymentMethod,
  HahitantsoaVenue,
  HahitantsoaService,
  HahitantsoaCommercialTerms,
  HahitantsoaDurationOption,
  MaterialPackage,
} from "../types";

type Props = {
  onNavigate: (scope: any, param?: string) => void;
  param?: string;
  onBack?: () => void;
  onResolveRouteHeader?: (header: { title: string; breadcrumbLabel?: string } | null) => void;
};

const DEFAULT_BARE_RENTAL_COMPOSITION: BareRentalCompositionItem[] = [
  { label: "Salle", quantity: 1 },
  { label: "Estrades", quantity: 1 },
  { label: "Table mariés", quantity: 1 },
  { label: "Table DJ", quantity: 1 },
  { label: "Chaises pliables", quantity: 10 },
];


export function parseHahitantsoaServiceNotes(
  serviceNotes: string | undefined,
  allServices: HahitantsoaService[] = [],
): {
  selectedServices: Array<{
    id: string;
    name: string;
    price: number;
    quantity: number;
    unit_label?: string;
    category?: string;
  }>;
  remainingNotes: string;
} {
  if (!serviceNotes || !serviceNotes.trim()) {
    return { selectedServices: [], remainingNotes: "" };
  }

  const rawEntries = serviceNotes.includes("\n")
    ? serviceNotes.split("\n").map((e) => e.trim()).filter(Boolean)
    : serviceNotes.split(/,\s*(?=[A-Za-zÀ-ÿ0-9])/).map((e) => e.trim()).filter(Boolean);

  const selectedServices: Array<{
    id: string;
    name: string;
    price: number;
    quantity: number;
    unit_label?: string;
    category?: string;
  }> = [];
  const nonServiceLines: string[] = [];

  for (const entry of rawEntries) {
    if (
      entry.startsWith("Services scénographiques:") ||
      entry.startsWith("[Demandeur:") ||
      entry.startsWith("Formule:") ||
      entry.startsWith("Convives:")
    ) {
      continue;
    }

    // Pattern 1: Service Name (x2) - 50 000 Ar or Service Name (x2) : 50 000
    const m1 = entry.match(
      /^(?<name>.+?)\s*\((?:x\s*|qté\s*:\s*)?(?<qty>\d+)\)\s*[:=-]\s*(?<price>[\d\s,.]+)\s*(?:Ar|ariary)?$/i,
    );
    if (m1 && m1.groups) {
      const name = m1.groups.name.trim();
      const qty = parseInt(m1.groups.qty, 10) || 1;
      const totPrice = parseInt(m1.groups.price.replace(/\s+/g, ""), 10) || 0;
      const unitPrice = qty > 0 ? Math.round(totPrice / qty) : totPrice;
      const matched = allServices.find((s) => s.name.toLowerCase() === name.toLowerCase());
      selectedServices.push({
        id: matched ? matched.id : `srv-${name.toLowerCase().replace(/[^a-z0-9]/g, "-")}`,
        name: matched ? matched.name : name,
        category: matched ? matched.category : "Autre",
        quantity: qty,
        price: unitPrice,
        unit_label: matched?.unit_label || "",
      });
      continue;
    }

    // Pattern 2: Service Name - 50 000 Ar or Service Name : 50 000
    const m2 = entry.match(/^(?<name>.+?)\s*[:=-]\s*(?<price>[\d\s,.]+)\s*(?:Ar|ariary)?$/i);
    if (m2 && m2.groups) {
      const name = m2.groups.name.trim();
      const totPrice = parseInt(m2.groups.price.replace(/\s+/g, ""), 10) || 0;
      const matched = allServices.find((s) => s.name.toLowerCase() === name.toLowerCase());
      selectedServices.push({
        id: matched ? matched.id : `srv-${name.toLowerCase().replace(/[^a-z0-9]/g, "-")}`,
        name: matched ? matched.name : name,
        category: matched ? matched.category : "Autre",
        quantity: 1,
        price: totPrice,
        unit_label: matched?.unit_label || "",
      });
      continue;
    }

    nonServiceLines.push(entry);
  }

  return {
    selectedServices,
    remainingNotes: nonServiceLines.join("\n"),
  };
}

export type HahitantsoaActiveTab =
  | "contrat"
  | "prep"
  | "sortie"
  | "retour"
  | "casse"
  | "caution"
  | "avenants";

type PreviewModalState = {
  title: string;
  documentInstanceId?: string | null;
  templateKey?: string;
  type?: string;
} | null;

function errorMessage(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

function formatMoney(value: number | string | undefined | null, fallback = "0 Ar"): string {
  if (value === undefined || value === null || value === "") return fallback;
  const num = typeof value === "string" ? parseFloat(value.replace(/\s/g, "").replace(/,/g, ".")) : Number(value);
  if (Number.isNaN(num)) return fallback;
  return `${num.toLocaleString("fr-FR")} Ar`;
}

function formatDateFr(dateStr: string | undefined): string {
  if (!dateStr) return "—";
  const date = new Date(dateStr);
  if (isNaN(date.getTime())) return dateStr;
  return new Intl.DateTimeFormat("fr-FR", {
    day: "2-digit",
    month: "long",
    year: "numeric",
  }).format(date);
}

function formatDateTimeFr(dateStr: string | undefined): string {
  if (!dateStr) return "—";
  const date = new Date(dateStr);
  if (isNaN(date.getTime())) return dateStr;
  return new Intl.DateTimeFormat("fr-FR", {
    day: "2-digit",
    month: "long",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function eventTypeLabel(type?: string): string {
  switch (type) {
    case "wedding": return "Mariage";
    case "engagement": return "Fiançailles / Vodiadidy";
    case "civil_wedding": return "Mariage civil";
    case "other": return "Autre événement";
    default: return type ? type : "Événement";
  }
}

function rentalTypeLabel(type?: string): string {
  switch (type) {
    case "bare": return "Location nue";
    case "logistics": return "Avec logistique / installation";
    default: return type ? type : "Standard";
  }
}

function itemKindBadge(kind: string) {
  switch (kind) {
    case "material_pack":
      return <span className="rounded-md bg-purple-100 px-2 py-0.5 text-xs font-semibold text-purple-700">Pack Mobilier / Déco</span>;
    case "material":
      return <span className="rounded-md bg-blue-100 px-2 py-0.5 text-xs font-semibold text-blue-700">Matériel</span>;
    case "article":
      return <span className="rounded-md bg-slate-100 px-2 py-0.5 text-xs font-semibold text-slate-700">Article</span>;
    default:
      return <span className="rounded-md bg-amber-100 px-2 py-0.5 text-xs font-semibold text-amber-800">Prestation / Service</span>;
  }
}

const HAHITANTSOA_DURATION_OPTIONS = [
  { key: "day", label: "Fête de jour : Sortie J-J à 20:00" },
  { key: "night_1", label: "Utilisation de nuit Option 1 : Arrêt de fête 21:00 / Sortie J-J à 22:30" },
  { key: "night_2", label: "Utilisation de nuit Option 2 : Arrêt de fête 00:00 / Sortie J+1 à 03:30" },
] as const;

function currentHahitantsoaDurationOption(draft: HahitantsoaEventDraft): HahitantsoaDurationOption {
  return draft.duration_option || "day";
}

const HAHITANTSOA_AMENDMENT_REASONS = [
  "Ajustement du nombre d'invités / convives",
  "Changement de formule horaire / prolongation de nuit",
  "Bascule du type de location (logistique / nue)",
  "Ajout ou modification de prestations et scénographies",
  "Ajustement des quantités de matériels & articles",
  "Révision des conditions tarifaires négociées",
  "Autre motif administratif / logistique",
];

const AMENDMENT_APPLICANTS = [
  { value: "client", label: "Client (demandeur principal)" },
  { value: "regie", label: "Régie Hahitantsoa (organisation)" },
  { value: "direction", label: "Direction commerciale" },
  { value: "logistique", label: "Équipe logistique & installation" },
];

export default function HahitantsoaEventDraftDetailPage({ onNavigate, param, onBack, onResolveRouteHeader }: Props) {
  const auth = useOptionalAuth();
  const user = auth?.state.status === "authenticated" ? auth.state.user : null;
  const caps = user ? capabilitiesForUser(user) : null;
  const canSensitiveWrite = caps ? caps.canSensitiveWrite : true;
  const canWriteFinancials = caps ? (caps.canManageFinance || caps.canSensitiveWrite) : true;

  const [draft, setDraft] = useState<HahitantsoaEventDraft | null>(null);
  const [contractWorkflow, setContractWorkflow] = useState<{ initial_proposal_enabled: boolean; has_bound_contract: boolean } | null>(null);
  const [signatureRefreshKey, setSignatureRefreshKey] = useState(0);
  const [revisionRefreshKey, setRevisionRefreshKey] = useState(0);
  const [customer, setCustomer] = useState<Customer | null>(null);
  const [preflight, setPreflight] = useState<HahitantsoaEventDraftConfirmationPreflight | null>(null);
  const [documents, setDocuments] = useState<DocumentInstance[]>([]);
  const [payments, setPayments] = useState<Payment[]>([]);
  const [amendments, setAmendments] = useState<HahitantsoaEventDraftAmendmentRequest[]>([]);
  const [closeoutSummary, setCloseoutSummary] = useState<HahitantsoaEventCloseoutSummary | null>(null);
  const [lifecycleSummary, setLifecycleSummary] = useState<LifecycleSummary | null>(null);
  const [lifecycleError, setLifecycleError] = useState(false);
  const [activeTab, setActiveTab] = useState<HahitantsoaActiveTab>("contrat");
  const [previewModal, setPreviewModal] = useState<PreviewModalState>(null);
  const [showProformaHistoryModal, setShowProformaHistoryModal] = useState(false);
  const [liveEditorState, setLiveEditorState] = useState<{
    isOpen: boolean;
    documentInstanceId: string;
    title: string;
    templateKey: string;
  } | null>(null);

  // Conflict management states
  const [conflictedWithEvent, setConflictedWithEvent] = useState<HahitantsoaEventDraft | null>(null);
  const [competingDrafts, setCompetingDrafts] = useState<HahitantsoaEventDraft[]>([]);
  const [showConflictModal, setShowConflictModal] = useState(false);
  const [conflictModalTarget, setConflictModalTarget] = useState<ConflictResolutionTarget | null>(null);
  const [conflictModalTab, setConflictModalTab] = useState<"reschedule" | "waitlist" | "cancel">("reschedule");

  // Form states
  const [signatureExceptionReason, setSignatureExceptionReason] = useState("");
  const [depositAmount, setDepositAmount] = useState("");
  const [paymentMethod, setPaymentMethod] = useState<PaymentMethod>("cash");
  const [paymentNotes, setPaymentNotes] = useState("");
  const [paymentKindSelection, setPaymentKindSelection] = useState<"deposit" | "installment_1" | "installment_2" | "caution" | "night_security">("deposit");
  const [showPaymentModal, setShowPaymentModal] = useState(false);
  const [modalError, setModalError] = useState<string | null>(null);

  // Cancellation modal states (Force Majeure)
  const [showCancelModal, setShowCancelModal] = useState(false);
  const [cancellationReason, setCancellationReason] = useState("");
  const [cancelError, setCancelError] = useState<string | null>(null);

  // Amendment Studio states (5-step interactive wizard following exact app parcours)
  const [showAmendmentModal, setShowAmendmentModal] = useState(false);
  const [amendmentStep, setAmendmentStep] = useState<1 | 2 | 3 | 4 | 5>(1);
  const [correctiveAmendment, setCorrectiveAmendment] = useState(false);
  const amendmentSubmission = useRef(false);
  const [amendmentReason, setAmendmentReason] = useState("");
  const [amendmentReasonSelect, setAmendmentReasonSelect] = useState("");
  const [amendmentApplicant, setAmendmentApplicant] = useState("client");
  const [amendmentNotes, setAmendmentNotes] = useState("");

  // Real app data for Hahitantsoa
  const [venues, setVenues] = useState<HahitantsoaVenue[]>([]);
  const [services, setServices] = useState<HahitantsoaService[]>([]);
  const [commercialTerms, setCommercialTerms] = useState<HahitantsoaCommercialTerms | null>(null);
  const [packages, setPackages] = useState<MaterialPackage[]>([]);
  const [catalogItems, setCatalogItems] = useState<InventoryItem[]>([]);
  const [catalogSearch, setCatalogSearch] = useState("");
  const [serviceCategoryFilter, setServiceCategoryFilter] = useState("all");
  const [catalogCategoryFilter, setCatalogCategoryFilter] = useState("all");

  // Custom service form states (Prestations sur-mesure / libres ex: Sol en gazon)
  const [showCustomServiceForm, setShowCustomServiceForm] = useState(false);
  const [customServiceName, setCustomServiceName] = useState("");
  const [customServiceCategory, setCustomServiceCategory] = useState("technical_facility");
  const [customServiceQty, setCustomServiceQty] = useState(1);
  const [customServicePrice, setCustomServicePrice] = useState(0);
  const [customServiceUnitLabel, setCustomServiceUnitLabel] = useState("prestation");

  // Step 2: Formule horaire, convives, type de location, lieu, tarifs de base
  const [amendmentDurationOption, setAmendmentDurationOption] = useState<HahitantsoaDurationOption>("day");
  const [amendmentRentalType, setAmendmentRentalType] = useState<"Location nue" | "Location + logistique">("Location nue");
  const [amendmentGuestCount, setAmendmentGuestCount] = useState(1);
  const [amendmentVenueName, setAmendmentVenueName] = useState("");
  const [amendmentVenuePrice, setAmendmentVenuePrice] = useState(0);
  const [amendmentLocationDetails, setAmendmentLocationDetails] = useState("");

  // Step 3: Prestations & Services scénographiques
  const [amendmentSelectedServices, setAmendmentSelectedServices] = useState<
    Array<{
      id: string;
      name: string;
      price: number;
      quantity: number;
      unit_label?: string;
      category?: string;
    }>
  >([]);
  const [amendmentServiceNotes, setAmendmentServiceNotes] = useState("");

  // Step 4: Matériels & Articles
  const [amendmentQuantities, setAmendmentQuantities] = useState<Record<string, number>>({});
  const [amendmentAddedLines, setAmendmentAddedLines] = useState<
    Array<{
      inventory_item_id: string;
      inventory_item_name: string;
      inventory_item_kind: "material" | "article" | "material_pack";
      quantity: number;
      unit_rental_price: number;
      notes: string;
    }>
  >([]);
  const [autoApplyAmendment, setAutoApplyAmendment] = useState(true);

  // Operational states for logistics
  const [prepCheckedItems, setPrepCheckedItems] = useState<Record<string, boolean>>({});
  const [returnCheckedItems, setReturnCheckedItems] = useState<Record<string, { returned: number; status: "conforme" | "degrade" | "manquant" }>>({});
  const [breakageDeductions, setBreakageDeductions] = useState<Record<string, { qty: number; unitCost: number; notes: string }>>({});
  const [returnOperations, setReturnOperations] = useState<InventoryReturnOperation[]>([]);
  const [damageSettlements, setDamageSettlements] = useState<InventoryDamageLossSettlement[]>([]);
  const [damageSettlementExecutions, setDamageSettlementExecutions] = useState<InventoryDamageLossSettlementExecution[]>([]);

  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [showSummaryBreakdown, setShowSummaryBreakdown] = useState(false);

  // Reference modification modal states
  const [showEditRefModal, setShowEditRefModal] = useState(false);
  const [editRefInput, setEditRefInput] = useState("");
  const [editRefLoading, setEditRefLoading] = useState(false);
  const [editRefError, setEditRefError] = useState<string | null>(null);

  const handleUpdateReference = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft) return;
    const trimmed = editRefInput.trim();
    if (!trimmed) {
      setEditRefError("Veuillez renseigner une référence valide.");
      return;
    }
    setEditRefLoading(true);
    setEditRefError(null);
    try {
      const updated = await updateHahitantsoaEventDraftPublicReference(draft.id, trimmed);
      setDraft(updated);
      setShowEditRefModal(false);
      setActionNotice(`Numéro de dossier mis à jour : ${updated.public_reference}`);
      setTimeout(() => setActionNotice(null), 4000);
      try {
        const instances = await getHahitantsoaEventDraftDocumentInstances(draft.id);
        setDocuments(instances);
      } catch {}
    } catch (err: any) {
      setEditRefError(err?.message || "Erreur lors de la modification de la référence.");
    } finally {
      setEditRefLoading(false);
    }
  };

  const depositRecordingKeyRef = useRef<string | null>(null);
  const closeoutKeyRef = useRef<string | null>(null);

  const toConflictTarget = useCallback((targetDraft: HahitantsoaEventDraft, conflictingWithRef?: string, conflictingWithName?: string): ConflictResolutionTarget => {
    return {
      id: targetDraft.id,
      category: "hahitantsoa",
      title: targetDraft.event_name || targetDraft.public_reference,
      customerName: targetDraft.customer_display_name || "Client",
      startAt: targetDraft.start_at,
      endAt: targetDraft.end_at,
      location: targetDraft.venue_name || "Salle principale",
      conflictingWith: conflictingWithRef,
      conflictingWithEventName: conflictingWithName,
      raw: targetDraft,
    };
  }, []);

  const load = useCallback(async () => {
    if (!param) {
      setError("Aucun identifiant de dossier Hahitantsoa fourni.");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const eventDraft = await getHahitantsoaEventDraft(param);
      setDraft(eventDraft);

      // Load parallel details
      const [
        nextPreflight,
        nextDocuments,
        nextPayments,
        allDrafts,
        allReturns,
        allSettlements,
        allExecutions,
        allItems,
        terms,
      ] = await Promise.all([
        getHahitantsoaEventDraftConfirmationPreflight(param).catch(() => null),
        getHahitantsoaEventDraftDocumentInstances(param).catch(() => []),
        getHahitantsoaEventDraftPayments(param).catch(() => []),
        getHahitantsoaEventDrafts().catch(() => [] as HahitantsoaEventDraft[]),
        getReturnOperations().catch(() => [] as InventoryReturnOperation[]),
        getDamageLossSettlements().catch(() => [] as InventoryDamageLossSettlement[]),
        getDamageLossSettlementExecutions().catch(() => [] as InventoryDamageLossSettlementExecution[]),
        getInventoryItems().catch(() => [] as InventoryItem[]),
        getHahitantsoaCommercialTerms().catch(() => null),
      ]);

      setPreflight(nextPreflight);
      setDocuments(nextDocuments);
      setPayments(nextPayments);
      setCatalogItems(allItems);
      if (terms) {
        setCommercialTerms(terms);
      }

      const draftReturns = allReturns.filter((r) => r.hahitantsoa_event_draft === param);
      setReturnOperations(draftReturns);
      const draftReturnIds = new Set(draftReturns.map((r) => r.id));
      const draftSettlements = allSettlements.filter((s) => draftReturnIds.has(s.return_operation));
      setDamageSettlements(draftSettlements);
      const draftSettlementIds = new Set(draftSettlements.map((s) => s.id));
      setDamageSettlementExecutions(allExecutions.filter((e) => draftSettlementIds.has(e.settlement)));

      // Conflict detection for current draft
      const draftVenue = (eventDraft.venue_name || "Salle principale").trim().toLowerCase();
      const draftStart = new Date(eventDraft.start_at);
      const draftEnd = new Date(eventDraft.end_at);

      if (eventDraft.status !== "confirmed") {
        const conflict = allDrafts.find((other) => {
          if (other.id === eventDraft.id || other.status !== "confirmed") return false;
          const otherVenue = (other.venue_name || "Salle principale").trim().toLowerCase();
          const oStart = new Date(other.start_at);
          const oEnd = new Date(other.end_at);
          return otherVenue === draftVenue && oStart < draftEnd && oEnd > draftStart;
        });
        setConflictedWithEvent(conflict || null);
        setCompetingDrafts([]);
      } else {
        const competing = allDrafts.filter((other) => {
          if (other.id === eventDraft.id || other.status === "confirmed") return false;
          const otherVenue = (other.venue_name || "Salle principale").trim().toLowerCase();
          const oStart = new Date(other.start_at);
          const oEnd = new Date(other.end_at);
          return otherVenue === draftVenue && oStart < draftEnd && oEnd > draftStart;
        });
        setConflictedWithEvent(null);
        setCompetingDrafts(competing);
      }

      // Customer details
      if (eventDraft.customer_id) {
        try {
          const cust = await getCustomer(eventDraft.customer_id);
          setCustomer(cust);
        } catch {
          setCustomer(null);
        }
      }

      // Amendments
      try {
        const nextAmendments = await getHahitantsoaEventDraftAmendmentRequests(param);
        setAmendments(nextAmendments);
      } catch {
        setAmendments([]);
      }

      // Lifecycle
      try {
        const nextLifecycle = await getHahitantsoaEventDraftLifecycle(param);
        setLifecycleSummary(nextLifecycle);
        setLifecycleError(false);
      } catch {
        setLifecycleSummary(null);
        setLifecycleError(true);
      }

      // Closeout
      if (eventDraft.status === "confirmed") {
        try {
          const summary = await getHahitantsoaEventDraftCloseoutSummary(param);
          setCloseoutSummary(summary);
        } catch {
          setCloseoutSummary(null);
        }
      } else {
        setCloseoutSummary(null);
      }

      // Default deposit amount calculation
      setDepositAmount((current) => {
        if (current) return current;
        const requiredAmount = Number(eventDraft.required_deposit_amount || "0");
        const confirmedAmount = nextPayments
          .filter((p) => p.payment_kind === "deposit" && (p.payment_status === "confirmed" || p.payment_status === "reconciled"))
          .reduce((total, p) => total + Number(p.amount), 0);
        return Math.max(requiredAmount - confirmedAmount, 0).toFixed(2);
      });
    } catch (err) {
      setError(errorMessage(err, "Erreur lors du chargement du dossier Hahitantsoa."));
    } finally {
      setLoading(false);
    }
  }, [param]);

  useEffect(() => {
    void load();
  }, [load]);
  const refreshEpoch = useRef(0);
  const applicationRefresh = useRef<AbortSignal | null>(null);
  useEffect(() => () => { refreshEpoch.current++; applicationRefresh.current = null; }, [param]);

  const refreshDossierFacts = async (signal: AbortSignal, strict = false, expected?: AppliedRevisionExpectation) => {
    if (!param || signal.aborted) return;
    if (!strict && applicationRefresh.current) return;
    const epoch = ++refreshEpoch.current;
    if (strict) applicationRefresh.current = signal;
    const read = <T,>(request: Promise<T>) => strict ? request : optionalLiveRead(request);
    try {
      const revisionBefore = strict ? (await getContractWorkflow("hahitantsoa", param, signal)).effective_revision : null;
      const current = await getHahitantsoaEventDraft(param, signal);
      const [nextDocuments, nextPayments, nextPreflight, nextLifecycle, summary, returns, settlements, executions, nextAmendments] = await Promise.all([
        read(getHahitantsoaEventDraftDocumentInstances(param, signal)),
        read(getHahitantsoaEventDraftPayments(param, signal)),
        read(getHahitantsoaEventDraftConfirmationPreflight(param, signal)),
        read(getHahitantsoaEventDraftLifecycle(param, signal)),
        current.status === "confirmed" ? optionalLiveRead(getHahitantsoaEventDraftCloseoutSummary(param, signal)) : Promise.resolve(null),
        optionalLiveRead(getReturnOperations(signal)),
        optionalLiveRead(getDamageLossSettlements(signal)),
        optionalLiveRead(getDamageLossSettlementExecutions(undefined, signal)),
        read(getHahitantsoaEventDraftAmendmentRequests(param, signal)),
      ]);
      if (strict) {
        const latest = await getHahitantsoaEventDraft(param, signal);
        const revisionAfter = (await getContractWorkflow("hahitantsoa", param, signal)).effective_revision;
        if (!nextDocuments || current.id !== param || latest.id !== param || !current.updated_at ||
            current.updated_at !== latest.updated_at ||
            !hasAppliedRevision(nextDocuments, "hahitantsoa", param, expected, revisionBefore, revisionAfter)) {
          throw new Error("Révision appliquée ou données du dossier non vérifiables après actualisation.");
        }
      }
      if (signal.aborted || epoch !== refreshEpoch.current) {
        if (strict) throw new Error("Actualisation remplacée ou annulée.");
        return;
      }
      const draftReturns = (returns ?? []).filter((item) => item.hahitantsoa_event_draft === param);
      const returnIds = new Set(draftReturns.map((item) => item.id));
      const draftSettlements = (settlements ?? []).filter((item) => returnIds.has(item.return_operation));
      const settlementIds = new Set(draftSettlements.map((item) => item.id));
      setReturnOperations(draftReturns);
      setDamageSettlements(draftSettlements);
      setDamageSettlementExecutions((executions ?? []).filter((item) => settlementIds.has(item.settlement)));
      setCloseoutSummary(summary);
      setDraft(current);
      setDocuments(nextDocuments ?? []);
      setAmendments(nextAmendments ?? []);
      setPayments(nextPayments ?? []);
      setPreflight(nextPreflight);
      setLifecycleSummary(nextLifecycle);
      setLifecycleError(!nextLifecycle);
    } finally {
      if (strict && applicationRefresh.current === signal) applicationRefresh.current = null;
    }
  };
  useLiveRefresh((signal) => refreshDossierFacts(signal), param ?? "", Boolean(draft && draft.id === param && !loading));

  const recordDeposit = async () => {
    if (!param) return;
    const amount = Number(depositAmount);
    if (!Number.isFinite(amount) || amount <= 0) {
      setError("Saisissez un montant de paiement supérieur à zéro.");
      return;
    }
    setBusy("deposit");
    setError(null);
    setActionNotice(null);
    const idempotencyKey = depositRecordingKeyRef.current ?? crypto.randomUUID();
    depositRecordingKeyRef.current = idempotencyKey;
    try {
      const result = await recordConfirmedDeposit({
        hahitantsoa_event_draft: param,
        payment_method: paymentMethod || "cash",
        amount: amount.toFixed(2),
        notes: paymentNotes || `Versement (${paymentKindSelection}) enregistré depuis le dossier Hahitantsoa.`,
        idempotency_key: idempotencyKey,
      });
      depositRecordingKeyRef.current = null;
      setDepositAmount("");
      setPaymentNotes("");
      setShowPaymentModal(false);
      setActionNotice(result.replayed ? "Le paiement déjà enregistré a été repris sans doublon." : "Paiement enregistré et confirmé avec succès.");
      await load();
    } catch (err) {
      setError(errorMessage(err, "Impossible d'enregistrer le paiement."));
    } finally {
      setBusy(null);
    }
  };

  const markContractSigned = async () => {
    if (!param) return;
    if (!canSensitiveWrite) {
      setError("Action non autorisée : la signature de contrat est réservée au pôle commercial.");
      return;
    }
    setBusy("contract");
    setError(null);
    setActionNotice(null);
    try {
      await markHahitantsoaEventDraftContractSigned(param);
      setActionNotice("Le contrat a été marqué comme signé.");
      await load();
    } catch (err) {
      setError(errorMessage(err, "Impossible de marquer le contrat comme signé."));
    } finally {
      setBusy(null);
    }
  };

  const markExistingDepositReceived = async () => {
    if (!param) return;
    if (!canWriteFinancials) {
      setError("Action non autorisée : permissions financières requises.");
      return;
    }
    setBusy("existing-deposit");
    setError(null);
    setActionNotice(null);
    try {
      await markHahitantsoaEventDraftRequiredDepositReceived(param);
      setActionNotice("Le versement déjà confirmé a été rattaché au dossier.");
      await load();
    } catch (err) {
      setError(errorMessage(err, "Impossible de rattacher le versement déjà confirmé."));
    } finally {
      setBusy(null);
    }
  };

  const confirmDraft = async () => {
    if (!param) return;
    if (!canSensitiveWrite) {
      setError("Action non autorisée : la confirmation de réservation est réservée au pôle commercial.");
      return;
    }
    setBusy("confirm");
    setError(null);
    setActionNotice(null);
    try {
      await confirmHahitantsoaEventDraft(param);
      setActionNotice("Le dossier Hahitantsoa est confirmé avec succès.");
      await load();
    } catch (err) {
      setError(errorMessage(err, "Impossible de confirmer le dossier Hahitantsoa."));
    } finally {
      setBusy(null);
    }
  };

  const handleCancelEvent = async () => {
    if (!param) return;
    if (!canSensitiveWrite) {
      setCancelError("Action non autorisée : l'annulation d'événement est réservée au pôle commercial.");
      return;
    }
    const trimmed = cancellationReason.trim();
    if (trimmed.length < 15) {
      setCancelError("Le motif d'annulation de force majeure doit comporter au moins 15 caractères.");
      return;
    }
    setBusy("cancel");
    setCancelError(null);
    setError(null);
    setActionNotice(null);
    try {
      await cancelHahitantsoaEventDraft(param, trimmed);
      setActionNotice("L'événement a été annulé conformément aux conditions contractuelles de force majeure.");
      setShowCancelModal(false);
      setCancellationReason("");
      await load();
    } catch (err) {
      setCancelError(errorMessage(err, "Impossible d'annuler l'événement."));
    } finally {
      setBusy(null);
    }
  };

  const handleResumeDraft = async () => {
    if (!param) return;
    setBusy("resume");
    setError(null);
    setActionNotice(null);
    try {
      await resumeHahitantsoaEventDraft(param);
      setActionNotice("Le dossier a été réactivé avec succès.");
      await load();
    } catch (err) {
      setError(errorMessage(err, "Impossible de réactiver le dossier."));
    } finally {
      setBusy(null);
    }
  };

  const closeoutDraft = async () => {
    if (!param || closeoutSummary?.closeout_status === "closed") return;
    if (closeoutSummary?.signature_exception_required && !signatureExceptionReason.trim()) {
      setError("Indiquez le motif durable de l'exception de signature avant de clôturer.");
      return;
    }
    setBusy("closeout");
    setError(null);
    setActionNotice(null);
    const idempotencyKey = closeoutKeyRef.current ?? crypto.randomUUID();
    closeoutKeyRef.current = idempotencyKey;
    try {
      const summary = await closeHahitantsoaEventDraft(param, idempotencyKey, signatureExceptionReason.trim());
      closeoutKeyRef.current = null;
      setCloseoutSummary(summary);
      setActionNotice(summary.replayed ? "La clôture déjà enregistrée a été rechargée." : "Le dossier événement est clôturé avec succès.");
      await load();
    } catch (err) {
      setError(errorMessage(err, "Le dossier n'est pas encore prêt pour la clôture."));
    } finally {
      setBusy(null);
    }
  };

  const generateDocument = async (templateKey: string, label: string) => {
    if (!param) return;
    if (templateKey === "hahitantsoa.invoice.v1" && remainingTotalAmount > 0) {
      setError("La facture définitive ne peut être émise tant que le dossier n'est pas intégralement soldé.");
      return;
    }
    if (templateKey === "hahitantsoa.delivery_note.v1" && (!hasIssuedInvoice || remainingTotalAmount > 0 || (draft?.commercial_status ?? draft?.status) !== "confirmed")) {
      setError("Le bon de livraison nécessite une réservation confirmée, intégralement soldée et une facture émise.");
      return;
    }
    setBusy(`generate-${templateKey}`);
    setError(null);
    setActionNotice(null);
    try {
      if (templateKey === "hahitantsoa.contract.v1") {
        const result = await generateInitialContractRespectingWorkflow({
          scope: "hahitantsoa",
          dossierId: param,
          documents,
          legacyGenerate: async () => {
            const doc = await createHahitantsoaEventDraftDocumentInstance(param, { template_key: templateKey });
            await generateHahitantsoaEventDraftDocumentInstance(param, doc.id);
            await generateHahitantsoaEventDraftDocumentInstancePdf(param, doc.id);
            return doc;
          },
        });
        if (result.mode === "versioned") {
          setActionNotice("Contrat officiel généré et prêt pour signature (TitanSign ou scan papier).");
          setSignatureRefreshKey((value) => value + 1);
          await load();
          return;
        }
        setActionNotice(`${label} généré avec succès.`);
        await load();
        setPreviewModal({
          title: label,
          documentInstanceId: result.document.id,
          templateKey,
        });
        return;
      }
      const doc = await createHahitantsoaEventDraftDocumentInstance(param, { template_key: templateKey });
      await generateHahitantsoaEventDraftDocumentInstance(param, doc.id);
      await generateHahitantsoaEventDraftDocumentInstancePdf(param, doc.id);
      setActionNotice(`${label} généré avec succès.`);
      await load();
      setPreviewModal({
        title: label,
        documentInstanceId: doc.id,
        templateKey,
      });
    } catch (err) {
      setError(errorMessage(err, `Impossible de générer ${label}.`));
    } finally {
      setBusy(null);
    }
  };

  const handleOpenLiveEditor = async (templateKey: string, label: string) => {
    if (!param) return;
    let targetInstance = docMap.get(templateKey);
    if (!targetInstance || (targetInstance.status !== "generated" && targetInstance.status !== "issued")) {
      setBusy(`generate-${templateKey}`);
      setError(null);
      setActionNotice(null);
      try {
        const doc = await createHahitantsoaEventDraftDocumentInstance(param, { template_key: templateKey });
        await generateHahitantsoaEventDraftDocumentInstance(param, doc.id);
        await generateHahitantsoaEventDraftDocumentInstancePdf(param, doc.id);
        setActionNotice(`${label} généré avec succès.`);
        await load();
        targetInstance = doc;
      } catch (err) {
        setError(errorMessage(err, `Impossible de générer ${label}.`));
        return;
      } finally {
        setBusy(null);
      }
    }

    setLiveEditorState({
      isOpen: true,
      documentInstanceId: targetInstance.id,
      title: label,
      templateKey,
    });
  };

  // Financial calculations
  const totalDossierAmount = useMemo(() => {
    const fromSchedule = Number(draft?.payment_schedule?.total_amount);
    if (fromSchedule && !isNaN(fromSchedule) && fromSchedule > 0) return fromSchedule;
    const fromDraft = Number(draft?.total_amount);
    if (fromDraft && !isNaN(fromDraft) && fromDraft > 0) return fromDraft;
    const spaceAmount = Number(draft?.space_rental_amount || 0);
    const linesAmount = (draft?.lines || []).reduce(
      (sum, l) => sum + Number(l.total_price || 0),
      0,
    );
    const sum = spaceAmount + linesAmount;
    return sum > 0 ? sum : 0;
  }, [draft]);

  // Exact Article 5 deposit calculation: 1 000 000 Ar for bare rental, 1 500 000 Ar for logistics rental
  const requiredDepositAmount = useMemo(() => {
    const fromSchedule = Number(draft?.payment_schedule?.deposit_amount);
    if (fromSchedule && !isNaN(fromSchedule) && fromSchedule > 0) return fromSchedule;
    const fromDraft = Number(draft?.required_deposit_amount);
    if (fromDraft && !isNaN(fromDraft) && fromDraft > 0) return fromDraft;
    const rentalTypeStr = String(draft?.rental_type || "").toLowerCase();
    if (rentalTypeStr.includes("logistic")) {
      return 1500000;
    }
    return 1000000;
  }, [draft]);

  // Caution (Escrow guarantee deposit) - Article 7: from terms or draft, fallback to 500 000 Ar
  const cautionAmount = useMemo(() => {
    const fromDraft = Number((draft as any)?.caution_amount);
    if (fromDraft && !isNaN(fromDraft) && fromDraft > 0) return fromDraft;
    const fromTerms = Number(commercialTerms?.caution_amount);
    if (fromTerms && !isNaN(fromTerms) && fromTerms > 0) return fromTerms;
    return 500000;
  }, [draft, commercialTerms]);

  const bareRentalItems: BareRentalCompositionItem[] = useMemo(() => {
    if (draft?.bare_rental_composition && draft.bare_rental_composition.length > 0) {
      return draft.bare_rental_composition;
    }
    if (commercialTerms?.bare_rental_composition && commercialTerms.bare_rental_composition.length > 0) {
      return commercialTerms.bare_rental_composition;
    }
    return DEFAULT_BARE_RENTAL_COMPOSITION;
  }, [draft?.bare_rental_composition, commercialTerms?.bare_rental_composition]);

  const cautionPaidAmount = useMemo(() => {
    return payments
      .filter(
        (p) =>
          p.payment_kind === "caution" &&
          (p.payment_status === "confirmed" || p.payment_status === "reconciled" || !p.payment_status),
      )
      .reduce((sum, p) => sum + Number(p.amount || 0), 0);
  }, [payments]);

  const cautionReceiptPayment = useMemo(() => {
    return payments.find(
      (p) =>
        p.payment_kind === "caution" &&
        (p.payment_status === "confirmed" || p.payment_status === "reconciled" || !p.payment_status),
    );
  }, [payments]);

  // Total paid for rent/services only (excluding caution so rent isn't artificially inflated)
  const totalPaidAmount = useMemo(() => {
    const fromPayments = payments
      .filter(
        (p) =>
          ["deposit", "date_reservation", "balance", "night_security"].includes(p.payment_kind) &&
          (p.payment_status === "confirmed" || p.payment_status === "reconciled"),
      )
      .reduce((sum, p) => sum + Number(p.amount || 0), 0);
    return fromPayments > 0 ? fromPayments : 0;
  }, [payments]);

  const confirmedDepositAmount = useMemo(() => {
    const depPayments = payments
      .filter(
        (p) =>
          p.payment_kind === "deposit" &&
          (p.payment_status === "confirmed" || p.payment_status === "reconciled" || !p.payment_status),
      )
      .reduce((sum, p) => sum + Number(p.amount || 0), 0);
    if (depPayments > 0) return depPayments;
    return Math.min(totalPaidAmount, requiredDepositAmount);
  }, [payments, totalPaidAmount, requiredDepositAmount]);

  const depositShortfall = Math.max(0, requiredDepositAmount - confirmedDepositAmount);
  const remainingDepositAmount = Math.max(requiredDepositAmount - totalPaidAmount, 0);
  const remainingTotalAmount = Math.max(totalDossierAmount - totalPaidAmount, 0);

  const isVersionedSignatureRequired = Boolean(
    contractWorkflow?.has_bound_contract || contractWorkflow?.initial_proposal_enabled,
  );
  useEffect(() => {
    if (!param) return;
    let active = true;
    void getContractWorkflow("hahitantsoa", param)
      .then((wf) => { if (active) setContractWorkflow(wf); })
      .catch(() => { if (active) setContractWorkflow(null); });
    return () => { active = false; };
  }, [param, documents.length, signatureRefreshKey]);

  const effectiveSchedule = useMemo(() => {
    if (draft?.payment_schedule) {
      return draft.payment_schedule;
    }
    if (totalDossierAmount <= 0) return null;
    const dep = Math.min(requiredDepositAmount, totalDossierAmount);
    const rem = Math.max(0, totalDossierAmount - dep);
    const inst1 = Math.round(rem * 0.5);
    const inst2 = Math.max(0, rem - inst1);
    return {
      space_rental_amount: String(draft?.space_rental_amount || 0),
      logistics_amount: String((draft as any)?.logistics_amount || "0.00"),
      total_amount: String(totalDossierAmount),
      deposit_amount: String(dep),
      first_installment_amount: String(inst1),
      first_installment_due_on: draft?.start_at
        ? (() => {
            const eventDate = new Date(draft.start_at);
            const year = eventDate.getUTCFullYear();
            const month = eventDate.getUTCMonth();
            const targetYear = month === 0 ? year - 1 : year;
            const targetMonth = month === 0 ? 11 : month - 1;
            const maxDay = new Date(Date.UTC(targetYear, targetMonth + 1, 0)).getUTCDate();
            const day = Math.min(eventDate.getUTCDate(), maxDay);
            return new Date(Date.UTC(targetYear, targetMonth, day)).toISOString().slice(0, 10);
          })()
        : "",
      second_installment_amount: String(inst2),
      second_installment_due_on: draft?.start_at
        ? new Date(new Date(draft.start_at).getTime() - 10 * 24 * 3600 * 1000)
            .toISOString()
            .slice(0, 10)
        : "",
      remaining_after_deposit: String(rem),
    };
  }, [draft, totalDossierAmount, requiredDepositAmount]);

  // Waterfall installment distribution
  const depositTarget = Number(effectiveSchedule?.deposit_amount || requiredDepositAmount || 0);
  const firstInstallmentTarget = Number(
    effectiveSchedule?.first_installment_amount || (totalDossierAmount > 0 ? Math.round(totalDossierAmount * 0.25) : 0),
  );
  const secondInstallmentTarget = Number(
    effectiveSchedule?.second_installment_amount ||
      (totalDossierAmount > 0 ? Math.max(0, totalDossierAmount - depositTarget - firstInstallmentTarget) : 0),
  );

  const depositPaid = Math.min(totalPaidAmount, depositTarget);
  const firstInstallmentPaid = Math.min(Math.max(totalPaidAmount - depositTarget, 0), firstInstallmentTarget);
  const secondInstallmentPaid = Math.min(
    Math.max(totalPaidAmount - depositTarget - firstInstallmentTarget, 0),
    secondInstallmentTarget,
  );

  // Caution calculation: 1 000 000 Ar standard


  const openAmendmentModal = async () => {
    if (!draft) return;
    setModalError(null);
    setCorrectiveAmendment(false);
    setAmendmentStep(1);
    setAmendmentReason("");
    setAmendmentReasonSelect("");
    setAmendmentApplicant("client");
    setAmendmentNotes("");

    const rentalTypeStr =
      draft.rental_type === "logistics"
        ? "Location + logistique"
        : "Location nue";
    setAmendmentRentalType(rentalTypeStr);
    setAmendmentGuestCount(draft.guest_count ?? 1);
    setAmendmentVenueName(draft.venue_name || "");
    setAmendmentVenuePrice(Number(draft.space_rental_amount) || 0);
    setAmendmentLocationDetails(draft.location_details || "");
    setAmendmentServiceNotes("");

    setAmendmentDurationOption(currentHahitantsoaDurationOption(draft));

    const quantities: Record<string, number> = {};
    (draft.lines || []).forEach((l) => {
      quantities[l.id] = l.quantity;
    });
    setAmendmentQuantities(quantities);
    const { selectedServices: initialServices, remainingNotes: initialNotes } = parseHahitantsoaServiceNotes(
      draft.service_notes,
      services,
    );
    setAmendmentSelectedServices(initialServices);
    setAmendmentServiceNotes(initialNotes);
    setServiceCategoryFilter("all");
    setCatalogCategoryFilter("all");
    setCatalogSearch("");
    setShowCustomServiceForm(false);
    setCustomServiceName("");
    setCustomServiceQty(1);
    setCustomServicePrice(0);
    setAutoApplyAmendment(true);
    setShowAmendmentModal(true);

    try {
      const [apiVenues, apiServices, apiTerms, apiPacks, apiItems] = await Promise.all([
        getHahitantsoaVenues().catch(() => []),
        getHahitantsoaServices().catch(() => []),
        getHahitantsoaCommercialTerms().catch(() => null),
        getMaterialPackages().catch(() => []),
        getInventoryItems().catch(() => []),
      ]);
      setVenues(apiVenues);
      setServices(apiServices);
      setCommercialTerms(apiTerms);
      setPackages(apiPacks);
      setCatalogItems(apiItems);

      let baseVenue = Number(draft.space_rental_amount) || 0;
      if (baseVenue <= 0) {
        const matchedVenue = apiVenues.find((v) => v.name === draft.venue_name);
        if (matchedVenue && matchedVenue.price) {
          baseVenue = matchedVenue.price;
        } else if (apiTerms && apiTerms.base_space_rental_amount) {
          baseVenue = Number(apiTerms.base_space_rental_amount);
        }
      }
      setAmendmentVenuePrice(baseVenue);

      const { selectedServices: parsedServices, remainingNotes } = parseHahitantsoaServiceNotes(
        draft.service_notes,
        apiServices,
      );
      setAmendmentSelectedServices((current) => {
        if (current.length === 0 && parsedServices.length > 0) {
          return parsedServices;
        }
        return current;
      });
      setAmendmentServiceNotes((current) => (current === initialNotes ? remainingNotes : current));
    } catch {
      // Keep fallbacks
    }
  };

  const filteredCatalogItems = useMemo(() => {
    const q = catalogSearch.trim().toLowerCase();
    return catalogItems.filter((item) => {
      const matchesSearch =
        !q ||
        item.name.toLowerCase().includes(q) ||
        (item.description && item.description.toLowerCase().includes(q)) ||
        item.kind.toLowerCase().includes(q) ||
        (item.section && item.section.toLowerCase().includes(q));

      const itemCategory = (item.section || item.kind || "").toLowerCase();
      const itemName = item.name.toLowerCase();
      let matchesCategory = true;
      if (catalogCategoryFilter === "furniture") {
        matchesCategory =
          itemCategory.includes("furniture") ||
          itemCategory.includes("mobilier") ||
          item.kind === "material" ||
          itemName.includes("table") ||
          itemName.includes("chaise") ||
          itemName.includes("fauteuil") ||
          itemName.includes("canap");
      } else if (catalogCategoryFilter === "tableware") {
        matchesCategory =
          itemCategory.includes("tableware") ||
          itemCategory.includes("vaisselle") ||
          item.kind === "article" ||
          itemName.includes("verre") ||
          itemName.includes("assiette") ||
          itemName.includes("fourchette") ||
          itemName.includes("couteau") ||
          itemName.includes("cuill") ||
          itemName.includes("plat");
      } else if (catalogCategoryFilter === "linen") {
        matchesCategory =
          itemCategory.includes("linen") ||
          itemCategory.includes("nappe") ||
          itemCategory.includes("textile") ||
          itemName.includes("nappe") ||
          itemName.includes("serviette") ||
          itemName.includes("chemin de table") ||
          itemName.includes("housse");
      } else if (catalogCategoryFilter === "tent") {
        matchesCategory =
          itemCategory.includes("tent") ||
          itemCategory.includes("tente") ||
          itemCategory.includes("structure") ||
          itemName.includes("tente") ||
          itemName.includes("chapiteau") ||
          itemName.includes("barnum") ||
          itemName.includes("tonnelle");
      } else if (catalogCategoryFilter === "pack") {
        matchesCategory = item.kind === "material_pack" || itemName.includes("pack");
      }

      return matchesSearch && matchesCategory;
    });
  }, [catalogItems, catalogSearch, catalogCategoryFilter]);

  const amendmentFinancialPreview = useMemo(() => {
    const includedGuests = Number(commercialTerms?.included_guest_count ?? amendmentGuestCount);
    const excessGuestRate = Number(commercialTerms?.excess_guest_amount ?? 0);
    const excessGuestsCount = Math.max(Number(amendmentGuestCount || 0) - includedGuests, 0);
    const excessGuestsTotal = excessGuestsCount * excessGuestRate;

    const baseVenuePrice = Number(amendmentVenuePrice) || 0;
    const durationTotal = 0;

    let newExistingLinesTotal = 0;
    if (amendmentRentalType === "Location + logistique") {
      newExistingLinesTotal = (draft?.lines || []).reduce((sum, l) => {
        const p = Number(
          l.unit_rental_price ||
            (l.total_price && l.quantity ? Number(l.total_price) / l.quantity : 0),
        );
        const q = amendmentQuantities[l.id] !== undefined ? amendmentQuantities[l.id] : l.quantity;
        return sum + q * p;
      }, 0);
    }

    const newAddedLinesTotal =
      amendmentRentalType === "Location + logistique"
        ? amendmentAddedLines.reduce((sum, l) => sum + l.quantity * l.unit_rental_price, 0)
        : 0;

    const newLinesTotal = newExistingLinesTotal + newAddedLinesTotal;
    const logisticsTotal = newLinesTotal;
    const newSpaceTotal = baseVenuePrice;
    const newServicesTotal = amendmentSelectedServices.reduce((sum, s) => sum + s.price * s.quantity, 0);

    const newTotal = newSpaceTotal + newServicesTotal + newLinesTotal;
    const oldTotal = totalDossierAmount;
    const delta = newTotal - oldTotal;

    const newRequiredDeposit =
      amendmentRentalType === "Location + logistique"
        ? Number(commercialTerms?.logistics_deposit_amount ?? 0)
        : Number(commercialTerms?.bare_deposit_amount ?? 0);
    const effectiveNewDeposit = Math.max(newRequiredDeposit, Math.round(newTotal * 0.5));
    const newRemainingToPay = Math.max(newTotal - totalPaidAmount, 0);

    return {
      baseVenuePrice,
      includedGuests,
      excessGuestsCount,
      excessGuestsTotal,
      durationTotal,
      logisticsTotal,
      newSpaceTotal,
      newServicesTotal,
      newLinesTotal,
      oldTotal,
      newTotal,
      delta,
      effectiveNewDeposit,
      newRemainingToPay,
    };
  }, [
    commercialTerms,
    amendmentGuestCount,
    amendmentVenuePrice,
    amendmentRentalType,
    amendmentSelectedServices,
    draft,
    amendmentQuantities,
    amendmentAddedLines,
    totalDossierAmount,
    totalPaidAmount,
  ]);

  const submitAmendment = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!param || !draft) return;
    const finalReason = (amendmentReasonSelect ? `${amendmentReasonSelect}: ` : "") + amendmentReason.trim();
    if (!finalReason.trim()) {
      setModalError("Le motif de l'avenant est obligatoire.");
      setError("Le motif de l'avenant est obligatoire.");
      setAmendmentStep(1);
      return;
    }
    if (amendmentSubmission.current) return;
    amendmentSubmission.current = true;
    setBusy("amendment");
    setModalError(null);
    setError(null);
    setActionNotice(null);
    try {
      const formattedServices = amendmentSelectedServices
        .map((s) => {
          const qtyStr = s.quantity > 1 ? ` (x${s.quantity})` : "";
          const lineTotal = s.price * s.quantity;
          return `${s.name}${qtyStr} - ${lineTotal} Ar`;
        })
        .join("\n");

      const combinedServiceNotes = [
        formattedServices,
        amendmentServiceNotes.trim(),
      ]
        .filter(Boolean)
        .join("\n");

      const backendRentalType = amendmentRentalType === "Location + logistique" ? "logistics" : "bare";

      const baseEventType = (draft.event_type || "wedding").replace(/_night_opt\d/, "");
      // ponytail: duration is commercial context recorded in notes, not an event-type enum value.
      const changedEventType: HahitantsoaEventType = (
        [
          "wedding",
          "engagement",
          "civil_wedding",
          "baptism",
          "birthday",
          "reception",
          "seminar",
          "corporate",
          "conference",
          "workshop",
          "family",
          "other",
        ] as const
      ).includes(baseEventType as HahitantsoaEventType)
        ? (baseEventType as HahitantsoaEventType)
        : "other";

      const applicantLabel =
        AMENDMENT_APPLICANTS.find((a) => a.value === amendmentApplicant)?.label || amendmentApplicant;
      const fullNotes = [
        `[Demandeur: ${applicantLabel}]`,
        amendmentNotes.trim(),
        `Formule: ${HAHITANTSOA_DURATION_OPTIONS.find((option) => option.key === amendmentDurationOption)?.label}`,
      ]
        .filter(Boolean)
        .join(" · ");

      const allLinesInput =
        amendmentRentalType === "Location nue"
          ? []
          : [
              ...draft.lines
                .map((line) => ({
                  inventory_item_id: line.inventory_item_id,
                  quantity: amendmentQuantities[line.id] !== undefined ? amendmentQuantities[line.id] : line.quantity,
                  notes: line.notes || "",
                }))
                .filter((l) => l.quantity > 0),
              ...amendmentAddedLines
                .map((added) => ({
                  inventory_item_id: added.inventory_item_id,
                  quantity: added.quantity,
                  notes: added.notes || "",
                }))
                .filter((l) => l.quantity > 0),
            ];

      let amendmentApplied = false;
      let createdAmendmentId: string | null = null;
      const documentWarnings: string[] = [];

      if (draft.status === "confirmed") {
        const request = {
          reason: finalReason,
          notes: fullNotes,
          changed_event_type: changedEventType,
          changed_rental_type: backendRentalType,
          ...(amendmentGuestCount !== (draft.guest_count ?? 1) ? { changed_guest_count: amendmentGuestCount } : {}),
          ...(amendmentDurationOption !== currentHahitantsoaDurationOption(draft)
            ? { changed_duration_option: amendmentDurationOption }
            : {}),
          changed_space_rental_amount:
            amendmentVenuePrice > 0 ? amendmentVenuePrice.toFixed(2) : "0.00",
          changed_venue_name: amendmentVenueName.trim(),
          changed_location_details: amendmentLocationDetails.trim(),
          changed_service_notes: combinedServiceNotes,
          changed_notes: fullNotes,
        };
        const workflow = await getContractWorkflow("hahitantsoa", param);
        if (workflow.amendment_mode === "blocked") {
          throw new Error("Ce dossier ne permet pas de préparer un avenant dans son état actuel.");
        }
        if (workflow.amendment_mode === "versioned") {
          await prepareContractAmendment("hahitantsoa", param, { request, lines: allLinesInput, ...(correctiveAmendment ? { corrective: true } : {}) });
          setShowAmendmentModal(false);
          setActionNotice("Avenant préparé. Joignez le document signé pour le faire examiner.");
          await load();
          return;
        }
        // Confirmed reservation: contract amendment lifecycle
        if (!contractExists) {
          try {
            const contractResult = await generateInitialContractRespectingWorkflow({
              scope: "hahitantsoa",
              dossierId: param,
              documents,
              legacyGenerate: async () => {
                const initialContract = await createHahitantsoaEventDraftDocumentInstance(param, { template_key: "hahitantsoa.contract.v1" });
                await generateHahitantsoaEventDraftDocumentInstance(param, initialContract.id);
                await generateHahitantsoaEventDraftDocumentInstancePdf(param, initialContract.id);
                return initialContract;
              },
            });
            if (contractResult.mode === "versioned") {
              setSignatureRefreshKey((value) => value + 1);
              setActionNotice("Contrat initial généré et prêt pour signature avant création d'un avenant.");
              await load();
              return;
            }
          } catch (contractErr) {
            throw new Error(
              errorMessage(
                contractErr,
                "Le contrat initial n'a pas pu être généré. Aucun avenant n'a été créé.",
              ),
            );
          }
        }

        const res = await createHahitantsoaEventDraftAmendmentRequest(param, request);

        createdAmendmentId = res?.amendment_request?.id || null;

        if (createdAmendmentId && amendmentRentalType === "Location + logistique") {
          for (const line of allLinesInput) {
            await createHahitantsoaEventDraftAmendmentRequestLine(param, createdAmendmentId, line);
          }
        }

        if (createdAmendmentId && autoApplyAmendment) {
          await applyHahitantsoaEventDraftAmendmentRequest(param, createdAmendmentId);
          amendmentApplied = true;
        }
      } else {
        // Unconfirmed draft (brouillon / devis): direct draft update
        await updateHahitantsoaEventDraft(param, {
          rental_type: backendRentalType,
          ...(amendmentGuestCount !== (draft.guest_count ?? 1) ? { guest_count: amendmentGuestCount } : {}),
          duration_option: amendmentDurationOption,
          space_rental_amount: amendmentVenuePrice,
          venue_name: amendmentVenueName.trim(),
          location_details: amendmentLocationDetails.trim(),
          service_notes: combinedServiceNotes,
          notes: fullNotes,
          lines: allLinesInput,
        });
        amendmentApplied = true;
      }

      // Only applied changes may produce downstream commercial documents.
      if (amendmentApplied) {
        try {
          const newProforma = await createHahitantsoaEventDraftDocumentInstance(param, {
            template_key: "hahitantsoa.proforma.v1",
          });
          await generateHahitantsoaEventDraftDocumentInstance(param, newProforma.id);
          await generateHahitantsoaEventDraftDocumentInstancePdf(param, newProforma.id);
        } catch {
          documentWarnings.push("le proforma");
        }

        if (invoiceDoc) {
          try {
            const newInvoice = await createHahitantsoaEventDraftDocumentInstance(param, {
              template_key: "hahitantsoa.invoice.v1",
            });
            await generateHahitantsoaEventDraftDocumentInstance(param, newInvoice.id);
            await generateHahitantsoaEventDraftDocumentInstancePdf(param, newInvoice.id);
          } catch {
            documentWarnings.push("la facture");
          }
        }
      }

      setShowAmendmentModal(false);
      await load();
      if (!amendmentApplied) {
        setActionNotice("Demande d'avenant enregistrée et en attente d'application.");
      } else if (documentWarnings.length > 0) {
        setError(
          `L'avenant a bien été appliqué, mais ${documentWarnings.join(" et ")} n'a pas pu être régénéré. Le dossier enregistré reste valide.`,
        );
      } else {
        setActionNotice("Avenant appliqué et documents commerciaux mis à jour avec succès.");
      }
    } catch (err) {
      const msg = errorMessage(err, "Impossible de valider et créer l'avenant.");
      setModalError(msg);
      setError(msg);
    } finally {
      amendmentSubmission.current = false;
      setBusy(null);
    }
  };

  // Document maps
  const docMap = useMemo(() => {
    const map = new Map<string, DocumentInstance>();
    for (const doc of documents) {
      // A credit note shares the invoice template but is not an invoice.
      if (doc.status === "voided" || doc.document_type === "credit_note") continue;
      const previous = map.get(doc.template_key);
      const rank = (d: DocumentInstance) => d.status === "issued" || d.pdf_storage_path ? 2 : d.status === "generated" ? 1 : 0;
      if (!previous || rank(doc) > rank(previous) || (rank(doc) === rank(previous) && new Date(doc.created_at).getTime() >= new Date(previous.created_at).getTime())) {
        map.set(doc.template_key, doc);
      }
    }
    return map;
  }, [documents]);

  const contractDocs = useMemo(() => {
    const rank = (status: string) =>
      status === "issued" ? 0 : status === "generated" ? 1 : 2;
    return documents
      .filter((d) => d.template_key === "hahitantsoa.contract.v1" && d.status !== "voided")
      .sort(
        (a, b) =>
          rank(a.status) - rank(b.status) ||
          new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
      );
  }, [documents]);
  const contractDoc = contractDocs[0] || docMap.get("hahitantsoa.contract.v1");
  const isContractExpired = Boolean(
    contractDoc?.valid_until && new Date(contractDoc.valid_until) < new Date()
  );
  const proformaDoc = docMap.get("hahitantsoa.proforma.v1");
  const dischargeDoc = docMap.get("hahitantsoa.liability_release.v1");
  const prepSheetDoc = docMap.get("hahitantsoa.preparation_sheet.v1");
  const internalPrepDoc = docMap.get("shared.preparation_sheet.v1");
  const fiscalDocuments = useMemo(() => listFiscalDocuments(documents, "hahitantsoa", param), [documents, param]);
  const deliveryNoteDoc = selectFiscalArtifact(fiscalDocuments, "delivery_note");
  const returnNoteDoc = docMap.get("shared.return_note.v1");
  const breakageDoc = docMap.get("hahitantsoa.breakage_repair_invoice.v1");
  const refundReceiptDoc = docMap.get("shared.payment_refund_receipt.v1");
  const amendmentDoc = docMap.get("hahitantsoa.contract_amendment.v1");
  const invoiceDoc = selectFiscalArtifact(fiscalDocuments, "invoice");
  const hasIssuedInvoice = Boolean(invoiceDoc && (invoiceDoc.status === "issued" || (invoiceDoc.status === "generated" && invoiceDoc.pdf_generated_at && invoiceDoc.pdf_storage_path)));

  const standardCautionAmount = cautionAmount;
  const cautionPayment = useMemo(() => {
    return payments.find(
      (p) => p.payment_kind === "caution" && (p.payment_status === "confirmed" || p.payment_status === "reconciled"),
    );
  }, [payments]);
  const cautionDeposited = cautionPayment ? Number(cautionPayment.amount) : 0;

  const nightSecurityPayment = useMemo(() => {
    return payments.find(
      (p) => p.payment_kind === "night_security" && (p.payment_status === "confirmed" || p.payment_status === "reconciled"),
    );
  }, [payments]);
  const nightSecurityPaidAmount = nightSecurityPayment ? Number(nightSecurityPayment.amount) : 0;
  const nightSecurityRequiredAmount = draft?.duration_option === "night_2" ? Number(draft.night_security_amount ?? commercialTerms?.night_security_amount ?? 0) : 0;

  const currentReturnOp = useMemo(() => {
    return returnOperations.find((r) => r.hahitantsoa_event_draft === draft?.id) || returnOperations[0] || null;
  }, [returnOperations, draft?.id]);

  const currentSettlement = useMemo(() => {
    if (currentReturnOp) {
      const match = damageSettlements.find((s) => s.return_operation === currentReturnOp.id);
      if (match) return match;
    }
    return damageSettlements[0] || null;
  }, [damageSettlements, currentReturnOp]);

  const currentExecution = useMemo(() => {
    if (currentSettlement) {
      return damageSettlementExecutions.find((e) => e.settlement === currentSettlement.id) || null;
    }
    return damageSettlementExecutions[0] || null;
  }, [damageSettlementExecutions, currentSettlement]);

  const refundPayment = useMemo(() => {
    return payments.find(
      (p) => p.payment_kind === "refund" && (p.payment_status === "confirmed" || p.payment_status === "reconciled"),
    );
  }, [payments]);

  const getItemBreakagePrice = useCallback(
    (inventoryItemId: string | undefined): number => {
      if (!inventoryItemId) return 25000;
      const item = catalogItems.find((it) => it.id === inventoryItemId);
      if (item?.breakage_price && Number(item.breakage_price) > 0) {
        return Number(item.breakage_price);
      }
      if (item?.rental_price && Number(item.rental_price) > 0) {
        return Number(item.rental_price);
      }
      return 25000;
    },
    [catalogItems],
  );

  useEffect(() => {
    if (!draft?.lines) return;
    setBreakageDeductions((prev) => {
      const next = { ...prev };
      let changed = false;

      if (currentReturnOp && currentReturnOp.lines && currentReturnOp.lines.length > 0) {
        currentReturnOp.lines.forEach((ol) => {
          const dl = draft.lines.find((l) => l.inventory_item_id === ol.inventory_item);
          if (!dl) return;
          const isAnomaly =
            ol.condition_status !== "intact" ||
            (ol.damaged_quantity || 0) > 0 ||
            (ol.missing_quantity || 0) > 0;
          const anomalyQty = (ol.damaged_quantity || 0) + (ol.missing_quantity || 0);
          const qty = isAnomaly ? (anomalyQty > 0 ? anomalyQty : 1) : 0;
          const unitCost = getItemBreakagePrice(dl.inventory_item_id);
          const current = next[dl.id];
          if (!current || current.qty !== qty || current.unitCost !== unitCost) {
            next[dl.id] = {
              qty,
              unitCost,
              notes: ol.notes || (ol.condition_status === "missing" ? "Manquant / Perdu au retour" : "Dégradé / Cassé au retour"),
            };
            changed = true;
          }
        });
      } else {
        draft.lines.forEach((line) => {
          const retState = returnCheckedItems[line.id];
          const unitCost = getItemBreakagePrice(line.inventory_item_id);
          const current = next[line.id];

          if (retState) {
            const isAnomaly =
              retState.status === "degrade" ||
              retState.status === "manquant" ||
              retState.returned < line.quantity;
            const diff = Math.max(0, line.quantity - retState.returned);
            const qty = isAnomaly
              ? diff > 0
                ? diff
                : 1
              : 0;

            if (!current || current.qty !== qty || current.unitCost !== unitCost) {
              next[line.id] = {
                qty,
                unitCost,
                notes: retState.status === "manquant" ? "Manquant au retour" : "Dégradé au retour",
              };
              changed = true;
            }
          } else if (!current) {
            next[line.id] = {
              qty: 0,
              unitCost,
              notes: "",
            };
            changed = true;
          }
        });
      }

      return changed ? next : prev;
    });
  }, [draft?.lines, currentReturnOp, returnCheckedItems, getItemBreakagePrice]);

  const totalDamageCost = useMemo(() => {
    if (currentSettlement) {
      return Number(currentSettlement.damage_loss_total || 0);
    }
    return Object.values(breakageDeductions).reduce((sum, item) => sum + item.qty * item.unitCost, 0);
  }, [currentSettlement, breakageDeductions]);

  const refundableCautionBalance = useMemo(() => {
    if (currentSettlement) {
      return Number(currentSettlement.refund_due || 0);
    }
    const baseCaution = cautionDeposited > 0 ? cautionDeposited : standardCautionAmount;
    return Math.max(baseCaution - totalDamageCost, 0);
  }, [currentSettlement, cautionDeposited, standardCautionAmount, totalDamageCost]);

  const refundReceiptDocId =
    currentExecution?.refund_obligation?.receipt_document_id ||
    refundPayment?.receipt_document?.id ||
    refundReceiptDoc?.id ||
    null;

  const handleCreateReturn = async () => {
    if (!draft) return;
    setBusy("create-return");
    setError(null);
    try {
      const payloadLines = draft.lines.map((line) => {
        const state = returnCheckedItems[line.id] || { returned: line.quantity, status: "conforme" };
        return {
          inventory_item: line.inventory_item_id,
          expected_quantity: line.quantity,
          returned_quantity: Number(state.returned),
          damaged_quantity: state.status === "degrade" ? Math.max(line.quantity - Number(state.returned), 1) : 0,
          missing_quantity: state.status === "manquant" ? Math.max(line.quantity - Number(state.returned), 1) : 0,
          condition_status: state.status === "degrade" ? ("damaged" as const) : state.status === "manquant" ? ("missing" as const) : ("intact" as const),
          notes: state.status !== "conforme" ? `Constat retour (${state.status})` : "",
        };
      });
      const op = await createReturnOperation({
        hahitantsoa_event_draft: draft.id,
        notes: `Retour matériel événement Hahitantsoa ${draft.public_reference}`,
        lines: payloadLines,
      });
      setReturnOperations((prev) => [op, ...prev]);
      setActionNotice("Opération de retour créée avec succès.");
      setTimeout(() => setActionNotice(null), 4000);
    } catch (err) {
      setError(errorMessage(err, "Impossible de créer l'opération de retour."));
    } finally {
      setBusy(null);
    }
  };

  const handleValidateReturn = async () => {
    if (!currentReturnOp) return;
    setBusy("validate-return");
    setError(null);
    try {
      const updated = await validateReturnOperation(currentReturnOp.id);
      setReturnOperations((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setActionNotice("Opération de retour validée avec succès.");
      setTimeout(() => setActionNotice(null), 4000);
      void load();
    } catch (err) {
      setError(errorMessage(err, "Impossible de valider l'opération de retour."));
    } finally {
      setBusy(null);
    }
  };

  const handleCreateSettlementFromHahitantsoa = async () => {
    if (!currentReturnOp) return;
    setBusy("create-settlement");
    setError(null);
    try {
      const damagedLines = currentReturnOp.lines.filter(
        (l) => l.condition_status !== "intact" || (l.damaged_quantity || 0) > 0 || (l.missing_quantity || 0) > 0,
      );
      const linesToSettle = damagedLines.map((l) => {
        const itemLabel = draft?.lines.find((dl) => dl.inventory_item_id === l.inventory_item)?.inventory_item_name || "";
        const unitAmount = String(getItemBreakagePrice(l.inventory_item));
        return {
          return_operation_line: l.id,
          settlement_line_kind: (l.condition_status === "missing" || (l.missing_quantity || 0) > 0 ? "loss" : "damage") as "loss" | "damage",
          quantity: (l.missing_quantity || 0) + (l.damaged_quantity || 0) || 1,
          unit_amount: unitAmount,
          amount_source: "inventory_default" as const,
          notes: itemLabel ? `Constat sur retour ${itemLabel}` : `Constat sur ligne ${l.id}`,
        };
      });

      const newSettlement = await createDamageLossSettlement({
        return_operation: currentReturnOp.id,
        notes: linesToSettle.length === 0
          ? "Retour conforme sans casse ni perte. Restitution intégrale de la caution."
          : `Règlement suite au retour de l'événement Hahitantsoa ${draft?.public_reference || ""}`,
        lines: linesToSettle,
      });
      setDamageSettlements((prev) => [newSettlement, ...prev]);
      setActionNotice("Règlement de casse enregistré.");
      setTimeout(() => setActionNotice(null), 4000);
      void load();
    } catch (err) {
      setError(errorMessage(err, "Impossible de créer le règlement."));
    } finally {
      setBusy(null);
    }
  };

  const handleValidateSettlementFromHahitantsoa = async () => {
    if (!currentSettlement) return;
    setBusy("validate-settlement");
    setError(null);
    try {
      const updated = await validateDamageLossSettlement(currentSettlement.id);
      setDamageSettlements((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
      setActionNotice("Règlement validé avec succès.");
      setTimeout(() => setActionNotice(null), 4000);
      void load();
    } catch (err) {
      setError(errorMessage(err, "Impossible de valider le règlement."));
    } finally {
      setBusy(null);
    }
  };

  const contractExists = Boolean(contractDoc && (contractDoc.status === "generated" || contractDoc.status === "issued"));
  const contractSigned = hasContractSignature(draft?.status, draft?.contract_signed_at, preflight?.prerequisite_status.contract.truth_present);
  const depositConfirmed = Boolean(preflight?.prerequisite_status.deposit.truth_present || draft?.status === "confirmed");
  const availabilityValidated = preflight?.unavailable_line_count === 0;
  const canRecordDeposit = !depositConfirmed && (confirmedDepositAmount === 0 || confirmedDepositAmount < requiredDepositAmount);
  const canMarkExistingDeposit = !depositConfirmed && confirmedDepositAmount > 0 && confirmedDepositAmount >= requiredDepositAmount;

  useEffect(() => {
    if (draft?.public_reference) {
      onResolveRouteHeader?.({
        title: draft.public_reference,
        breadcrumbLabel: draft.public_reference,
      });
    } else if (!loading && error) {
      onResolveRouteHeader?.({
        title: "Dossier Hahitantsoa",
        breadcrumbLabel: "Indisponible",
      });
    }
  }, [draft?.public_reference, loading, error, onResolveRouteHeader]);

  const handleLifecycleGuideAction = useCallback((action: LifecycleGuideActionKey) => {
    const targetIdMap: Record<LifecycleGuideActionKey, string> = {
      generate_contract: "hahi-action-generate-contract",
      renew_contract: "hahi-action-renew-contract",
      sign_contract: "hahi-action-sign-contract",
      record_deposit: "hahi-action-record-deposit",
      confirm_draft: "hahi-action-confirm",
    };
    const el = document.getElementById(targetIdMap[action]);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      el.focus({ preventScroll: true });
    }
  }, []);

  const proformaHistory = useMemo(() => {
    return buildProformaVersionHistory({
      documentInstances: documents,
      isConfirmed: contractSigned,
      confirmedAt: draft?.contract_signed_at,
      requireKnownConfirmationTime: true,
      amendments,
      publicReference: draft?.public_reference || "",
      defaultReferencePrefix: "PF",
    });
  }, [
    documents,
    contractSigned,
    draft?.contract_signed_at,
    draft?.public_reference,
    amendments,
  ]);

  const proformaInstance =
    proformaHistory.currentOfficialVersion?.instance ||
    proformaHistory.latestUsableVersion?.instance ||
    (proformaDoc?.status === "generated" || proformaDoc?.status === "issued" ? proformaDoc : undefined);

  const handleCreateProformaRevision = async () => {
    if (!param || !draft) return;
    setBusy("create-proforma-revision");
    setError(null);
    setActionNotice(null);
    try {
      const isConfirmed = contractSigned;
      const newDoc = await createHahitantsoaEventDraftDocumentInstance(param, {
        template_key: "hahitantsoa.proforma.v1",
        notes: isConfirmed
          ? "Brouillon de révision post-confirmation (en attente d'avenant)"
          : "Révision devis proforma",
      });
      await generateHahitantsoaEventDraftDocumentInstance(param, newDoc.id);
      await generateHahitantsoaEventDraftDocumentInstancePdf(param, newDoc.id);
      setActionNotice(
        `Nouvelle révision (v${proformaHistory.totalVersionsCount + 1}) générée avec succès.`
      );
      await load();
      setPreviewModal({
        title: `Proforma / Devis Hahitantsoa — v${proformaHistory.totalVersionsCount + 1}`,
        documentInstanceId: newDoc.id,
        templateKey: "hahitantsoa.proforma.v1",
        type: "proforma",
      });
    } catch (err) {
      setError(errorMessage(err, "Impossible de créer une nouvelle révision du proforma."));
    } finally {
      setBusy(null);
    }
  };

  if (loading) return <div role="status" className="page active p-8 text-slate-500">Chargement du dossier événement Hahitantsoa…</div>;

  if (!draft) {
    return (
      <div className="page active mx-auto max-w-3xl p-8">
        <div className="rounded-2xl border border-rose-200 bg-white p-8 text-center shadow-sm">
          <h1 className="text-xl font-bold text-slate-800">Dossier introuvable</h1>
          <p className="mt-2 text-rose-600">{error || "Le dossier Hahitantsoa n'est pas accessible."}</p>
          <button className="mt-5 rounded-lg bg-indigo-600 px-4 py-2 font-semibold text-white hover:bg-indigo-700" onClick={() => (onBack ? onBack() : onNavigate("hahitantsoa"))}>
            ← Retour aux dossiers
          </button>
        </div>
      </div>
    );
  }

  const invoiceBlockReason = remainingTotalAmount > 0
    ? "Paiement intégral requis"
    : (draft.commercial_status ?? draft.status) !== "confirmed" ? "Réservation confirmée requise" : null;
  const deliveryBlockReason = invoiceBlockReason ?? (hasIssuedInvoice ? null : "Facture émise requise");
  const hasIssuedDeliveryNote = Boolean(deliveryNoteDoc && (
    deliveryNoteDoc.status === "issued" ||
    (deliveryNoteDoc.status === "generated" && deliveryNoteDoc.pdf_generated_at && deliveryNoteDoc.pdf_storage_path)
  ));

  const isUnpaidInvoicePreview =
    Boolean(previewModal) &&
    (previewModal?.type === "facture" || previewModal?.templateKey === "hahitantsoa.invoice.v1") &&
    remainingTotalAmount > 0;

  return (
    <div className="page active mx-auto max-w-6xl space-y-6 pb-16">
      {/* ── Header ────────────────────────────────────────────────────────── */}
      <div className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
        <div>
          <button className="mb-2 flex items-center gap-1.5 text-sm font-semibold text-slate-500 hover:text-indigo-600 transition-colors" onClick={() => (onBack ? onBack() : onNavigate("hahitantsoa"))}>
            <i className="fa-solid fa-arrow-left"></i> Retour aux dossiers Hahitantsoa
          </button>
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-2">
              <h1 className="text-2xl font-black text-slate-900">{draft.public_reference}</h1>
              <button
                type="button"
                onClick={() => {
                  setEditRefInput(draft.public_reference);
                  setEditRefError(null);
                  setShowEditRefModal(true);
                }}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 bg-slate-100 dark:bg-slate-800 hover:bg-indigo-50 hover:text-indigo-600 transition border border-slate-200 dark:border-slate-700"
                title="Modifier la référence du dossier"
              >
                <i className="fa-solid fa-pen-to-square"></i>
                Modifier
              </button>
            </div>
            <span className="text-lg font-medium text-slate-400">·</span>
            <span className="text-lg font-bold text-slate-700">{draft.event_name}</span>
            {draft.status === "confirmed" ? (
              <span className="rounded-full bg-emerald-100 px-3 py-1 text-xs font-bold text-emerald-800 border border-emerald-200">
                <i className="fa-solid fa-circle-check mr-1 text-emerald-600"></i> Confirmée
              </span>
            ) : (
              <span className="rounded-full bg-amber-100 px-3 py-1 text-xs font-bold text-amber-800 border border-amber-200">
                <i className="fa-solid fa-clock mr-1 text-amber-600"></i> En attente / Brouillon
              </span>
            )}
            <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 text-xs font-semibold text-indigo-700 border border-indigo-200">
              {eventTypeLabel(draft.event_type)}
            </span>
            <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-semibold text-slate-700">
              {rentalTypeLabel(draft.rental_type)}
            </span>
            <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-semibold text-emerald-800 border border-emerald-200">
              <i className="fa-solid fa-users mr-1 text-emerald-600"></i> {draft.guest_count || 250} convives
            </span>
          </div>
          <p className="mt-1 text-sm text-slate-500">
            <i className="fa-solid fa-calendar-days mr-1.5 text-slate-400"></i>
            Du {formatDateTimeFr(draft.start_at)} au {formatDateTimeFr(draft.end_at)}
            {draft.venue_name && <span className="ml-3"><i className="fa-solid fa-location-dot mr-1.5 text-rose-500"></i>{draft.venue_name}</span>}
          </p>
          {(draft.created_at || draft.created_by_display_name || draft.created_by_username) && (
            <div
              data-testid="hahitantsoa-author-metadata"
              className="mt-2.5 flex flex-wrap items-center gap-3 text-xs text-slate-500 bg-slate-50 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 rounded-xl px-3.5 py-1.5 w-fit"
            >
              <span className="inline-flex items-center gap-1.5 font-medium text-slate-700 dark:text-slate-200">
                <i className="fa-regular fa-calendar-plus text-amber-600"></i>
                Créé le {formatDateTimeFr(draft.created_at)}
              </span>
              {(draft.created_by_display_name || draft.created_by_username) && (
                <span className="inline-flex items-center gap-1.5 font-medium text-slate-700 dark:text-slate-200">
                  <i className="fa-solid fa-user-pen text-amber-600"></i>
                  Auteur : <strong className="text-slate-900 dark:text-slate-100">{draft.created_by_display_name || draft.created_by_username}</strong>
                  {draft.created_by_username && draft.created_by_display_name && (
                    <span className="text-slate-400">(@{draft.created_by_username})</span>
                  )}
                </span>
              )}
              {draft.updated_at && draft.updated_at !== draft.created_at && (
                <span className="inline-flex items-center gap-1.5 text-slate-400 border-l border-slate-200 dark:border-slate-700 pl-3">
                  <i className="fa-solid fa-clock-rotate-left"></i>
                  Mis à jour le {formatDateTimeFr(draft.updated_at)}
                </span>
              )}
            </div>
          )}
        </div>

        {/* Action button bar */}
        <div className="flex flex-wrap items-center gap-2">
          {draft.status === "draft" && !contractExists && (
            <button
              className="flex items-center gap-2 rounded-xl bg-indigo-600 px-4 py-2.5 font-bold text-white shadow-sm hover:bg-indigo-700 disabled:opacity-50 transition-all text-sm"
              disabled={busy !== null}
              onClick={() => void generateDocument("hahitantsoa.contract.v1", "Contrat officiel")}
            >
              <i className="fa-solid fa-file-contract"></i> Générer le contrat officiel
            </button>
          )}

          {draft.status === "draft" && contractExists && !contractSigned && canSensitiveWrite && !isVersionedSignatureRequired && (
            <button
              className="flex items-center gap-2 rounded-xl bg-teal-600 px-4 py-2.5 font-bold text-white shadow-sm hover:bg-teal-700 disabled:opacity-50 transition-all text-sm"
              disabled={busy !== null || isContractExpired}
              title={isContractExpired ? "Ce contrat a expiré. Une nouvelle révision doit être générée." : undefined}
              onClick={() => void markContractSigned()}
            >
              <i className="fa-solid fa-signature"></i> Marquer le contrat signé
            </button>
          )}
          {draft.status === "draft" && contractExists && !contractSigned && canSensitiveWrite && isVersionedSignatureRequired && !isContractExpired && (
            <button
              type="button"
              onClick={() => setActiveTab("contrat")}
              className="flex items-center gap-2 rounded-xl bg-teal-50 border border-teal-200 px-4 py-2.5 font-bold text-teal-800 hover:bg-teal-100 transition-all text-sm"
            >
              <i className="fa-solid fa-signature"></i> Signer via TitanSign / scan papier
            </button>
          )}

          {draft.status === "draft" && canMarkExistingDeposit && canWriteFinancials && (
            <button
              className="flex items-center gap-2 rounded-xl bg-blue-600 px-4 py-2.5 font-bold text-white shadow-sm hover:bg-blue-700 disabled:opacity-50 transition-all text-sm"
              disabled={busy !== null}
              onClick={() => void markExistingDepositReceived()}
            >
              <i className="fa-solid fa-receipt"></i> Valider le versement déjà confirmé
            </button>
          )}

          {draft.status === "draft" && preflight?.can_confirm && canSensitiveWrite && (
            <button
              className="flex items-center gap-2 rounded-xl bg-emerald-600 px-4 py-2.5 font-bold text-white shadow-sm hover:bg-emerald-700 disabled:opacity-50 transition-all text-sm"
              disabled={busy !== null}
              onClick={() => void confirmDraft()}
            >
              <i className="fa-solid fa-check-double"></i> Confirmer la réservation
            </button>
          )}

          {draft.status === "confirmed" && canSensitiveWrite && (
            <button
              type="button"
              onClick={() => setShowCancelModal(true)}
              className="flex items-center gap-2 rounded-xl border border-rose-300 bg-rose-50 px-3.5 py-2 font-semibold text-rose-700 shadow-sm hover:bg-rose-100 text-sm transition-all"
            >
              <i className="fa-solid fa-ban"></i> Annuler l'événement
            </button>
          )}

          {draft.status === "archived" && (
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void handleResumeDraft()}
              className="flex items-center gap-2 rounded-xl bg-amber-600 px-4 py-2 font-bold text-white shadow-sm hover:bg-amber-700 disabled:opacity-50 text-sm transition-all"
            >
              <i className="fa-solid fa-rotate-left"></i> Réactiver le dossier
            </button>
          )}

          <button
            type="button"
            onClick={() => void openAmendmentModal()}
            className="flex items-center gap-2 rounded-xl border border-indigo-200 bg-white px-3.5 py-2 font-semibold text-indigo-700 shadow-sm hover:bg-indigo-50 text-sm transition-all"
          >
            <i className="fa-solid fa-pen-to-square"></i> Demander un avenant
          </button>

          {canWriteFinancials && (
            <button
              type="button"
              onClick={() => setShowPaymentModal(true)}
              disabled={draft.status === "draft" && (!contractSigned || isContractExpired)}
              title={
                draft.status === "draft" && !contractSigned
                  ? "Le contrat doit être signé avant d'enregistrer le versement contractuel."
                  : draft.status === "draft" && isContractExpired
                  ? "Le contrat a expiré. Une nouvelle révision doit être générée."
                  : undefined
              }
              className="flex items-center gap-2 rounded-xl bg-slate-900 px-3.5 py-2 font-semibold text-white shadow-sm hover:bg-slate-800 text-sm transition-all disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <i className="fa-solid fa-plus"></i> Enregistrer versement
            </button>
          )}

          <PaymentWhatsAppReminderButton draftId={param || draft.id} businessScope="hahitantsoa" />
        </div>
      </div>

      {/* ── Cancelled Event Banner ── */}
      {draft.status === "cancelled" && (
        <div
          data-testid="cancelled-event-banner"
          className="rounded-3xl border-2 border-rose-300 dark:border-rose-700 bg-rose-50/90 dark:bg-rose-950/40 p-6 shadow-md space-y-3"
        >
          <div className="flex items-start gap-4">
            <div className="rounded-2xl bg-rose-100 dark:bg-rose-900/60 p-3 text-rose-700 dark:text-rose-300 text-2xl shrink-0">
              <i className="fa-solid fa-circle-xmark"></i>
            </div>
            <div className="space-y-1.5 flex-1">
              <div className="flex flex-wrap items-center gap-3">
                <span className="inline-flex items-center px-3 py-1 rounded-full text-xs font-black uppercase tracking-wider bg-rose-600 text-white">
                  Événement annulé (Cas de force majeure)
                </span>
                {draft.cancelled_at && (
                  <span className="text-xs text-rose-700 dark:text-rose-400">
                    le {new Date(draft.cancelled_at).toLocaleDateString("fr-FR", { day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit" })}
                  </span>
                )}
              </div>
              <p className="text-sm font-semibold text-rose-950 dark:text-rose-100">
                Motif officiel : <span className="font-normal italic">« {draft.cancellation_reason || "Non spécifié"} »</span>
              </p>
              <p className="text-xs text-rose-800/80 dark:text-rose-300/80">
                Clause contractuelle appliquée : Conformément aux conditions générales du contrat commercial Hahitantsoa, les versements contractuels déjà perçus restent acquis à l'établissement à titre d'indemnité forfaitaire et ne font l'objet d'aucun remboursement (sauf force majeure Prestataire, Article 10 al. 3).
              </p>
            </div>
          </div>
        </div>
      )}

      {/* ── Archived Event Banner ── */}
      {draft.status === "archived" && (
        <div
          data-testid="archived-event-banner"
          className="rounded-3xl border-2 border-slate-300 dark:border-slate-700 bg-slate-50/90 dark:bg-slate-900/40 p-6 shadow-md space-y-3"
        >
          <div className="flex items-start gap-4">
            <div className="rounded-2xl bg-slate-200 dark:bg-slate-800 p-3 text-slate-700 dark:text-slate-300 text-2xl shrink-0">
              <i className="fa-solid fa-box-archive"></i>
            </div>
            <div className="space-y-1 flex-1">
              <div className="flex items-center gap-3">
                <span className="inline-flex items-center px-3 py-1 rounded-full text-xs font-black uppercase tracking-wider bg-slate-600 text-white">
                  Dossier archivé
                </span>
              </div>
              <p className="text-sm text-slate-700 dark:text-slate-300">
                Ce dossier a été archivé automatiquement suite à la confirmation d'un autre événement sur le même créneau et lieu. Il reste conservé et peut être réactivé une fois déplacé sur une date libre.
              </p>
            </div>
          </div>
        </div>
      )}

      {/* ── Contract Expired Alert Banner ── */}
      {draft.status === "draft" && contractExists && isContractExpired && (
        <div
          data-testid="contract-expired-alert"
          className="rounded-3xl border-2 border-rose-300 dark:border-rose-700 bg-rose-50/90 dark:bg-rose-950/40 p-4 text-rose-900 dark:text-rose-100 flex flex-col sm:flex-row sm:items-center justify-between gap-4 shadow-sm"
        >
          <div className="flex items-center gap-3">
            <i className="fa-solid fa-triangle-exclamation text-rose-600 dark:text-rose-400 text-xl shrink-0"></i>
            <div>
              <p className="font-bold text-sm">
                Le contrat officiel a expiré {contractDoc?.valid_until ? `le ${formatDateFr(contractDoc.valid_until)}` : ""}.
              </p>
              <p className="text-xs text-rose-700 dark:text-rose-300 mt-0.5">
                Le délai de validité est dépassé. Conformément aux procédures, le contrat ne peut plus être signé ni recevoir de versement. Veuillez générer une nouvelle révision du contrat.
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => void generateDocument("hahitantsoa.contract.v1", "Contrat officiel")}
            className="px-3.5 py-2 rounded-xl bg-rose-600 hover:bg-rose-700 text-white font-bold text-xs shrink-0 shadow-sm transition cursor-pointer"
          >
            <i className="fa-solid fa-rotate mr-1.5"></i> Générer nouvelle révision
          </button>
        </div>
      )}

      {/* ── Unconfirmed Reservation Highlight & Confirmation Studio Banner ── */}
      {draft.status === "draft" && !conflictedWithEvent && (
        <div
          data-testid="unconfirmed-highlight-banner"
          className="rounded-3xl border-2 border-amber-300 dark:border-amber-700 bg-gradient-to-r from-amber-50 via-orange-50/70 to-amber-50 dark:from-amber-950/40 dark:via-orange-950/30 dark:to-amber-950/40 p-6 shadow-md space-y-4 animate-in fade-in duration-200"
        >
          <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
            <div className="flex items-start gap-4">
              <div className="w-12 h-12 rounded-2xl bg-gradient-to-br from-amber-500 to-amber-600 text-white flex items-center justify-center text-xl shadow-md shrink-0">
                <i className="fa-solid fa-clock-rotate-left"></i>
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <span className="px-3 py-0.5 rounded-full text-[10px] font-black uppercase tracking-wider bg-amber-200 dark:bg-amber-900 text-amber-900 dark:text-amber-100 border border-amber-300 dark:border-amber-700 shadow-2xs">
                    Réservation non confirmée · Devis / Option
                  </span>
                </div>
                <h2 className="text-lg font-black text-amber-950 dark:text-amber-100 mt-1">
                  {contractSigned && requiredDepositAmount > 0 && confirmedDepositAmount >= requiredDepositAmount
                    ? preflight?.blockers?.includes("active_availability_conflict") ||
                      (preflight?.unavailable_line_count ?? 0) > 0
                      ? "Confirmation bloquée — conflit de disponibilité matériel"
                      : "Contrat signé et versement reçu — vérification de confirmation requise"
                    : contractSigned
                    ? requiredDepositAmount <= 0
                      ? "Contrat signé — versement contractuel non déterminé"
                      : "En attente du versement contractuel"
                    : "En attente du contrat signé et du versement contractuel"}
                </h2>
                <p className="text-xs text-amber-800 dark:text-amber-200 mt-0.5 leading-relaxed max-w-3xl">
                  {contractSigned && requiredDepositAmount > 0 && confirmedDepositAmount >= requiredDepositAmount
                    ? preflight?.blockers?.includes("active_availability_conflict") ||
                      (preflight?.unavailable_line_count ?? 0) > 0
                      ? "Le contrat est signé et le versement contractuel est intégralement encaissé, mais au moins un article ou une prestation est indisponible sur ce créneau. Résolvez le conflit de disponibilité ou demandez un avenant / une révision avant confirmation."
                      : "Le contrat est signé et le versement contractuel est intégralement encaissé. Consultez les blocages éventuels dans le parcours opérationnel ci-dessous avant confirmation."
                    : requiredDepositAmount <= 0 ? (
                      <>
                        Ce dossier est actuellement une option / devis. Le montant du versement contractuel requis n'est pas encore déterminé ; vérifiez les conditions commerciales avant tout encaissement ou confirmation.
                      </>
                    ) : (
                      <>
                        Ce dossier est actuellement une option / devis. La réservation devient <strong>définitivement confirmée</strong> après signature du contrat et encaissement du versement contractuel (<strong>{formatMoney(requiredDepositAmount)}</strong> selon l'Article 5).
                      </>
                    )}
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {canWriteFinancials && (
                <button
                  type="button"
                  onClick={() => {
                    setPaymentKindSelection("deposit");
                    setShowPaymentModal(true);
                  }}
                  disabled={!contractSigned || isContractExpired}
                  title={
                    !contractSigned
                      ? "Le contrat doit être signé avant d'enregistrer le versement contractuel."
                      : isContractExpired
                      ? "Le contrat a expiré. Une nouvelle révision doit être générée."
                      : undefined
                  }
                  className="flex items-center gap-2 rounded-xl bg-amber-600 px-4 py-2.5 font-bold text-white shadow-sm hover:bg-amber-700 text-xs transition-all cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <i className="fa-solid fa-money-bill-transfer"></i>
                  {requiredDepositAmount > 0 && confirmedDepositAmount >= requiredDepositAmount
                    ? "Encaisser un versement"
                    : requiredDepositAmount > 0
                    ? `Encaisser le versement (${formatMoney(depositShortfall > 0 ? depositShortfall : requiredDepositAmount)})`
                    : "Encaisser le versement"}
                </button>
              )}
            </div>
          </div>

          {/* Metrics & Progress Bar */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 pt-3 border-t border-amber-200/70 dark:border-amber-800/70">
            <div className="rounded-2xl bg-white/90 dark:bg-slate-900/70 p-3.5 border border-amber-200 dark:border-amber-800 shadow-2xs">
              <span className="text-[10px] font-bold text-slate-500 uppercase block">Versement Contractuel Requis (Article 5)</span>
              <span className="text-base font-black text-amber-950 dark:text-amber-100">{formatMoney(requiredDepositAmount)}</span>
              <span className="text-[10px] text-slate-400 block mt-0.5">{String(draft?.rental_type || "").toLowerCase().includes("logistic") ? "Formule Logistique" : "Formule Salle Nue"}</span>
            </div>
            <div className="rounded-2xl bg-white/90 dark:bg-slate-900/70 p-3.5 border border-amber-200 dark:border-amber-800 shadow-2xs">
              <span className="text-[10px] font-bold text-slate-500 uppercase block">Versement Réglé à ce jour</span>
              <span className="text-base font-black text-emerald-700 dark:text-emerald-300">{formatMoney(confirmedDepositAmount)}</span>
              <span className="text-[10px] text-emerald-600 block mt-0.5">
                {requiredDepositAmount > 0 ? `${Math.min(100, Math.round((confirmedDepositAmount / requiredDepositAmount) * 100))}% du versement couvert` : "—"}
              </span>
            </div>
            <div className="rounded-2xl bg-white/90 dark:bg-slate-900/70 p-3.5 border border-amber-200 dark:border-amber-800 shadow-2xs">
              <span className="text-[10px] font-bold text-slate-500 uppercase block">Manquant pour Confirmer</span>
              <span className={`text-base font-black ${requiredDepositAmount <= 0 ? "text-slate-600 dark:text-slate-300" : depositShortfall > 0 ? "text-rose-600 dark:text-rose-400" : "text-emerald-600 dark:text-emerald-400"}`}>
                {requiredDepositAmount <= 0 ? "Montant non déterminé" : depositShortfall > 0 ? formatMoney(depositShortfall) : "Seuil atteint (100%)"}
              </span>
              <span className="text-[10px] text-slate-400 block mt-0.5">{requiredDepositAmount <= 0 ? "Conditions à vérifier" : depositShortfall > 0 ? "Reste à encaisser" : "Prêt pour confirmation"}</span>
            </div>
            <div className="rounded-2xl bg-white/90 dark:bg-slate-900/70 p-3.5 border border-amber-200 dark:border-amber-800 shadow-2xs">
              <span className="text-[10px] font-bold text-slate-500 uppercase block">Caution Séquestre (Article 7)</span>
              <span className="text-base font-black text-slate-800 dark:text-slate-100">{formatMoney(cautionAmount)}</span>
              <span className="text-[10px] text-amber-700 dark:text-amber-300 block mt-0.5">
                {cautionAmount <= 0 ? "Non déterminée" : cautionPaidAmount >= cautionAmount ? "✓ Séquestrée" : "Exigible à J-10 (hors devis)"}
              </span>
            </div>
          </div>

          {/* Confirmation Pre-requisites Checklist & Actions */}
          <div className="flex flex-wrap items-center justify-between gap-3 pt-3 border-t border-amber-200/70 dark:border-amber-800/70 text-xs">
            <div className="flex flex-wrap items-center gap-4">
              <span className={`flex items-center gap-1.5 font-bold ${contractExists ? (isContractExpired ? "text-rose-700 dark:text-rose-300" : "text-emerald-800 dark:text-emerald-200") : "text-slate-500"}`}>
                <i className={`fa-solid ${contractExists ? (isContractExpired ? "fa-circle-xmark text-rose-500" : "fa-circle-check text-emerald-600") : "fa-circle-xmark text-slate-400"}`}></i>
                1. Contrat officiel ({contractExists ? (isContractExpired ? "Expiré" : "Généré") : "Non généré"})
              </span>
              <span className={`flex items-center gap-1.5 font-bold ${contractSigned ? "text-emerald-800 dark:text-emerald-200" : "text-slate-500"}`}>
                <i className={`fa-solid ${contractSigned ? "fa-circle-check text-emerald-600" : "fa-circle-xmark text-slate-400"}`}></i>
                2. Signature client ({contractSigned ? "Signé" : "En attente"})
              </span>
              <span className={`flex items-center gap-1.5 font-bold ${requiredDepositAmount > 0 && confirmedDepositAmount >= requiredDepositAmount ? "text-emerald-800 dark:text-emerald-200" : "text-amber-900 dark:text-amber-100"}`}>
                <i className={`fa-solid ${requiredDepositAmount > 0 && confirmedDepositAmount >= requiredDepositAmount ? "fa-circle-check text-emerald-600" : "fa-circle-xmark text-amber-500"}`}></i>
                3. Versement contractuel ({requiredDepositAmount <= 0 ? "Non déterminé" : confirmedDepositAmount >= requiredDepositAmount ? "Reçu" : "En attente"})
              </span>
            </div>

            <div className="flex items-center gap-2">
              {!contractExists && canSensitiveWrite && (
                <button
                  id="hahi-action-generate-contract"
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void generateDocument("hahitantsoa.contract.v1", "Contrat officiel")}
                  className="px-3 py-1.5 rounded-xl bg-indigo-600 text-white font-bold hover:bg-indigo-700 disabled:opacity-50 transition shadow-2xs cursor-pointer"
                >
                  <i className="fa-solid fa-file-contract mr-1.5" aria-hidden="true"></i> Générer le contrat
                </button>
              )}
              {contractExists && !contractSigned && isContractExpired && canSensitiveWrite && (
                <button
                  id="hahi-action-renew-contract"
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void generateDocument("hahitantsoa.contract.v1", "Contrat officiel")}
                  className="px-3 py-1.5 rounded-xl bg-rose-600 text-white font-bold hover:bg-rose-700 disabled:opacity-50 transition shadow-2xs cursor-pointer"
                >
                  <i className="fa-solid fa-rotate mr-1.5" aria-hidden="true"></i> Renouveler le contrat
                </button>
              )}
              {contractExists && !contractSigned && !isContractExpired && canSensitiveWrite && !isVersionedSignatureRequired && (
                <button
                  id="hahi-action-sign-contract"
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void markContractSigned()}
                  className="px-3 py-1.5 rounded-xl bg-teal-600 text-white font-bold hover:bg-teal-700 disabled:opacity-50 transition shadow-2xs cursor-pointer"
                >
                  <i className="fa-solid fa-signature mr-1.5" aria-hidden="true"></i> Marquer contrat signé
                </button>
              )}
              {contractExists && !contractSigned && !isContractExpired && canSensitiveWrite && isVersionedSignatureRequired && (
                <button
                  id="hahi-action-sign-contract"
                  type="button"
                  onClick={() => setActiveTab("contrat")}
                  className="px-3 py-1.5 rounded-xl bg-teal-50 border border-teal-200 text-teal-800 font-bold hover:bg-teal-100 transition shadow-2xs cursor-pointer"
                >
                  <i className="fa-solid fa-signature mr-1.5" aria-hidden="true"></i> Signer via TitanSign / scan papier
                </button>
              )}
              {contractSigned && confirmedDepositAmount < requiredDepositAmount && !isContractExpired && canWriteFinancials && (
                <button
                  id="hahi-action-record-deposit"
                  type="button"
                  onClick={() => {
                    setPaymentKindSelection("deposit");
                    setShowPaymentModal(true);
                  }}
                  className="px-3 py-1.5 rounded-xl bg-amber-600 text-white font-bold hover:bg-amber-700 disabled:opacity-50 transition shadow-2xs cursor-pointer"
                >
                  <i className="fa-solid fa-money-bill-transfer mr-1.5" aria-hidden="true"></i> Encaisser le versement
                </button>
              )}
              {preflight?.can_confirm && canSensitiveWrite && (
                <button
                  id="hahi-action-confirm"
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void confirmDraft()}
                  className="px-3.5 py-1.5 rounded-xl bg-emerald-600 text-white font-bold hover:bg-emerald-700 disabled:opacity-50 transition shadow-xs cursor-pointer"
                >
                  <i className="fa-solid fa-check-double mr-1.5" aria-hidden="true"></i> Confirmer la réservation
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ── Alerts & Notices ──────────────────────────────────────────────── */}
      {error && <div role="alert" className="rounded-2xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700 flex items-center gap-3"><i className="fa-solid fa-triangle-exclamation text-lg"></i><span>{error}</span></div>}
      {actionNotice && <div aria-live="polite" className="rounded-2xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-800 flex items-center gap-3"><i className="fa-solid fa-circle-check text-lg"></i><span>{actionNotice}</span></div>}

      {/* ── Conflict Alert Banner (for draft in conflict with confirmed event) ── */}
      {conflictedWithEvent && (
        <div className="rounded-2xl border-2 border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/40 p-5 shadow-sm">
          <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
            <div className="flex items-start gap-3.5">
              <div className="w-12 h-12 rounded-2xl bg-rose-500 text-white flex items-center justify-center text-xl shadow-md shrink-0">
                <i className="fa-solid fa-triangle-exclamation"></i>
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <span className="px-2.5 py-0.5 rounded-full text-[10px] font-black uppercase tracking-wider bg-rose-200 dark:bg-rose-900 text-rose-800 dark:text-rose-200 border border-rose-300 dark:border-rose-700">
                    Conflit de disponibilité bloquant
                  </span>
                </div>
                <h3 className="text-base font-black text-rose-950 dark:text-rose-100 mt-1">
                  Créneau déjà réservé et confirmé par un autre événement
                </h3>
                <p className="text-xs text-rose-800 dark:text-rose-200 mt-1 leading-relaxed">
                  La salle <strong className="underline">{draft.venue_name || "Salle principale"}</strong> est déjà occupée sur ce créneau par la réservation confirmée <strong className="underline">{conflictedWithEvent.public_reference}</strong> ({conflictedWithEvent.event_name || "Événement"} — {conflictedWithEvent.customer_display_name}). Ce devis ne peut pas être confirmé en l'état.
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => {
                  setConflictModalTarget(toConflictTarget(draft, conflictedWithEvent.public_reference, conflictedWithEvent.event_name));
                  setConflictModalTab("reschedule");
                  setShowConflictModal(true);
                }}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-bold bg-rose-600 hover:bg-rose-700 text-white shadow-sm transition"
              >
                <i className="fa-solid fa-arrows-rotate"></i>
                Relocaliser / Reporter la date
              </button>
              <button
                type="button"
                onClick={() => {
                  setConflictModalTarget(toConflictTarget(draft, conflictedWithEvent.public_reference, conflictedWithEvent.event_name));
                  setConflictModalTab("waitlist");
                  setShowConflictModal(true);
                }}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-bold bg-white dark:bg-slate-800 hover:bg-slate-50 border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-200 shadow-2xs transition"
              >
                <i className="fa-regular fa-clock text-amber-500"></i>
                Mettre en attente
              </button>
              <button
                type="button"
                onClick={() => {
                  setConflictModalTarget(toConflictTarget(draft, conflictedWithEvent.public_reference, conflictedWithEvent.event_name));
                  setConflictModalTab("cancel");
                  setShowConflictModal(true);
                }}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-bold bg-white dark:bg-slate-800 hover:bg-rose-50 border border-rose-200 dark:border-rose-900 text-rose-700 dark:text-rose-300 shadow-2xs transition"
              >
                <i className="fa-solid fa-trash-can text-rose-500"></i>
                Supprimer le devis
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Competing Drafts Info Banner (for confirmed event with competing drafts) ── */}
      {competingDrafts.length > 0 && (
        <div className="rounded-2xl border-2 border-amber-300 dark:border-amber-800 bg-amber-50/70 dark:bg-amber-950/30 p-5 shadow-sm">
          <div className="flex items-start gap-3.5">
            <div className="w-10 h-10 rounded-2xl bg-amber-500 text-white flex items-center justify-center text-lg shadow-md shrink-0">
              <i className="fa-solid fa-circle-exclamation"></i>
            </div>
            <div className="flex-1">
              <div className="flex items-center gap-2">
                <span className="px-2 py-0.5 rounded-full text-[10px] font-black uppercase tracking-wider bg-amber-200 dark:bg-amber-900 text-amber-900 dark:text-amber-100">
                  {competingDrafts.length} Devis concurrent(s) non confirmés
                </span>
              </div>
              <h3 className="text-sm font-black text-amber-950 dark:text-amber-100 mt-1">
                Dossiers / Devis concurrents enregistrés sur ce créneau
              </h3>
              <p className="text-xs text-amber-800 dark:text-amber-200 mt-0.5">
                Cet événement est confirmé ferme sur la salle <strong className="underline">{draft.venue_name || "Salle principale"}</strong>. Les options suivantes sont bloquées en conflit et peuvent être arbitrées (relocalisation, attente ou annulation) :
              </p>

              <div className="mt-3 space-y-2">
                {competingDrafts.map((comp) => (
                  <div key={comp.id} className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-xl bg-white dark:bg-slate-800 border border-amber-200 dark:border-amber-900/60 shadow-2xs">
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="font-bold text-xs text-slate-900 dark:text-white">
                          {comp.public_reference} — {comp.event_name || "Devis"}
                        </span>
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-950 text-amber-800 dark:text-amber-200 font-semibold">
                          Option en conflit
                        </span>
                      </div>
                      <div className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
                        Client : <strong className="text-slate-700 dark:text-slate-300">{comp.customer_display_name}</strong> • Créneau : {formatDateFr(comp.start_at)}
                      </div>
                    </div>

                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => {
                          setConflictModalTarget(toConflictTarget(comp, draft.public_reference, draft.event_name));
                          setConflictModalTab("reschedule");
                          setShowConflictModal(true);
                        }}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold bg-amber-600 hover:bg-amber-700 text-white shadow-2xs transition"
                      >
                        <i className="fa-solid fa-bolt text-[11px]"></i>
                        Arbitrer / Relocaliser
                      </button>
                      <button
                        type="button"
                        onClick={() => onNavigate("reservation-detail", `hahitantsoa:${comp.id}`)}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 dark:bg-slate-700 hover:bg-slate-200 text-slate-700 dark:text-slate-200 transition"
                      >
                        Voir dossier <i className="fa-solid fa-arrow-up-right-from-square text-[10px]"></i>
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ── Lifecycle Timeline ────────────────────────────────────────────── */}
      {draft && <ProformaRequestButton key={draft.id} domain="hahitantsoa" draftId={draft.id} requestedAt={draft.proforma_requested_at} eligible={(draft.commercial_status ?? draft.status) === "draft"} onRegistered={(updated) => setDraft((current) => current?.id === updated.id ? { ...current, proforma_requested_at: updated.proforma_requested_at, commercial_status: updated.commercial_status } : current)} />}

      {(lifecycleSummary || (!canSensitiveWrite && draft)) && (
        <LifecycleTimeline
          summary={lifecycleSummary}
          guidance={(() => {
            const draftPrereq = (draft as unknown as {
              prerequisite_status?: {
                contract?: { truth_present?: boolean; marker_present?: boolean };
                deposit?: { truth_present?: boolean; marker_present?: boolean };
              };
            }).prerequisite_status;
            const contractSignedForGuidance = Boolean(
              (preflight
                ? contractSigned && !preflight.blockers.includes("missing_signed_contract")
                : contractSigned || draftPrereq?.contract?.truth_present) ||
                lifecycleSummary?.steps.some((step) => step.key === "contract" && step.status === "done"),
            );
            const depositReceivedForGuidance = Boolean(
              (preflight
                ? depositConfirmed && !preflight.blockers.includes("missing_required_deposit")
                : draftPrereq?.deposit?.truth_present && draftPrereq?.deposit?.marker_present !== false
                  ? true
                  : requiredDepositAmount > 0 && confirmedDepositAmount >= requiredDepositAmount) ||
                lifecycleSummary?.steps.some((step) => step.key === "deposit" && step.status === "done"),
            );
            const preflightBusinessBlockers = (preflight?.blockers ?? []).filter(
              (b) =>
                b !== "missing_signed_contract" &&
                b !== "missing_required_deposit" &&
                b !== "permission_denied",
            );
            const combinedBlockers = Array.from(
              new Set([
                ...(conflictedWithEvent ? ["venue_availability_conflict"] : []),
                ...preflightBusinessBlockers,
                ...(preflight && !preflight.can_confirm && preflight.unavailable_line_count > 0
                  ? ["active_availability_conflict"]
                  : []),
              ]),
            );

            let confirmationState: "ready" | "blocked" | "unknown" = "unknown";
            let confirmationBlockerDetail: string | null = null;
            if (conflictedWithEvent) {
              confirmationState = "blocked";
              confirmationBlockerDetail = `La salle « ${draft.venue_name || "Salle principale"} » est déjà occupée sur ce créneau par le dossier confirmé ${conflictedWithEvent.public_reference}.`;
            } else if (preflight) {
              if (preflight.can_confirm) {
                confirmationState = "ready";
              } else if (combinedBlockers.length > 0) {
                confirmationState = "blocked";
                if (preflight.unavailable_line_count > 0) {
                  confirmationBlockerDetail = `${preflight.unavailable_line_count} article(s) ou prestation(s) indisponible(s) sur ce créneau.`;
                }
              }
            }

            return {
              hasGeneratedContract: contractExists,
              isContractExpired,
              contractSigned: contractSignedForGuidance,
              depositReceived: depositReceivedForGuidance,
              confirmationState,
              confirmationBlockers: combinedBlockers,
              confirmationBlockerDetail,
              draftStatus: draft.status,
              canSensitiveWrite,
              canWriteFinancials,
              domainLabel: "Hahitantsoa",
              onActionClick: handleLifecycleGuideAction,
            };
          })()}
        />
      )}
      {lifecycleError && !lifecycleSummary && canSensitiveWrite && (
        <div role="status" className="rounded-2xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
          Parcours opérationnel indisponible. Actualisez le dossier après avoir vérifié votre accès.
        </div>
      )}

      {/* ── Section 1 : Fiche Client & Synthèse Financière Harmonisée ──────── */}
      <div className="grid gap-6 md:grid-cols-12">
        {/* Customer Card */}
        <div className="rounded-2xl border border-slate-200/80 bg-white p-6 shadow-sm md:col-span-5 flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between border-b border-slate-100 pb-3 mb-4">
              <h2 className="text-base font-bold text-slate-800 flex items-center gap-2">
                <i className="fa-solid fa-user text-indigo-600"></i> Fiche Client
              </h2>
              {draft.customer_id && (
                <button
                  type="button"
                  onClick={() => onNavigate("customer", draft.customer_id)}
                  className="text-xs font-bold text-indigo-600 hover:text-indigo-800 flex items-center gap-1"
                >
                  Voir fiche <i className="fa-solid fa-arrow-up-right-from-square text-[10px]"></i>
                </button>
              )}
            </div>
            <div className="space-y-3 text-sm">
              <div>
                <p className="font-bold text-slate-900 text-base">{draft.customer_display_name}</p>
                {customer?.representative_name && <p className="text-xs font-semibold text-slate-500 uppercase">{customer.representative_name}</p>}
              </div>
              <div className="grid grid-cols-2 gap-2 text-xs text-slate-600 pt-2 border-t border-slate-100">
                <div>
                  <span className="font-semibold text-slate-400 block">Téléphone :</span>
                  {customer?.phone || "—"}
                </div>
                <div>
                  <span className="font-semibold text-slate-400 block">Email :</span>
                  {customer?.email || "—"}
                </div>
                <div>
                  <span className="font-semibold text-slate-400 block">Adresse :</span>
                  {customer?.address || "—"}
                </div>
                <div>
                  <span className="font-semibold text-slate-400 block">Invités prévus :</span>
                  {draft.guest_count ? `${draft.guest_count} personnes` : "Non spécifié"}
                </div>
              </div>
              {draft.notes && (
                <div className="rounded-xl bg-slate-50 p-3 text-xs text-slate-600 mt-2 border border-slate-100">
                  <span className="font-bold text-slate-700 block mb-0.5">Notes dossier :</span>
                  {draft.notes}
                </div>
              )}
            </div>
          </div>
          <div className="mt-4 pt-3 border-t border-slate-100 flex items-center justify-between text-xs text-slate-500">
            <span>Créé le {formatDateFr(draft.created_at)}</span>
            <span>Réf client : {draft.customer_id?.slice(0, 8)}</span>
          </div>
        </div>

        {/* Financial & Multi-installment Card */}
        <div className="rounded-2xl border border-indigo-100 bg-gradient-to-br from-indigo-50/40 via-white to-white p-6 shadow-sm md:col-span-7 flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between border-b border-indigo-100/60 pb-3 mb-4">
              <h2 className="text-base font-bold text-indigo-950 flex items-center gap-2">
                <i className="fa-solid fa-coins text-amber-500"></i> Synthèse Financière & Échéancier
              </h2>
              <span className="text-xs font-extrabold uppercase px-2.5 py-0.5 rounded bg-indigo-100 text-indigo-800">
                Échéancier 3 Tranches + Caution
              </span>
            </div>

            <div className="grid grid-cols-4 gap-2.5 mb-4">
              <div className="rounded-xl bg-white p-3 border border-slate-200/80 shadow-2xs">
                <span className="text-[10px] font-bold text-slate-400 uppercase block">Total Devis (CA)</span>
                <span className="text-sm font-black text-slate-900">{formatMoney(totalDossierAmount)}</span>
              </div>
              <div className="rounded-xl bg-white p-3 border border-slate-200/80 shadow-2xs">
                <span className="text-[10px] font-bold text-slate-400 uppercase block">Versement Confirm.</span>
                <span className="text-sm font-black text-amber-600">{formatMoney(requiredDepositAmount)}</span>
              </div>
              <div className="rounded-xl bg-white p-3 border border-slate-200/80 shadow-2xs">
                <span className="text-[10px] font-bold text-slate-400 uppercase block">Total Perçu Loyers</span>
                <span className="text-sm font-black text-emerald-600">{formatMoney(totalPaidAmount)}</span>
              </div>
              <div className="rounded-xl bg-white p-3 border border-slate-200/80 shadow-2xs">
                <span className="text-[10px] font-bold text-slate-400 uppercase block">Reste Dû Loyers</span>
                <span className={`text-sm font-black ${remainingTotalAmount > 0 ? "text-rose-600" : "text-emerald-600"}`}>
                  {formatMoney(remainingTotalAmount)}
                </span>
              </div>
            </div>

            {/* ── Encart Dédié : Séquestre & Caution de Garantie (Article 7) ──────── */}
            <div data-testid="caution-escrow-card" className="rounded-2xl border border-amber-200/90 bg-gradient-to-br from-amber-50/60 via-white to-amber-50/30 p-4 mb-4 shadow-2xs space-y-3">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-amber-100 pb-2.5">
                <div>
                  <h4 className="text-xs font-black text-amber-950 uppercase tracking-wide flex items-center gap-1.5">
                    <i className="fa-solid fa-shield-halved text-amber-600"></i> Dépôt de Garantie (Caution) · Article 7
                  </h4>
                  <p className="text-[11px] text-slate-500 mt-0.5">
                    Somme séquestrée (hors devis et chiffre d'affaires), exigible au plus tard à J-10.
                  </p>
                </div>
                <span className={`px-2.5 py-0.5 rounded-full text-[10px] font-extrabold uppercase tracking-wide border ${
                  cautionAmount > 0 && cautionPaidAmount >= cautionAmount
                    ? "bg-emerald-100 text-emerald-800 border-emerald-300"
                    : cautionPaidAmount > 0
                      ? "bg-amber-100 text-amber-800 border-amber-300"
                      : cautionAmount <= 0
                        ? "bg-slate-100 text-slate-700 border-slate-300"
                        : "bg-rose-100 text-rose-800 border-rose-300"
                }`}>
                  {cautionAmount <= 0
                    ? "Caution non déterminée"
                    : cautionPaidAmount >= cautionAmount
                      ? "✓ Caution Versée & Séquestrée"
                      : cautionPaidAmount > 0
                        ? "Partiellement versée"
                        : "⚠️ Caution non versée (En attente)"}
                </span>
              </div>

              <div className="grid grid-cols-3 gap-2 text-xs">
                <div className="bg-white rounded-xl p-2.5 border border-slate-100 shadow-2xs">
                  <span className="text-[9px] font-bold text-slate-400 uppercase block">Montant Exigé</span>
                  <span className="text-xs font-black text-slate-900">{formatMoney(cautionAmount)}</span>
                </div>
                <div className="bg-white rounded-xl p-2.5 border border-slate-100 shadow-2xs">
                  <span className="text-[9px] font-bold text-slate-400 uppercase block">Déjà Encaissé</span>
                  <span className="text-xs font-black text-emerald-700">{formatMoney(cautionPaidAmount)}</span>
                </div>
                <div className="bg-white rounded-xl p-2.5 border border-slate-100 shadow-2xs">
                  <span className="text-[9px] font-bold text-slate-400 uppercase block">Échéance Limite</span>
                  <span className="text-xs font-black text-slate-700">
                    {draft.start_at
                      ? formatDateFr(new Date(new Date(draft.start_at).getTime() - 10 * 24 * 3600 * 1000).toISOString())
                      : "J-10"}
                  </span>
                </div>
              </div>

              <div className="flex items-center justify-between gap-2 pt-1">
                <span className="text-[10px] text-slate-500 italic">
                  Restituable le jour de fin d'événement lors de l'état des lieux sans dommage.
                </span>
                <div className="flex items-center gap-2">
                  {cautionReceiptPayment && (
                    <button
                      type="button"
                      onClick={() => {
                        setPreviewModal({
                          title: "Reçu de Dépôt de Caution",
                          documentInstanceId: cautionReceiptPayment.receipt_document?.id || null,
                          templateKey: "hahitantsoa.payment_receipt.v1",
                        });
                      }}
                      className="px-2.5 py-1.5 rounded-lg bg-indigo-50 border border-indigo-200 text-indigo-700 hover:bg-indigo-100 font-bold text-[11px] transition cursor-pointer"
                    >
                      <i className="fa-solid fa-file-invoice mr-1 text-indigo-600"></i> Reçu Caution
                    </button>
                  )}
                  {canWriteFinancials && (
                    <button
                      type="button"
                      onClick={() => {
                        setPaymentKindSelection("caution");
                        setShowPaymentModal(true);
                      }}
                      className="px-3 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-700 text-white font-bold text-[11px] shadow-2xs transition cursor-pointer"
                    >
                      <i className="fa-solid fa-shield-halved mr-1"></i>
                      {cautionAmount > 0 && cautionPaidAmount >= cautionAmount
                        ? "Encaisser complément caution"
                        : cautionAmount > 0
                        ? `+ Encaisser Caution (${formatMoney(Math.max(0, cautionAmount - cautionPaidAmount))})`
                        : "+ Encaisser Caution"}
                    </button>
                  )}
                </div>
              </div>
            </div>

            {/* Frais de sécurité nocturne (Nuit 2) */}
            {nightSecurityRequiredAmount > 0 && (
              <div className="rounded-xl border border-purple-200 bg-purple-50/70 p-3.5 text-xs text-purple-900 space-y-2">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <i className="fa-solid fa-moon text-purple-600"></i>
                    <span className="font-bold">Frais de sécurité nocturne (Option Nuit 2)</span>
                    <span className="text-[10px] bg-purple-100 text-purple-800 px-2 py-0.5 rounded-full font-bold">
                      Obligatoire (Non remboursable)
                    </span>
                  </div>
                  <span className="font-mono font-bold text-sm text-purple-950">
                    {formatMoney(nightSecurityRequiredAmount)}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2 pt-1">
                  <span className="text-[10px] text-purple-700 italic">
                    Applicable pour prestation avec fin à 03h30. Exclu du montant HT/TTC du proforma.
                  </span>
                  <div className="flex items-center gap-2">
                    {nightSecurityPayment && (
                      <button
                        type="button"
                        onClick={() => {
                          setPreviewModal({
                            title: "Reçu de Frais de Sécurité Nocturne",
                            documentInstanceId: nightSecurityPayment.receipt_document?.id || null,
                            templateKey: "hahitantsoa.payment_receipt.v1",
                          });
                        }}
                        className="px-2.5 py-1.5 rounded-lg bg-white border border-purple-200 text-purple-700 hover:bg-purple-100 font-bold text-[11px] transition cursor-pointer"
                      >
                        <i className="fa-solid fa-file-invoice mr-1 text-purple-600"></i> Reçu Sécurité
                      </button>
                    )}
                    {canWriteFinancials && (
                      <button
                        type="button"
                        onClick={() => {
                          setPaymentKindSelection("night_security");
                          setShowPaymentModal(true);
                        }}
                        className="px-3 py-1.5 rounded-lg bg-purple-700 hover:bg-purple-800 text-white font-bold text-[11px] shadow-2xs transition cursor-pointer"
                      >
                        <i className="fa-solid fa-moon mr-1"></i>
                        {nightSecurityPaidAmount >= nightSecurityRequiredAmount
                          ? "Sécurité réglée ✓"
                          : `+ Encaisser Sécurité (${formatMoney(Math.max(0, nightSecurityRequiredAmount - nightSecurityPaidAmount))})`}
                      </button>
                    )}
                  </div>
                </div>
              </div>
            )}

            {/* 3-tier multi-installment schedule boxes with waterfall progress */}
            {effectiveSchedule && (
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                {/* 1. Deposit */}
                <div className="rounded-xl border border-indigo-100 bg-white/90 p-3 text-xs flex flex-col justify-between">
                  <div>
                    <div className="flex items-center justify-between">
                      <span className="font-bold text-indigo-700">1. Versement Signature</span>
                      {depositPaid >= depositTarget && depositTarget > 0 ? (
                        <span className="text-[10px] font-bold text-emerald-700 bg-emerald-50 px-1.5 py-0.5 rounded">Réglé</span>
                      ) : depositPaid > 0 ? (
                        <span className="text-[10px] font-bold text-amber-700 bg-amber-50 px-1.5 py-0.5 rounded">En cours</span>
                      ) : (
                        <span className="text-[10px] font-bold text-slate-500 bg-slate-100 px-1.5 py-0.5 rounded">En attente</span>
                      )}
                    </div>
                    <p className="text-sm font-black text-slate-900 mt-0.5">{formatMoney(depositTarget)}</p>
                    <span className="text-[10px] text-slate-500 block mt-0.5">À la réservation</span>
                  </div>
                  <div className="mt-2">
                    <div className="w-full bg-slate-100 h-1.5 rounded-full overflow-hidden">
                      <div
                        className="bg-indigo-600 h-full rounded-full transition-all"
                        style={{ width: `${depositTarget > 0 ? Math.min((depositPaid / depositTarget) * 100, 100) : (totalPaidAmount > 0 ? 100 : 0)}%` }}
                      ></div>
                    </div>
                    <span className="text-[10px] text-slate-400 mt-1 block">Payé : {formatMoney(depositPaid)}</span>
                  </div>
                </div>

                {/* 2. 1st Installment */}
                <div className="rounded-xl border border-indigo-100 bg-white/90 p-3 text-xs flex flex-col justify-between">
                  <div>
                    <div className="flex items-center justify-between">
                      <span className="font-bold text-indigo-700">2. 1ère Tranche (M-1)</span>
                      {firstInstallmentPaid >= firstInstallmentTarget && firstInstallmentTarget > 0 ? (
                        <span className="text-[10px] font-bold text-emerald-700 bg-emerald-50 px-1.5 py-0.5 rounded">Réglé</span>
                      ) : firstInstallmentPaid > 0 ? (
                        <span className="text-[10px] font-bold text-amber-700 bg-amber-50 px-1.5 py-0.5 rounded">En cours</span>
                      ) : (
                        <span className="text-[10px] font-bold text-slate-500 bg-slate-100 px-1.5 py-0.5 rounded">En attente</span>
                      )}
                    </div>
                    <p className="text-sm font-black text-slate-900 mt-0.5">{formatMoney(firstInstallmentTarget)}</p>
                    <span className="text-[10px] text-slate-500 block mt-0.5">
                      Échéance : {formatDateFr(effectiveSchedule.first_installment_due_on)}
                    </span>
                  </div>
                  <div className="mt-2">
                    <div className="w-full bg-slate-100 h-1.5 rounded-full overflow-hidden">
                      <div
                        className="bg-teal-600 h-full rounded-full transition-all"
                        style={{ width: `${firstInstallmentTarget > 0 ? Math.min((firstInstallmentPaid / firstInstallmentTarget) * 100, 100) : 0}%` }}
                      ></div>
                    </div>
                    <span className="text-[10px] text-slate-400 mt-1 block">Payé : {formatMoney(firstInstallmentPaid)}</span>
                  </div>
                </div>

                {/* 3. 2nd Installment */}
                <div className="rounded-xl border border-indigo-100 bg-white/90 p-3 text-xs flex flex-col justify-between">
                  <div>
                    <div className="flex items-center justify-between">
                      <span className="font-bold text-indigo-700">3. Solde (J-10)</span>
                      {secondInstallmentPaid >= secondInstallmentTarget && secondInstallmentTarget > 0 ? (
                        <span className="text-[10px] font-bold text-emerald-700 bg-emerald-50 px-1.5 py-0.5 rounded">Réglé</span>
                      ) : secondInstallmentPaid > 0 ? (
                        <span className="text-[10px] font-bold text-amber-700 bg-amber-50 px-1.5 py-0.5 rounded">En cours</span>
                      ) : (
                        <span className="text-[10px] font-bold text-slate-500 bg-slate-100 px-1.5 py-0.5 rounded">En attente</span>
                      )}
                    </div>
                    <p className="text-sm font-black text-slate-900 mt-0.5">{formatMoney(secondInstallmentTarget)}</p>
                    <span className="text-[10px] text-slate-500 block mt-0.5">
                      Échéance : {formatDateFr(effectiveSchedule.second_installment_due_on)}
                    </span>
                  </div>
                  <div className="mt-2">
                    <div className="w-full bg-slate-100 h-1.5 rounded-full overflow-hidden">
                      <div
                        className="bg-emerald-600 h-full rounded-full transition-all"
                        style={{ width: `${secondInstallmentTarget > 0 ? Math.min((secondInstallmentPaid / secondInstallmentTarget) * 100, 100) : 0}%` }}
                      ></div>
                    </div>
                    <span className="text-[10px] text-slate-400 mt-1 block">Payé : {formatMoney(secondInstallmentPaid)}</span>
                  </div>
                </div>
              </div>
            )}
          </div>

          {/* Inline quick deposit recording for unconfirmed draft */}
          {draft.status === "draft" && canRecordDeposit && (
            <div className="mt-4 pt-3 border-t border-indigo-100/60">
              {!contractSigned ? (
                <div className="flex items-center gap-2 p-3 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-800">
                  <i className="fa-solid fa-circle-info text-amber-600 shrink-0"></i>
                  <span>
                    {contractExists
                      ? isContractExpired
                        ? "Le contrat officiel a expiré. Une nouvelle révision doit être générée avant tout enregistrement de versement."
                        : "Le contrat officiel doit être signé par le client avant de pouvoir enregistrer le versement contractuel."
                      : "Le contrat officiel doit être généré puis signé avant d'enregistrer le versement contractuel."}
                  </span>
                </div>
              ) : isContractExpired ? (
                <div className="flex items-center gap-2 p-3 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-800">
                  <i className="fa-solid fa-triangle-exclamation text-rose-600 shrink-0"></i>
                  <span>Le contrat officiel a expiré. Une nouvelle révision doit être générée avant tout versement.</span>
                </div>
              ) : (
                <div className="flex flex-wrap items-end gap-3">
                  <label className="text-xs font-semibold text-slate-700 flex-1 min-w-[160px]">
                    Montant du versement contractuel (Ar)
                    <input
                      aria-describedby="deposit-help"
                      className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-bold text-slate-900"
                      type="number"
                      min="0.01"
                      step="0.01"
                      value={depositAmount}
                      onChange={(e) => setDepositAmount(e.target.value)}
                      placeholder="Montant"
                    />
                  </label>
                  <button
                    type="button"
                    className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-bold text-white shadow-sm hover:bg-blue-700 disabled:opacity-50 transition-colors"
                    disabled={busy !== null}
                    onClick={() => void recordDeposit()}
                  >
                    {busy === "deposit" ? <i className="fa-solid fa-spinner fa-spin mr-1"></i> : <i className="fa-solid fa-check mr-1"></i>}
                    Enregistrer et confirmer le versement
                  </button>
                  <span id="deposit-help" className="w-full text-[11px] text-slate-500">
                    Montant restant requis : {formatMoney(remainingDepositAmount)}
                  </span>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* ── Bloc Dépliable : Détail des compositions sous la synthèse financière (R10) ── */}
      <div data-testid="hahitantsoa-financial-summary-breakdown" className="rounded-2xl border border-indigo-100 bg-white mb-6 p-4 shadow-sm">
        <button
          type="button"
          onClick={() => setShowSummaryBreakdown(!showSummaryBreakdown)}
          aria-expanded={showSummaryBreakdown}
          aria-controls="hahitantsoa-recorded-financial-breakdown"
          className="w-full text-left font-bold text-xs uppercase text-indigo-950 flex items-center justify-between select-none cursor-pointer"
        >
          <span className="flex items-center gap-2">
            <i className="fa-solid fa-list-check text-indigo-600"></i>
            Détail complet des compositions de l'offre
          </span>
          <span className="text-[11px] text-indigo-600 lowercase font-medium">
            {showSummaryBreakdown ? "masquer le détail ▲" : "afficher le détail ▼"}
          </span>
        </button>
        {showSummaryBreakdown && (
          <div id="hahitantsoa-recorded-financial-breakdown" className="mt-4 pt-3 border-t border-slate-100 space-y-4 text-xs">
            {/* Espace & Location nue */}
            <div className="space-y-1.5">
              <span className="font-bold text-slate-800 uppercase block">Espace & Lieu de réception</span>
              <div className="flex justify-between items-center text-slate-700">
                <span>{draft.venue_name || "Lieu non spécifié"} ({draft.rental_type || "Location"})</span>
                <span className="font-semibold">{formatMoney(draft.space_rental_amount || 0)}</span>
              </div>
              {draft.bare_rental_composition && draft.bare_rental_composition.length > 0 ? (
                <div className="mt-1 pl-3 border-l-2 border-indigo-200 text-slate-500 space-y-0.5">
                  <span className="text-[10px] uppercase font-bold text-slate-400 block">Inclusions location nue :</span>
                  {draft.bare_rental_composition.map((item, idx) => (
                    <div key={idx} className="flex justify-between">
                      <span>• {item.quantity === 1 ? item.label : `${item.quantity} ${item.label}`}</span>
                      <span className="text-emerald-600 italic">Inclus</span>
                    </div>
                  ))}
                </div>
              ) : <p className="text-slate-500 italic">Composition de la location nue non archivée pour ce dossier.</p>}
            </div>

            {/* Lignes d'articles et packs */}
            <div className="pt-3 border-t border-slate-100 space-y-1.5">
              <span className="font-bold text-slate-800 uppercase block">Articles & Prestations</span>
              {draft.lines.length === 0 ? (
                <p className="text-slate-400 italic">Aucun matériel ou article inventorié.</p>
              ) : (
                <div className="space-y-1">
                  {draft.lines.map((line) => (
                    <div key={line.id} className="space-y-0.5">
                      <div className="flex justify-between items-center text-slate-700">
                        <span>{line.inventory_item_name} <span className="text-slate-400">x{line.quantity}</span></span>
                        <span className="font-semibold text-slate-900">{line.unit_rental_price == null ? "Prix non archivé" : formatMoney(Number(line.unit_rental_price) * line.quantity)}</span>
                      </div>
                      {line.inventory_item_kind === "material_pack" && <p className="text-slate-400 italic text-[11px]">Détail non archivé pour ce dossier</p>}
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Services */}
            {draft.service_notes && (
              <div className="pt-3 border-t border-slate-100 space-y-1.5">
                <span className="font-bold text-slate-800 uppercase block">Services enregistrés dans le dossier</span>
                <p className="text-slate-600 whitespace-pre-line">{draft.service_notes}</p>
              </div>
            )}

            {/* Séquestres hors CA */}
            <div className="pt-3 border-t border-slate-200 bg-amber-50/40 -mx-4 -mb-4 p-3 rounded-b-xl space-y-1 text-slate-600">
              <span className="text-[10px] font-bold text-amber-900 uppercase block">Montants séparés du loyer :</span>
              <div className="flex justify-between items-center text-slate-700">
                <span>Dépôt de garantie (Caution Article 7)</span>
                <span className="font-bold text-amber-800">{formatMoney(cautionAmount)}</span>
              </div>
              {!Number((draft as { caution_amount?: string }).caution_amount) && <p className="text-[11px]">Caution selon la configuration actuelle ; montant historique non archivé.</p>}
              {nightSecurityRequiredAmount > 0 && (
                <div className="flex justify-between items-center text-purple-900">
                  <span>Sécurité nocturne obligatoire (Nuit 2)</span>
                  <span className="font-bold">{formatMoney(nightSecurityRequiredAmount)}</span>
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* ── Section 2 : Tableau Détaillé des Articles & Lignes Événement ────── */}
      <div className="rounded-2xl border border-slate-200/80 bg-white p-6 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-4 mb-4">
          <div>
            <h2 className="text-lg font-bold text-slate-800 flex items-center gap-2">
              <i className="fa-solid fa-boxes-stacked text-indigo-600"></i> Matériel, Mobilier & Prestations de l'Événement
            </h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Lieu de réception : <span className="font-semibold text-slate-700">{draft.venue_name || "Non spécifié"}</span>
              {draft.space_rental_amount && <span> · Forfait salle : <strong className="text-slate-900">{formatMoney(draft.space_rental_amount)}</strong></span>}
            </p>
          </div>
          <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-bold text-slate-700">
            {draft.lines.length} ligne(s) d'articles
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm text-slate-700">
            <thead className="bg-slate-50 text-xs font-bold uppercase text-slate-500 border-b border-slate-200">
              <tr>
                <th className="py-3 px-4">Désignation / Article</th>
                <th className="py-3 px-4">Catégorie</th>
                <th className="py-3 px-4 text-center">Quantité</th>
                <th className="py-3 px-4">Notes d'installation / Emplacement</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {/* Premier élément : Location nue avec la composition issue des réglages / snapshot */}
              {(draft.venue_name || draft.rental_type) && (
                <tr key="venue-line" className="bg-indigo-50/30">
                  <td className="py-3 px-4">
                    <div className="font-bold text-indigo-950 flex items-center gap-2">
                      <i className="fa-solid fa-landmark text-indigo-600"></i>
                      <span>Location nue</span>
                    </div>
                    {bareRentalItems.length > 0 && (
                      <ul className="mt-1.5 ml-6 space-y-0.5 text-xs text-slate-600 list-disc">
                        {bareRentalItems.map((item, idx) => (
                          <li key={idx}>
                            {item.quantity === 1
                              ? item.label
                              : `${String(item.quantity).padStart(3, "0")} ${item.label}`}
                          </li>
                        ))}
                      </ul>
                    )}
                  </td>
                  <td className="py-3 px-4">
                    <span className="rounded-md bg-indigo-100 px-2 py-0.5 text-xs font-semibold text-indigo-800">
                      Salle de réception
                    </span>
                  </td>
                  <td className="py-3 px-4 text-center font-bold">1 événement</td>
                  <td className="py-3 px-4 text-xs text-slate-600">
                    {draft.location_details || draft.venue_name || "Mise à disposition complète de l'espace"}
                  </td>
                </tr>
              )}

              {draft.lines.length === 0 ? (
                <tr key="empty-lines">
                  <td colSpan={4} className="py-6 text-center text-slate-400 italic">
                    Aucune ligne d'article ou de mobilier associée à ce dossier.
                  </td>
                </tr>
              ) : (
                draft.lines.map((line) => (
                  <tr key={line.id} className="hover:bg-slate-50/70 transition-colors">
                    <td className="py-3 px-4 font-semibold text-slate-900">
                      {line.inventory_item_name}
                    </td>
                    <td className="py-3 px-4">
                      {itemKindBadge(line.inventory_item_kind)}
                    </td>
                    <td className="py-3 px-4 text-center font-bold text-slate-900">
                      {line.quantity}
                    </td>
                    <td className="py-3 px-4 text-xs text-slate-500">
                      {line.notes || "—"}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {draft.service_notes && (
          <div className="mt-4 rounded-xl bg-amber-50/60 border border-amber-200/60 p-3.5 text-xs text-amber-900 flex items-start gap-2.5">
            <i className="fa-solid fa-bell-concierge text-amber-600 text-sm mt-0.5"></i>
            <div>
              <span className="font-bold block">Prestations de services associées</span>
              <p className="mt-0.5 whitespace-pre-line">{draft.service_notes}</p>
            </div>
          </div>
        )}
      </div>

      {/* ── Section 3 : Onglets Opérationnels Hahitantsoa (Documents, Préparation, Sortie, Retour, Casse, Caution, Avenants) ── */}
      <div className="rounded-2xl border border-slate-200/80 bg-white shadow-sm overflow-hidden">
        {/* Tab Headers */}
        <div className="flex border-b border-slate-200 bg-slate-50/80 overflow-x-auto">
          {[
            { id: "contrat", label: "Documents & Devis", icon: "fa-file-signature" },
            { id: "prep", label: "Préparation", icon: "fa-clipboard-check" },
            { id: "sortie", label: "Sortie / Livraison", icon: "fa-truck-fast" },
            { id: "retour", label: "Retour / Restitution", icon: "fa-rotate-left" },
            { id: "casse", label: "Casse & Pertes", icon: "fa-heart-crack" },
            { id: "caution", label: "Caution & Solde", icon: "fa-money-bill-transfer" },
            { id: "avenants", label: "Avenants", icon: "fa-pen-ruler" },
          ].map((tab) => (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id as any)}
              className={`flex items-center gap-2 px-4 py-3.5 text-xs font-bold transition-all border-b-2 whitespace-nowrap cursor-pointer ${
                activeTab === tab.id
                  ? "border-indigo-600 bg-white text-indigo-700 shadow-xs"
                  : "border-transparent text-slate-500 hover:text-slate-800 hover:bg-slate-100/60"
              }`}
            >
              <i className={`fa-solid ${tab.icon} ${activeTab === tab.id ? "text-indigo-600" : "text-slate-400"}`}></i>
              <span>{tab.label}</span>
              {tab.id === "avenants" && amendments.length > 0 && (
                <span className="ml-1 px-1.5 py-0.2 rounded-full bg-indigo-100 text-indigo-800 text-[10px] font-bold">
                  {amendments.length}
                </span>
              )}
            </button>
          ))}
        </div>

        <div className="p-6">
          {/* ── 1. Onglet Documents & Devis ───────────────────────────────── */}
          {activeTab === "contrat" && (
            <div className="space-y-6">
              <div className="flex items-center justify-between border-b border-slate-100 pb-3">
                <div>
                  <h3 className="font-bold text-slate-800 text-base">Documents & Pièces contractuelles</h3>
                  <p className="text-xs text-slate-500 mt-0.5">Centralisation des pièces administratives, devis, bons et reçus</p>
                </div>
                <span className="text-xs font-bold text-slate-600">{documents.length} document(s) enregistré(s)</span>
              </div>

                <DossierAttachmentsPanel key={draft.id} domain="hahitantsoa" dossierId={draft.id} customerId={draft.customer_id} documents={documents} canWrite={canSensitiveWrite} canReplaceInitial={draft.status === "draft" && !draft.contract_signed_at && payments.length === 0} onReplaced={(signal) => refreshDossierFacts(signal)} onApplied={(signal, expected) => refreshDossierFacts(signal, true, expected)} />
                {caps?.canSensitiveWrite && canWriteFinancials && (
                  <CurrentContractFinancePanel key={`hahitantsoa:${draft.id}:${draft.updated_at}`} scope="hahitantsoa" dossierId={draft.id} />
                )}
                {fiscalDocuments.length > 0 && (
                  <section aria-label="Historique des pièces financières et logistiques" className="my-3 rounded-xl border border-slate-200 p-3">
                    <h4 className="text-sm font-semibold">Historique des factures, avoirs et bons de livraison</h4>
                    <p className="text-xs text-slate-600">Pièces enregistrées, y compris les versions antérieures. Le statut documentaire ne prouve ni le règlement ni la validité comptable.</p>
                    <ul className="mt-2 space-y-2">
                      {fiscalDocuments.map((doc) => {
                        const label = doc.document_type === "credit_note" ? "Avoir" : doc.document_type === "invoice" ? "Facture" : "Bon de livraison";
                        const status = doc.status === "voided" ? "Annulé (document)" : doc.status === "prepared" ? "Préparé" : doc.status === "issued" ? "Émis" : "Généré";
                        return (
                          <li key={doc.id} className="flex flex-wrap items-center justify-between gap-2 text-xs">
                            <span>{label} — {doc.document_reference || doc.id} · {status} · {formatOperationalRevision(doc)}</span>
                            {(doc.status === "generated" || doc.status === "issued") && (
                              <button type="button" className="underline text-indigo-700" onClick={() => setPreviewModal({ title: label + " — " + (doc.document_reference || doc.id), documentInstanceId: doc.id, templateKey: doc.template_key })}>Consulter la pièce</button>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </section>
                )}
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                {/* Proforma */}
                <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4 flex flex-col justify-between">
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <div className="flex items-center gap-2">
                        <div className="w-9 h-9 rounded-lg bg-indigo-100 text-indigo-600 flex items-center justify-center text-base">
                          <i className="fa-solid fa-file-invoice"></i>
                        </div>
                        {proformaHistory.totalVersionsCount > 0 && (
                          <span className="text-[11px] font-mono font-bold px-1.5 py-0.5 rounded bg-slate-200 dark:bg-slate-700 text-slate-700 dark:text-slate-300">
                            {proformaHistory.currentOfficialVersion
                              ? `${proformaHistory.currentOfficialVersion.versionLabel} (Officiel)`
                              : proformaHistory.latestUsableVersion?.versionLabel || "v1"}
                          </span>
                        )}
                      </div>
                      <span className="rounded-full bg-indigo-100 px-2 py-0.5 text-[11px] font-bold text-indigo-800">
                        {proformaInstance ? proformaInstance.status : "Brouillon"}
                      </span>
                    </div>
                    <p className="font-bold text-slate-900 text-sm">Proforma / Devis</p>
                    <p className="text-xs text-slate-500 mt-1">
                      {proformaInstance
                        ? `Réf. ${proformaHistory.reference} • ${formatDateFr(proformaInstance.prepared_at || proformaInstance.created_at)}`
                        : "Disponible à l'aperçu"}
                    </p>

                    {proformaHistory.totalVersionsCount > 0 && (
                      <div className="flex items-center justify-between mt-3 pb-2 border-b border-slate-200/80">
                        <button
                          type="button"
                          onClick={() => setShowProformaHistoryModal(true)}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-semibold transition-colors cursor-pointer"
                          title="Consulter l'historique complet des versions du proforma"
                        >
                          <i className="fa-solid fa-clock-rotate-left"></i>
                          Historique ({proformaHistory.totalVersionsCount} version{proformaHistory.totalVersionsCount > 1 ? "s" : ""})
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleCreateProformaRevision()}
                          disabled={busy !== null}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-indigo-600 hover:bg-slate-100 text-xs font-semibold transition-colors cursor-pointer disabled:opacity-50"
                          title="Générer une nouvelle révision du proforma sous le même numéro"
                        >
                          {busy === "create-proforma-revision" ? (
                            <i className="fa-solid fa-spinner fa-spin"></i>
                          ) : (
                            <i className="fa-solid fa-plus"></i>
                          )}
                          Nouvelle révision
                        </button>
                      </div>
                    )}

                    {contractSigned && !proformaHistory.currentOfficialVersion && (
                      <p role="status" className="text-xs text-amber-700">Contrat appliqué — version officielle du proforma non identifiable.</p>
                    )}
                    {contractSigned && proformaHistory.currentOfficialVersion && (
                      <div className="pt-2 border-t border-slate-200 mt-2 space-y-1.5">
                        <div className="flex items-center justify-between">
                          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-bold bg-emerald-100 text-emerald-800">
                            <i className="fa-solid fa-circle-check text-emerald-600"></i>
                            <span>Converti en contrat officiel</span>
                            {proformaHistory.currentOfficialVersion && (
                              <span className="ml-0.5 opacity-90">({proformaHistory.currentOfficialVersion.versionLabel})</span>
                            )}
                          </span>
                          {contractSigned && draft.contract_signed_at && (
                            <span className="text-[11px] text-slate-500 font-medium">
                              Signé le {formatDateFr(draft.contract_signed_at)}
                            </span>
                          )}
                        </div>
                        {proformaHistory.hasPendingAmendment && (
                          <div className="text-[11px] font-semibold text-amber-700 flex items-center gap-1">
                            <i className="fa-solid fa-hourglass-half"></i>
                            <span>Révision {proformaHistory.latestVersion?.versionLabel} en attente d'avenant</span>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                  <div className="mt-4 pt-3 border-t border-slate-200 flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setPreviewModal({
                        title: `Proforma / Devis Hahitantsoa — ${proformaHistory.currentOfficialVersion?.versionLabel || proformaHistory.latestUsableVersion?.versionLabel || "v1"}`,
                        documentInstanceId: proformaInstance?.id || null,
                        templateKey: "hahitantsoa.proforma.v1",
                        type: "proforma",
                      })}
                      className="flex-1 rounded-lg bg-white border border-slate-200 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-50 transition-colors flex items-center justify-center gap-1 cursor-pointer"
                    >
                      <i className="fa-solid fa-eye text-indigo-600"></i> Aperçu
                    </button>
                    {!contractSigned && draft.status !== "confirmed" && (
                      <button
                        type="button"
                        onClick={() => onNavigate("reservation-new", `edit-hahitantsoa/${draft.id}`)}
                        className="rounded-lg bg-indigo-50 border border-indigo-200 px-2.5 py-1.5 text-xs font-bold text-indigo-700 hover:bg-indigo-100 transition-colors flex items-center gap-1 cursor-pointer"
                        title="Éditer le contenu du devis (articles, dates, services, remises) dans l'assistant"
                      >
                        <i className="fa-solid fa-pen-to-square"></i>
                        <span>Éditer le devis</span>
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => void generateDocument("hahitantsoa.proforma.v1", "Proforma / Devis")}
                      disabled={busy !== null}
                      title="Régénérer / actualiser le devis et la proforma avec les dernières modifications"
                      className="rounded-lg bg-slate-100 border border-slate-200 px-2.5 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-200 disabled:opacity-50 cursor-pointer"
                    >
                      <i className="fa-solid fa-arrows-rotate text-indigo-600"></i>
                    </button>
                  </div>
                </div>

                {/* Contrat */}
                <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4 flex flex-col justify-between">
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <div className="w-9 h-9 rounded-lg bg-amber-100 text-amber-700 flex items-center justify-center text-base">
                        <i className="fa-solid fa-file-contract"></i>
                      </div>
                      <span className={`rounded-full px-2 py-0.5 text-[11px] font-bold ${contractSigned ? "bg-emerald-100 text-emerald-800" : isContractExpired ? "bg-rose-100 text-rose-800" : contractDoc ? "bg-amber-100 text-amber-800" : "bg-slate-100 text-slate-800"}`}>
                        {contractSigned ? "Signé" : isContractExpired ? "Expiré" : contractDoc ? "Généré" : "Non généré"}
                      </span>
                    </div>
                    <p className="font-bold text-slate-900 text-sm">Contrat Officiel</p>
                    <p className="text-xs text-slate-500 mt-1">
                      {contractDoc ? `Généré le ${formatDateFr(contractDoc.prepared_at || contractDoc.created_at)}` : "Disponible à l'aperçu"}
                    </p>
                    {contractDoc?.valid_until && (
                      <p className={`text-[11px] mt-0.5 font-medium ${isContractExpired ? "text-rose-600 font-bold" : "text-slate-500"}`}>
                        {isContractExpired ? "Expiré le " : "Valide jusqu'au "}
                        {formatDateFr(contractDoc.valid_until)}
                      </p>
                    )}
                  </div>
                  <div className="mt-4 pt-3 border-t border-slate-200 flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setPreviewModal({
                        title: "Contrat Officiel Hahitantsoa",
                        documentInstanceId: contractDoc?.id,
                        templateKey: "hahitantsoa.contract.v1",
                        type: "contrat",
                      })}
                      className="flex-1 rounded-lg bg-white border border-slate-200 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-50 transition-colors flex items-center justify-center gap-1"
                    >
                      <i className="fa-solid fa-eye text-amber-600"></i> Aperçu
                    </button>
                    {!contractExists ? (
                      <button
                        type="button"
                        onClick={() => void generateDocument("hahitantsoa.contract.v1", "Contrat officiel")}
                        disabled={busy !== null}
                        className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50"
                      >
                        Générer
                      </button>
                    ) : isContractExpired && !contractSigned ? (
                      <button
                        type="button"
                        onClick={() => void generateDocument("hahitantsoa.contract.v1", "Contrat officiel")}
                        disabled={busy !== null}
                        title="Générer une nouvelle révision du contrat expiré"
                        className="rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-rose-700 disabled:opacity-50"
                      >
                        Renouveler
                      </button>
                    ) : null}
                  </div>
                </div>

                {/* Décharge de responsabilité */}
                <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4 flex flex-col justify-between">
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <div className="w-9 h-9 rounded-lg bg-teal-100 text-teal-700 flex items-center justify-center text-base">
                        <i className="fa-solid fa-shield-halved"></i>
                      </div>
                      <span className="rounded-full bg-teal-100 px-2 py-0.5 text-[11px] font-bold text-teal-800">
                        {dischargeDoc ? dischargeDoc.status : "Modèle officiel"}
                      </span>
                    </div>
                    <p className="font-bold text-slate-900 text-sm">Décharge de Responsabilité</p>
                    <p className="text-xs text-slate-500 mt-1">
                      {dischargeDoc ? `Généré le ${formatDateFr(dischargeDoc.prepared_at || dischargeDoc.created_at)}` : "Disponible à l'aperçu"}
                    </p>
                  </div>
                  <div className="mt-4 pt-3 border-t border-slate-200 flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setPreviewModal({
                        title: "Décharge de Responsabilité",
                        documentInstanceId: dischargeDoc?.id,
                        templateKey: "hahitantsoa.liability_release.v1",
                        type: "decharge",
                      })}
                      className="flex-1 rounded-lg bg-white border border-slate-200 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-50 transition-colors flex items-center justify-center gap-1"
                    >
                      <i className="fa-solid fa-eye text-teal-600"></i> Aperçu
                    </button>
                    {!dischargeDoc && (
                      <button
                        type="button"
                        onClick={() => void generateDocument("hahitantsoa.liability_release.v1", "Décharge de responsabilité")}
                        disabled={busy !== null}
                        className="rounded-lg bg-teal-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-teal-700 disabled:opacity-50"
                      >
                        Générer
                      </button>
                    )}
                  </div>
                </div>

                {/* Facture finale */}
                <div className={`rounded-xl border border-slate-200 bg-slate-50/50 p-4 flex flex-col justify-between ${invoiceBlockReason && !hasIssuedInvoice ? "grayscale" : ""}`}>
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <div className="w-9 h-9 rounded-lg bg-blue-100 text-blue-700 flex items-center justify-center text-base">
                        <i className="fa-solid fa-file-invoice-dollar"></i>
                      </div>
                      <span className="rounded-full bg-blue-100 px-2 py-0.5 text-[11px] font-bold text-blue-800">
                        {invoiceDoc ? invoiceDoc.status : "Facture"}
                      </span>
                    </div>
                    <p className="font-bold text-slate-900 text-sm">Facture Officielle</p>
                    <p className="text-xs text-slate-500 mt-1">
                      {hasIssuedInvoice && invoiceDoc ? `Émise le ${formatDateFr(invoiceDoc.prepared_at || invoiceDoc.created_at)}` : (invoiceBlockReason ?? "Disponible à l'aperçu")}
                    </p>
                  </div>
                  <div className="mt-4 pt-3 border-t border-slate-200 flex items-center gap-2">
                    <button
                      type="button"
                      disabled={Boolean(invoiceBlockReason) && !hasIssuedInvoice}
                      title={(!hasIssuedInvoice && invoiceBlockReason) || undefined}
                      onClick={() => setPreviewModal({
                        title: "Facture Officielle Hahitantsoa",
                        documentInstanceId: invoiceDoc?.id,
                        templateKey: "hahitantsoa.invoice.v1",
                        type: "facture",
                      })}
                      className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed flex-1 rounded-lg bg-white border border-slate-200 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-50 transition-colors flex items-center justify-center gap-1"
                    >
                      <i className="fa-solid fa-eye text-blue-600"></i> Aperçu
                    </button>
                    <button
                      type="button"
                      onClick={() => void generateDocument("hahitantsoa.invoice.v1", "Facture officielle")}
                      disabled={busy !== null || Boolean(invoiceBlockReason)}
                      aria-label={invoiceBlockReason ?? "Régénérer / actualiser la facture"}
                      title={invoiceBlockReason ?? "Régénérer / actualiser la facture avec les dernières modifications"}
                      className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed rounded-lg bg-slate-100 border border-slate-200 px-2.5 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-200"
                    >
                      <i className="fa-solid fa-arrows-rotate text-blue-600"></i>
                    </button>
                  </div>
                  {remainingTotalAmount > 0 && (
                    <p className="mt-2 text-[10px] text-amber-700 font-medium flex items-center gap-1">
                      <i className="fa-solid fa-circle-exclamation text-[9px]"></i>
                      <span>Émission verrouillée (solde dû : {formatMoney(remainingTotalAmount)})</span>
                    </p>
                  )}
                </div>

                {/* Bon de préparation interne */}
                <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4 flex flex-col justify-between">
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <div className="w-9 h-9 rounded-lg bg-indigo-100 text-indigo-700 flex items-center justify-center text-base">
                        <i className="fa-solid fa-boxes-packing"></i>
                      </div>
                      <span className="rounded-full bg-indigo-100 px-2 py-0.5 text-[11px] font-bold text-indigo-800">
                        {internalPrepDoc ? "Généré" : "Magasin"}
                      </span>
                    </div>
                    <p className="font-bold text-slate-900 text-sm">Bon de Préparation Interne</p>
                    <p className="text-xs text-slate-500 mt-1">
                      {internalPrepDoc ? `Généré le ${formatDateFr(internalPrepDoc.prepared_at || internalPrepDoc.created_at)}` : "Rassemblement magasinier"}
                    </p>
                  </div>
                  <div className="mt-4 pt-3 border-t border-slate-200 flex items-center gap-2">
                    <button
                      type="button"
                      aria-label="Éditer en direct le bon de préparation"
                      onClick={() => void handleOpenLiveEditor("shared.preparation_sheet.v1", "Bon de préparation interne")}
                      className="rounded-lg bg-indigo-50 border border-indigo-200 px-2.5 py-1.5 text-xs font-bold text-indigo-700 hover:bg-indigo-100 transition-colors flex items-center justify-center gap-1 cursor-pointer"
                      title="Éditer en direct (Google Docs style)"
                    >
                      <i className="fa-solid fa-file-pen"></i> Éditer
                    </button>
                    <button
                      type="button"
                      onClick={() => setPreviewModal({
                        title: "Bon de Préparation Interne (Logistique & Magasin)",
                        documentInstanceId: internalPrepDoc?.id,
                        templateKey: "shared.preparation_sheet.v1",
                        type: "bon_preparation",
                      })}
                      className="flex-1 rounded-lg bg-white border border-slate-200 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-50 transition-colors flex items-center justify-center gap-1 cursor-pointer"
                    >
                      <i className="fa-solid fa-eye text-indigo-600"></i> Aperçu
                    </button>
                    {!internalPrepDoc && (
                      <button
                        type="button"
                        onClick={() => void generateDocument("shared.preparation_sheet.v1", "Bon de préparation interne")}
                        disabled={busy !== null}
                        className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-700 disabled:opacity-50 cursor-pointer"
                      >
                        Générer
                      </button>
                    )}
                  </div>
                </div>

                {/* Checking de passation */}
                <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4 flex flex-col justify-between">
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <div className="w-9 h-9 rounded-lg bg-purple-100 text-purple-700 flex items-center justify-center text-base">
                        <i className="fa-solid fa-clipboard-check"></i>
                      </div>
                      <span className="rounded-full bg-purple-100 px-2 py-0.5 text-[11px] font-bold text-purple-800">
                        {prepSheetDoc ? "Généré" : "Passation"}
                      </span>
                    </div>
                    <p className="font-bold text-slate-900 text-sm">Checking de Passation</p>
                    <p className="text-xs text-slate-500 mt-1">
                      {prepSheetDoc ? `Généré le ${formatDateFr(prepSheetDoc.prepared_at || prepSheetDoc.created_at)}` : "Pointage & passation sur site"}
                    </p>
                  </div>
                  <div className="mt-4 pt-3 border-t border-slate-200 flex items-center gap-2">
                    <button
                      type="button"
                      aria-label="Éditer en direct la passation"
                      onClick={() => void handleOpenLiveEditor("hahitantsoa.preparation_sheet.v1", "Checking de passation")}
                      className="rounded-lg bg-purple-50 border border-purple-200 px-2.5 py-1.5 text-xs font-bold text-purple-700 hover:bg-purple-100 transition-colors flex items-center justify-center gap-1 cursor-pointer"
                      title="Éditer en direct (Google Docs style)"
                    >
                      <i className="fa-solid fa-file-pen"></i> Éditer
                    </button>
                    <button
                      type="button"
                      onClick={() => setPreviewModal({
                        title: "Checking de Passation Hahitantsoa",
                        documentInstanceId: prepSheetDoc?.id,
                        templateKey: "hahitantsoa.preparation_sheet.v1",
                        type: "fiche_preparation",
                      })}
                      className="flex-1 rounded-lg bg-white border border-slate-200 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-50 transition-colors flex items-center justify-center gap-1 cursor-pointer"
                    >
                      <i className="fa-solid fa-eye text-purple-600"></i> Aperçu
                    </button>
                    {!prepSheetDoc && (
                      <button
                        type="button"
                        onClick={() => void generateDocument("hahitantsoa.preparation_sheet.v1", "Checking de passation")}
                        disabled={busy !== null}
                        className="rounded-lg bg-purple-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-purple-700 disabled:opacity-50 cursor-pointer"
                      >
                        Générer
                      </button>
                    )}
                  </div>
                </div>

                {/* Bon de livraison */}
                <div className={`rounded-xl border border-slate-200 bg-slate-50/50 p-4 flex flex-col justify-between ${deliveryBlockReason && !hasIssuedDeliveryNote ? "grayscale" : ""}`}>
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <div className="w-9 h-9 rounded-lg bg-emerald-100 text-emerald-700 flex items-center justify-center text-base">
                        <i className="fa-solid fa-truck"></i>
                      </div>
                      <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-bold text-emerald-800">
                        {deliveryNoteDoc ? deliveryNoteDoc.status : "Livraison"}
                      </span>
                    </div>
                    <p className="font-bold text-slate-900 text-sm">Bon de Livraison / Sortie</p>
                    <p className="text-xs text-slate-500 mt-1">
                      {hasIssuedDeliveryNote && deliveryNoteDoc ? `Généré le ${formatDateFr(deliveryNoteDoc.prepared_at || deliveryNoteDoc.created_at)}` : (deliveryBlockReason ?? "Mise à disposition")}
                    </p>
                  </div>
                  <div className="mt-4 pt-3 border-t border-slate-200 flex items-center gap-2">
                    <button
                      type="button"
                      disabled={Boolean(deliveryBlockReason) && !hasIssuedDeliveryNote}
                      title={(!hasIssuedDeliveryNote && deliveryBlockReason) || undefined}
                      onClick={() => setPreviewModal({
                        title: "Bon de Livraison Hahitantsoa",
                        documentInstanceId: deliveryNoteDoc?.id,
                        templateKey: "hahitantsoa.delivery_note.v1",
                        type: "bon_livraison",
                      })}
                      className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed flex-1 rounded-lg bg-white border border-slate-200 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-50 transition-colors flex items-center justify-center gap-1"
                    >
                      <i className="fa-solid fa-eye text-emerald-600"></i> Aperçu
                    </button>
                    {!deliveryNoteDoc && (
                      <button
                        type="button"
                        onClick={() => void generateDocument("hahitantsoa.delivery_note.v1", "Bon de livraison")}
                        disabled={busy !== null || Boolean(deliveryBlockReason)}
                        className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-emerald-700"
                      >
                        Générer
                      </button>
                    )}
                  </div>
                </div>
              </div>

              <DossierCommercialSignatureSection
                activity="hahitantsoa"
                dossierId={draft.id}
                refreshKey={signatureRefreshKey}
                onStateMutated={() => setRevisionRefreshKey((value) => value + 1)}
              />
                {canSensitiveWrite && draft.contract_signed_at && (
                  <PreconfirmationRevisionPanel
                    key={`preconfirmation-${draft.id}`}
                    scope="hahitantsoa"
                    dossierId={draft.id}
                    refreshKey={revisionRefreshKey}
                    onSignatureTargetChanged={() => setSignatureRefreshKey((value) => value + 1)}
                    onRevisionApplied={() => void load()}
                  />
                )}

              {/* Historique des versements avec bouton reçu de paiement officiel */}
              <div className="mt-6 rounded-xl border border-slate-200 bg-white p-5">
                <div className="flex items-center justify-between border-b border-slate-100 pb-3 mb-4">
                  <h4 className="font-bold text-slate-800 text-sm flex items-center gap-2">
                    <i className="fa-solid fa-receipt text-indigo-600"></i> Reçus et Justificatifs des Paiements Encaissés
                  </h4>
                  <span className="text-xs font-bold text-slate-700">{payments.length} règlement(s)</span>
                </div>

                {payments.length === 0 ? (
                  <p className="text-xs text-slate-400 italic text-center py-4">Aucun versement enregistré pour ce dossier.</p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs text-slate-700">
                      <thead className="bg-slate-50 font-bold uppercase text-slate-500 border-b border-slate-200">
                        <tr>
                          <th className="py-2.5 px-3">Date</th>
                          <th className="py-2.5 px-3">Type</th>
                          <th className="py-2.5 px-3">Mode</th>
                          <th className="py-2.5 px-3 text-right">Montant</th>
                          <th className="py-2.5 px-3">Statut</th>
                          <th className="py-2.5 px-3 text-center">Reçu Officiel</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {payments.map((p, idx) => (
                          <tr key={p.id || `payment-${idx}`} className="hover:bg-slate-50/60">
                            <td className="py-2.5 px-3 font-semibold">{formatDateFr(p.paid_at || p.created_at)}</td>
                            <td className="py-2.5 px-3 capitalize">
                              {p.payment_kind
                                ? p.payment_kind === "deposit"
                                  ? "Versement contractuel"
                                  : p.payment_kind
                                : "Versement contractuel"}
                            </td>
                            <td className="py-2.5 px-3 capitalize">{p.payment_method || "Espèces"}</td>
                            <td className="py-2.5 px-3 text-right font-bold text-slate-900">{formatMoney(p.amount)}</td>
                            <td className="py-2.5 px-3">
                              <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-bold text-emerald-800">
                                {p.payment_status || "Confirmé"}
                              </span>
                            </td>
                            <td className="py-2.5 px-3 text-center">
                              <button
                                type="button"
                        disabled={!p.receipt_document?.id}
                        title={!p.receipt_document?.id ? "Reçu officiel indisponible : actualisez le dossier" : "Ouvrir le reçu officiel"}
                                onClick={() => setPreviewModal({
                                  title: `Reçu de paiement (${formatMoney(p.amount)})`,
                                  documentInstanceId: p.receipt_document?.id,
                                  templateKey: "hahitantsoa.payment_receipt.v1",
                                  type: "recu_paiement",
                                })}
                                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-50 border border-indigo-200 px-2.5 py-1 font-bold text-indigo-700 hover:bg-indigo-100 transition-colors text-[11px]"
                              >
                                <i className="fa-solid fa-receipt text-indigo-600"></i> {p.receipt_document?.id ? "Reçu" : "Reçu indisponible"}
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* ── 2. Onglet Préparation ─────────────────────────────────────── */}
          {activeTab === "prep" && (
            <div className="space-y-6">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
                <div>
                  <h3 className="font-bold text-slate-800 text-base flex items-center gap-2">
                    <i className="fa-solid fa-box-open text-indigo-600"></i> Préparation Logistique & Pointage Matériel
                  </h3>
                  <p className="text-xs text-slate-500 mt-0.5">
                    Fiche de préparation pour les magasiniers et le personnel avant l'événement ou le départ
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {/* Bon de préparation interne */}
                  <button
                    type="button"
                    aria-label="Éditer en direct le bon de préparation"
                    onClick={() => void handleOpenLiveEditor("shared.preparation_sheet.v1", "Bon de préparation interne")}
                    className="flex items-center gap-1.5 rounded-xl border border-indigo-200 bg-indigo-50 px-3 py-2 font-bold text-indigo-700 hover:bg-indigo-100 text-xs shadow-2xs transition-colors cursor-pointer"
                    title="Éditer en direct (Google Docs style)"
                  >
                    <i className="fa-solid fa-file-pen text-indigo-600"></i> Éditer en direct
                  </button>
                  <button
                    type="button"
                    onClick={() => setPreviewModal({
                      title: "Bon de Préparation Interne (Logistique & Magasin)",
                      documentInstanceId: internalPrepDoc?.id,
                      templateKey: "shared.preparation_sheet.v1",
                      type: "bon_preparation",
                    })}
                    className="flex items-center gap-1.5 rounded-xl border border-indigo-200 bg-white px-3 py-2 font-bold text-indigo-700 hover:bg-indigo-50 text-xs shadow-2xs transition-colors cursor-pointer"
                  >
                    <i className="fa-solid fa-boxes-packing text-indigo-600"></i> Aperçu Bon Préparation
                  </button>
                  {!internalPrepDoc && (
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void generateDocument("shared.preparation_sheet.v1", "Bon de préparation interne")}
                      className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-3.5 py-2 font-bold text-white hover:bg-indigo-700 disabled:opacity-50 text-xs shadow-sm transition-colors cursor-pointer"
                    >
                      <i className="fa-solid fa-plus"></i> Générer Bon Interne
                    </button>
                  )}

                  {/* Checking de passation */}
                  <button
                    type="button"
                    aria-label="Éditer en direct la passation"
                    onClick={() => void handleOpenLiveEditor("hahitantsoa.preparation_sheet.v1", "Checking de passation")}
                    className="flex items-center gap-1.5 rounded-xl border border-purple-200 bg-purple-50 px-3 py-2 font-bold text-purple-700 hover:bg-purple-100 text-xs shadow-2xs transition-colors cursor-pointer"
                    title="Éditer en direct (Google Docs style)"
                  >
                    <i className="fa-solid fa-file-pen text-purple-600"></i> Éditer en direct
                  </button>
                  <button
                    type="button"
                    onClick={() => setPreviewModal({
                      title: "Checking de Passation Hahitantsoa",
                      documentInstanceId: prepSheetDoc?.id,
                      templateKey: "hahitantsoa.preparation_sheet.v1",
                      type: "fiche_preparation",
                    })}
                    className="flex items-center gap-1.5 rounded-xl border border-purple-200 bg-white px-3 py-2 font-bold text-purple-700 hover:bg-purple-50 text-xs shadow-2xs transition-colors cursor-pointer"
                  >
                    <i className="fa-solid fa-clipboard-check text-purple-600"></i> Aperçu Checking Passation
                  </button>
                  {!prepSheetDoc && (
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void generateDocument("hahitantsoa.preparation_sheet.v1", "Checking de passation")}
                      className="flex items-center gap-1.5 rounded-xl bg-purple-600 px-3.5 py-2 font-bold text-white hover:bg-purple-700 disabled:opacity-50 text-xs shadow-sm transition-colors cursor-pointer"
                    >
                      <i className="fa-solid fa-plus"></i> Générer Passation
                    </button>
                  )}
                </div>
              </div>

              {/* Checklist table */}
              <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
                <table className="w-full text-left text-xs text-slate-700">
                  <thead className="bg-slate-50 font-bold uppercase text-slate-500 border-b border-slate-200">
                    <tr>
                      <th className="py-3 px-4 w-12 text-center">Vérifié</th>
                      <th className="py-3 px-4">Article / Matériel</th>
                      <th className="py-3 px-4">Catégorie</th>
                      <th className="py-3 px-4 text-center">Quantité demandée</th>
                      <th className="py-3 px-4">Emplacement / Consignes</th>
                      <th className="py-3 px-4">État de préparation</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {draft.lines.map((line) => {
                      const isChecked = Boolean(prepCheckedItems[line.id]);
                      return (
                        <tr key={line.id} className={isChecked ? "bg-emerald-50/40" : "hover:bg-slate-50"}>
                          <td className="py-3 px-4 text-center">
                            <input
                              type="checkbox"
                              checked={isChecked}
                              onChange={(e) => setPrepCheckedItems({ ...prepCheckedItems, [line.id]: e.target.checked })}
                              className="w-4 h-4 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500 cursor-pointer"
                            />
                          </td>
                          <td className="py-3 px-4 font-bold text-slate-900">{line.inventory_item_name}</td>
                          <td className="py-3 px-4">{itemKindBadge(line.inventory_item_kind)}</td>
                          <td className="py-3 px-4 text-center font-black text-slate-900 text-sm">{line.quantity}</td>
                          <td className="py-3 px-4 text-slate-500">{line.notes || "Zone de stockage standard"}</td>
                          <td className="py-3 px-4">
                            {isChecked ? (
                              <span className="rounded-full bg-emerald-100 px-2.5 py-0.5 text-[11px] font-bold text-emerald-800 flex items-center gap-1 w-fit">
                                <i className="fa-solid fa-check text-[10px]"></i> Prêt / Rassemblé
                              </span>
                            ) : (
                              <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-[11px] font-bold text-amber-800 flex items-center gap-1 w-fit">
                                <i className="fa-solid fa-hourglass-half text-[10px]"></i> À préparer
                              </span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* ── 3. Onglet Sortie / Livraison ──────────────────────────────── */}
          {activeTab === "sortie" && (
            <div className="space-y-6">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
                <div>
                  <h3 className="font-bold text-slate-800 text-base flex items-center gap-2">
                    <i className="fa-solid fa-truck-fast text-indigo-600"></i> Sortie / Livraison du Matériel et Remise des Clés
                  </h3>
                  <p className="text-xs text-slate-500 mt-0.5">
                    Émission du bon de livraison / passation et suivi de la remise des clés, des articles et de l'espace
                  </p>
                  {deliveryBlockReason && !hasIssuedDeliveryNote && (
                    <p className="mt-1 text-xs text-slate-700">{deliveryBlockReason}</p>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={Boolean(deliveryBlockReason) && !hasIssuedDeliveryNote}
                    title={(!hasIssuedDeliveryNote && deliveryBlockReason) || undefined}
                    onClick={() => setPreviewModal({
                      title: "Bon de Livraison / Sortie Hahitantsoa",
                      documentInstanceId: deliveryNoteDoc?.id,
                      templateKey: "hahitantsoa.delivery_note.v1",
                      type: "bon_livraison",
                    })}
                    className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5 rounded-xl border border-emerald-200 bg-white px-3.5 py-2 font-bold text-emerald-700 hover:bg-emerald-50 text-xs shadow-2xs transition-colors"
                  >
                    <i className="fa-solid fa-eye text-emerald-600"></i> Aperçu Bon de Sortie / Livraison
                  </button>
                  {!deliveryNoteDoc && (
                    <button
                      type="button"
                      disabled={busy !== null || Boolean(deliveryBlockReason)}
                      onClick={() => void generateDocument("hahitantsoa.delivery_note.v1", "Bon de livraison")}
                      className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5 rounded-xl bg-emerald-600 px-4 py-2 font-bold text-white hover:bg-emerald-700 text-xs shadow-sm transition-colors"
                    >
                      <i className="fa-solid fa-truck"></i> Émettre le Bon
                    </button>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4 space-y-3">
                  <h4 className="font-bold text-slate-900 text-sm flex items-center gap-2">
                    <i className="fa-solid fa-location-dot text-rose-500"></i> Détails de Mise à Disposition & Remise des Clés
                  </h4>
                  <div className="text-xs text-slate-600 space-y-1.5">
                    <p><strong className="text-slate-800">Lieu / Salle :</strong> {draft.venue_name || "Locaux de l'entreprise"}</p>
                    <p><strong className="text-slate-800">Horaires :</strong> Du {formatDateTimeFr(draft.start_at)} au {formatDateTimeFr(draft.end_at)}</p>
                    <p><strong className="text-slate-800">Détails d'accès :</strong> {draft.location_details || "Standard"}</p>
                  </div>
                </div>

                <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-4 space-y-3">
                  <h4 className="font-bold text-slate-900 text-sm flex items-center gap-2">
                    <i className="fa-solid fa-signature text-teal-600"></i> Signature et Responsables
                  </h4>
                  <div className="text-xs text-slate-600 space-y-1.5">
                    <p><strong className="text-slate-800">Client / Réceptionnaire :</strong> {draft.customer_display_name}</p>
                    <p><strong className="text-slate-800">État du Bon :</strong> {deliveryNoteDoc ? "Généré et prêt pour signature" : "En attente d'émission"}</p>
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* ── 4. Onglet Retour / Restitution ────────────────────────────── */}
          {activeTab === "retour" && (
            <div className="space-y-6">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
                <div>
                  <h3 className="font-bold text-slate-800 text-base flex items-center gap-2">
                    <i className="fa-solid fa-rotate-left text-indigo-600"></i> Retour de Matériel & Restitution (État des Lieux de Sortie)
                  </h3>
                  <p className="text-xs text-slate-500 mt-0.5">
                    Contrôle de l'état des articles retournés et état des lieux de sortie après l'événement
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => onNavigate("logistics-returns", `hahitantsoa:${draft.id}`)}
                    className="flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 font-bold text-slate-700 hover:bg-slate-50 text-xs shadow-2xs transition-colors"
                  >
                    <i className="fa-solid fa-truck-ramp-box text-slate-600"></i> Ouvrir dans Retours logistiques
                  </button>
                  <button
                    type="button"
                    onClick={() => setPreviewModal({
                      title: "Bon de Retour Officiel",
                      documentInstanceId: returnNoteDoc?.id,
                      templateKey: "shared.return_note.v1",
                      type: "bon_retour",
                    })}
                    className="flex items-center gap-1.5 rounded-xl border border-blue-200 bg-white px-3.5 py-2 font-bold text-blue-700 hover:bg-blue-50 text-xs shadow-2xs transition-colors"
                  >
                    <i className="fa-solid fa-eye text-blue-600"></i> Aperçu Bon de Retour
                  </button>
                  {!returnNoteDoc && (
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void generateDocument("shared.return_note.v1", "Bon de retour")}
                      className="flex items-center gap-1.5 rounded-xl bg-blue-600 px-4 py-2 font-bold text-white hover:bg-blue-700 disabled:opacity-50 text-xs shadow-sm transition-colors"
                    >
                      <i className="fa-solid fa-rotate-left"></i> Émettre le Bon
                    </button>
                  )}
                </div>
              </div>

              {/* Status banner for Return Operation */}
              {currentReturnOp ? (
                <div className={`rounded-xl border p-4 flex flex-wrap items-center justify-between gap-3 ${
                  currentReturnOp.status === "validated"
                    ? "border-emerald-200 bg-emerald-50/60"
                    : "border-amber-200 bg-amber-50/60"
                }`}>
                  <div>
                    <span className={`font-bold text-sm flex items-center gap-2 ${
                      currentReturnOp.status === "validated" ? "text-emerald-900" : "text-amber-900"
                    }`}>
                      <i className={`fa-solid ${currentReturnOp.status === "validated" ? "fa-circle-check text-emerald-600" : "fa-clock text-amber-600"}`}></i>
                      {currentReturnOp.status === "validated"
                        ? "Opération de retour réceptionnée et validée"
                        : "Opération de retour enregistrée (Brouillon en cours)"}
                    </span>
                    <p className={`text-xs mt-0.5 ${currentReturnOp.status === "validated" ? "text-emerald-700" : "text-amber-700"}`}>
                      {currentReturnOp.status === "validated"
                        ? `Validée le ${formatDateTimeFr(currentReturnOp.validated_at || currentReturnOp.created_at || undefined)} — Stock réintégré en inventaire.`
                        : `Créée le ${formatDateTimeFr(currentReturnOp.created_at)} — En attente de validation définitive.`}
                    </p>
                  </div>
                  {currentReturnOp.status === "draft" && (
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={handleValidateReturn}
                      className="flex items-center gap-1.5 rounded-xl bg-emerald-600 px-4 py-2 font-bold text-white hover:bg-emerald-700 disabled:opacity-50 text-xs shadow-sm transition-colors"
                    >
                      <i className="fa-solid fa-check"></i> Valider l'opération de retour
                    </button>
                  )}
                </div>
              ) : (
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <span className="font-bold text-slate-800 text-sm flex items-center gap-2">
                      <i className="fa-solid fa-circle-info text-slate-500"></i> Aucune opération de retour enregistrée
                    </span>
                    <p className="text-xs text-slate-500 mt-0.5">
                      Renseignez l'état des articles ci-dessous et enregistrez pour créer l'opération de retour persistée.
                    </p>
                  </div>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={handleCreateReturn}
                    className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 font-bold text-white hover:bg-indigo-700 disabled:opacity-50 text-xs shadow-sm transition-colors"
                  >
                    <i className="fa-solid fa-floppy-disk"></i> Enregistrer l'opération de retour
                  </button>
                </div>
              )}

              {/* Inspection list */}
              <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
                <table className="w-full text-left text-xs text-slate-700">
                  <thead className="bg-slate-50 font-bold uppercase text-slate-500 border-b border-slate-200">
                    <tr>
                      <th className="py-3 px-4">Article</th>
                      <th className="py-3 px-4 text-center">Quantité louée</th>
                      <th className="py-3 px-4 text-center">Quantité retournée</th>
                      <th className="py-3 px-4">État au retour</th>
                      <th className="py-3 px-4">Remarques</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {draft.lines.map((line) => {
                      const returnState = returnCheckedItems[line.id] || { returned: line.quantity, status: "conforme" };
                      const opLine = currentReturnOp?.lines.find((ol) => ol.inventory_item === line.inventory_item_id);
                      const isOpValidated = currentReturnOp?.status === "validated";
                      return (
                        <tr key={line.id} className="hover:bg-slate-50">
                          <td className="py-3 px-4 font-bold text-slate-900">{line.inventory_item_name}</td>
                          <td className="py-3 px-4 text-center font-bold">{line.quantity}</td>
                          <td className="py-3 px-4 text-center">
                            {isOpValidated ? (
                              <span className="font-bold text-slate-800">{opLine ? opLine.returned_quantity : line.quantity}</span>
                            ) : (
                              <input
                                type="number"
                                min="0"
                                max={line.quantity}
                                value={returnState.returned}
                                onChange={(e) => setReturnCheckedItems({
                                  ...returnCheckedItems,
                                  [line.id]: { ...returnState, returned: Number(e.target.value) },
                                })}
                                className="w-16 rounded border border-slate-300 px-2 py-1 text-center font-bold"
                              />
                            )}
                          </td>
                          <td className="py-3 px-4">
                            {isOpValidated ? (
                              <span className={`inline-block rounded-md px-2 py-0.5 text-xs font-semibold ${
                                (opLine?.condition_status === "damaged" || opLine?.damaged_quantity)
                                  ? "bg-rose-100 text-rose-700"
                                  : (opLine?.condition_status === "missing" || opLine?.missing_quantity)
                                  ? "bg-amber-100 text-amber-800"
                                  : "bg-emerald-100 text-emerald-700"
                              }`}>
                                {(opLine?.condition_status === "damaged" || opLine?.damaged_quantity)
                                  ? "Dégradé / Cassé"
                                  : (opLine?.condition_status === "missing" || opLine?.missing_quantity)
                                  ? "Manquant / Perdu"
                                  : "Conforme / Intact"}
                              </span>
                            ) : (
                              <select
                                value={returnState.status}
                                onChange={(e) => setReturnCheckedItems({
                                  ...returnCheckedItems,
                                  [line.id]: { ...returnState, status: e.target.value as any },
                                })}
                                className="rounded border border-slate-300 px-2 py-1 text-xs font-semibold"
                              >
                                <option value="conforme">Conforme / Intact</option>
                                <option value="degrade">Dégradé / Cassé</option>
                                <option value="manquant">Manquant / Perdu</option>
                              </select>
                            )}
                          </td>
                          <td className="py-3 px-4 text-slate-400">
                            {isOpValidated ? (opLine?.notes || "R.A.S.") : "R.A.S."}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* ── 5. Onglet Casse & Pertes ───────────────────────────────────── */}
          {activeTab === "casse" && (
            <div className="space-y-6">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
                <div>
                  <h3 className="font-bold text-slate-800 text-base flex items-center gap-2">
                    <i className="fa-solid fa-heart-crack text-rose-500"></i> Casse & Pertes de Matériel (Grille Tarifaire)
                  </h3>
                  <p className="text-xs text-slate-500 mt-0.5">
                    Grille tarifaire et évaluation de casse selon le barème officiel ou devis de réparation
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => onNavigate("breakage-loss", `hahitantsoa:${draft.id}`)}
                    className="flex items-center gap-1.5 rounded-xl border border-rose-200 bg-white px-3.5 py-2 font-bold text-rose-700 hover:bg-rose-50 text-xs shadow-2xs transition-colors"
                  >
                    <i className="fa-solid fa-scale-balanced text-rose-600"></i> Ouvrir le règlement casse réel
                  </button>
                  <button
                    type="button"
                    onClick={() => setPreviewModal({
                      title: "Facture de Casse / Remise en État",
                      documentInstanceId: breakageDoc?.id,
                      templateKey: "hahitantsoa.breakage_repair_invoice.v1",
                      type: "facture_casse",
                    })}
                    className="flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 font-bold text-slate-700 hover:bg-slate-50 text-xs shadow-2xs transition-colors"
                  >
                    <i className="fa-solid fa-eye text-slate-600"></i> Aperçu Facture de Casse
                  </button>
                  {!breakageDoc && (
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => void generateDocument("hahitantsoa.breakage_repair_invoice.v1", "Facture de casse")}
                      className="flex items-center gap-1.5 rounded-xl bg-rose-600 px-4 py-2 font-bold text-white hover:bg-rose-700 disabled:opacity-50 text-xs shadow-sm transition-colors"
                    >
                      <i className="fa-solid fa-file-invoice-dollar"></i> Émettre Facture Casse
                    </button>
                  )}
                </div>
              </div>

              {/* Status banner for settlement */}
              {currentSettlement ? (
                <div className={`rounded-xl border p-4 space-y-2 ${
                  currentSettlement.settlement_status === "validated"
                    ? "border-emerald-200 bg-emerald-50/60"
                    : "border-amber-200 bg-amber-50/60"
                }`}>
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <span className={`font-bold text-sm flex items-center gap-2 ${
                        currentSettlement.settlement_status === "validated" ? "text-emerald-900" : "text-amber-900"
                      }`}>
                        <i className={`fa-solid ${currentSettlement.settlement_status === "validated" ? "fa-circle-check text-emerald-600" : "fa-clock text-amber-600"}`}></i>
                        {currentSettlement.settlement_status === "validated"
                          ? "Règlement de casse validé"
                          : "Règlement de casse en cours (Brouillon)"}
                      </span>
                      <p className={`text-xs mt-0.5 ${currentSettlement.settlement_status === "validated" ? "text-emerald-700" : "text-amber-700"}`}>
                        {currentSettlement.settlement_status === "validated"
                          ? `Validé le ${formatDateTimeFr(currentSettlement.validated_at || currentSettlement.created_at || undefined)}.`
                          : `Créé le ${formatDateTimeFr(currentSettlement.created_at)} — En attente de validation.`}
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      {currentSettlement.settlement_status === "validated" && (
                        currentExecution?.status === "executed" ? (
                          <span className="rounded-full bg-emerald-100 px-3 py-1 text-xs font-bold text-emerald-800 border border-emerald-300">
                            <i className="fa-solid fa-check-double mr-1"></i> Règlement exécuté ({formatDateTimeFr(currentExecution.executed_at || undefined)})
                          </span>
                        ) : (
                          <button
                            type="button"
                            onClick={() => onNavigate("breakage-loss", `hahitantsoa:${draft.id}`)}
                            className="rounded-xl bg-tit-600 px-4 py-2 font-bold text-white hover:bg-tit-700 text-xs shadow-sm transition-colors"
                          >
                            <i className="fa-solid fa-play mr-1.5"></i> Exécuter le règlement
                          </button>
                        )
                      )}
                      {currentSettlement.settlement_status === "draft" && (
                        <button
                          type="button"
                          disabled={busy !== null}
                          onClick={handleValidateSettlementFromHahitantsoa}
                          className="rounded-xl bg-emerald-600 px-4 py-2 font-bold text-white hover:bg-emerald-700 disabled:opacity-50 text-xs shadow-sm transition-colors"
                        >
                          <i className="fa-solid fa-check mr-1.5"></i> Valider le règlement
                        </button>
                      )}
                    </div>
                  </div>
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 pt-2 border-t border-slate-200/80 text-xs">
                    <div>
                      <span className="text-slate-600 block">Total casse / perte :</span>
                      <strong className="text-rose-600 text-sm">{formatMoney(currentSettlement.damage_loss_total)}</strong>
                    </div>
                    <div>
                      <span className="text-slate-600 block">Caution appliquée :</span>
                      <strong className="text-slate-800 text-sm">{formatMoney(currentSettlement.caution_applied)}</strong>
                    </div>
                    <div>
                      <span className="text-slate-600 block">Solde restituable :</span>
                      <strong className="text-emerald-700 text-sm">{formatMoney(currentSettlement.refund_due)}</strong>
                    </div>
                    <div>
                      <span className="text-slate-600 block">Surplus dû :</span>
                      <strong className="text-amber-700 text-sm">{formatMoney(currentSettlement.excess_due)}</strong>
                    </div>
                  </div>
                </div>
              ) : currentReturnOp?.status === "validated" ? (
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <span className="font-bold text-slate-800 text-sm flex items-center gap-2">
                      <i className="fa-solid fa-circle-info text-blue-500"></i> Retour validé en attente de règlement
                    </span>
                    <p className="text-xs text-slate-500 mt-0.5">
                      Créez le règlement pour imputer la casse sur la caution ou libérer la restitution intégrale.
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={handleCreateSettlementFromHahitantsoa}
                      className="rounded-xl bg-rose-600 px-4 py-2 font-bold text-white hover:bg-rose-700 disabled:opacity-50 text-xs shadow-sm transition-colors"
                    >
                      <i className="fa-solid fa-scale-balanced mr-1.5"></i> Créer le règlement
                    </button>
                    <button
                      type="button"
                      onClick={() => onNavigate("breakage-loss", `hahitantsoa:${draft.id}`)}
                      className="rounded-xl border border-slate-300 bg-white px-3.5 py-2 font-bold text-slate-700 hover:bg-slate-50 text-xs shadow-2xs transition-colors"
                    >
                      Traiter dans Casses & Pertes
                    </button>
                  </div>
                </div>
              ) : (
                <div className="rounded-xl border border-amber-200 bg-amber-50/60 p-4">
                  <span className="font-bold text-amber-900 text-sm flex items-center gap-2">
                    <i className="fa-solid fa-triangle-exclamation text-amber-600"></i> Retour non validé
                  </span>
                  <p className="text-xs text-amber-700 mt-0.5">
                    Le retour de matériel doit être réceptionné et validé avant d'établir le règlement de casse définitif.
                  </p>
                </div>
              )}

              {/* Settlement lines or Breakage pricing table */}
              {currentSettlement && currentSettlement.lines.length > 0 ? (
                <div className="rounded-xl border border-slate-200 bg-white p-5 space-y-4">
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-slate-800 text-sm">Lignes de dédommagement enregistrées</span>
                    <span className="text-sm font-black text-rose-600">Total Casse : {formatMoney(currentSettlement.damage_loss_total)}</span>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs text-slate-700">
                      <thead className="bg-slate-50 font-bold uppercase text-slate-500 border-b border-slate-200">
                        <tr>
                          <th className="py-2.5 px-3">Description</th>
                          <th className="py-2.5 px-3">Type</th>
                          <th className="py-2.5 px-3 text-center">Quantité</th>
                          <th className="py-2.5 px-3 text-right">Tarif unitaire (Ar)</th>
                          <th className="py-2.5 px-3 text-right">Total (Ar)</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {currentSettlement.lines.map((line) => (
                          <tr key={line.id}>
                            <td className="py-2.5 px-3 font-semibold">{line.manual_label || line.notes || "Article endommagé"}</td>
                            <td className="py-2.5 px-3">
                              <span className="rounded bg-rose-100 px-2 py-0.5 text-[11px] font-semibold text-rose-700">
                                {line.settlement_line_kind === "loss" ? "Perte" : "Casse / Dégradation"}
                              </span>
                            </td>
                            <td className="py-2.5 px-3 text-center font-bold">{line.quantity}</td>
                            <td className="py-2.5 px-3 text-right">{formatMoney(line.unit_amount)}</td>
                            <td className="py-2.5 px-3 text-right font-bold text-rose-600">{formatMoney(line.total_amount)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              ) : currentSettlement && currentSettlement.lines.length === 0 ? (
                <div className="rounded-xl border border-emerald-200 bg-emerald-50/60 p-6 text-center">
                  <i className="fa-solid fa-shield-check text-2xl text-emerald-600 mb-2"></i>
                  <h4 className="font-bold text-emerald-900 text-sm">Retour conforme sans casse ni perte constatée</h4>
                  <p className="text-xs text-emerald-700 mt-1">
                    Le règlement n'impute aucune retenue sur la caution. Restitution intégrale de 100% de la caution.
                  </p>
                </div>
              ) : (
                <div className="rounded-xl border border-slate-200 bg-white p-5 space-y-4">
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-slate-800 text-sm">Articles nécessitant un dédommagement selon la grille tarifaire (Estimation)</span>
                    <span className="text-sm font-black text-rose-600">Total Casse estimé : {formatMoney(totalDamageCost)}</span>
                  </div>

                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs text-slate-700">
                      <thead className="bg-slate-50 font-bold uppercase text-slate-500 border-b border-slate-200">
                        <tr>
                          <th className="py-2.5 px-3">Article</th>
                          <th className="py-2.5 px-3 text-center">Quantité cassée/perdue</th>
                          <th className="py-2.5 px-3 text-right">Tarif unitaire casse (Ar)</th>
                          <th className="py-2.5 px-3 text-right">Total (Ar)</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {draft.lines.map((line) => {
                          const deduction = breakageDeductions[line.id] || { qty: 0, unitCost: 25000, notes: "" };
                          return (
                            <tr key={line.id}>
                              <td className="py-2.5 px-3 font-semibold">{line.inventory_item_name}</td>
                              <td className="py-2.5 px-3 text-center">
                                <input
                                  type="number"
                                  min="0"
                                  max={line.quantity}
                                  value={deduction.qty}
                                  onChange={(e) => setBreakageDeductions({
                                    ...breakageDeductions,
                                    [line.id]: { ...deduction, qty: Number(e.target.value) },
                                  })}
                                  className="w-16 rounded border border-slate-300 px-2 py-1 text-center font-bold"
                                />
                              </td>
                              <td className="py-2.5 px-3 text-right">
                                <input
                                  type="number"
                                  min="0"
                                  step="1000"
                                  value={deduction.unitCost}
                                  onChange={(e) => setBreakageDeductions({
                                    ...breakageDeductions,
                                    [line.id]: { ...deduction, unitCost: Number(e.target.value) },
                                  })}
                                  className="w-24 rounded border border-slate-300 px-2 py-1 text-right font-bold"
                                />
                              </td>
                              <td className="py-2.5 px-3 text-right font-bold text-rose-600">
                                {formatMoney(deduction.qty * deduction.unitCost)}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* ── 6. Onglet Caution & Solde ─────────────────────────────────── */}
          {activeTab === "caution" && (
            <div className="space-y-6">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
                <div>
                  <h3 className="font-bold text-slate-800 text-base flex items-center gap-2">
                    <i className="fa-solid fa-money-bill-transfer text-indigo-600"></i> Suivi de la Caution & Restitution
                  </h3>
                  <p className="text-xs text-slate-500 mt-0.5">
                    Imputation automatique des casses sur la caution et restitution du solde au client
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  {refundReceiptDocId ? (
                    <button
                      type="button"
                      data-testid="preview-refund-receipt-btn"
                      onClick={() => setPreviewModal({
                        title: "Reçu de Remboursement de Caution",
                        documentInstanceId: refundReceiptDocId,
                        templateKey: "shared.payment_refund_receipt.v1",
                        type: "recu_remboursement",
                      })}
                      className="flex items-center gap-1.5 rounded-xl border border-indigo-200 bg-white px-3.5 py-2 font-bold text-indigo-700 hover:bg-indigo-50 text-xs shadow-2xs transition-colors"
                    >
                      <i className="fa-solid fa-eye text-indigo-600"></i> Aperçu Reçu de Remboursement
                    </button>
                  ) : refundableCautionBalance > 0 ? (
                    <button
                      type="button"
                      data-testid="generate-refund-receipt-btn"
                      disabled={busy !== null}
                      onClick={() => void generateDocument("shared.payment_refund_receipt.v1", "Reçu de remboursement")}
                      className="flex items-center gap-1.5 rounded-xl bg-emerald-600 px-3.5 py-2 font-bold text-white hover:bg-emerald-700 disabled:opacity-50 text-xs shadow-sm transition-colors"
                    >
                      <i className="fa-solid fa-file-invoice-dollar"></i> Émettre Reçu de Remboursement
                    </button>
                  ) : null}
                  {currentExecution?.refund_obligation?.status === "pending" && (
                    <button
                      type="button"
                      onClick={() => onNavigate("breakage-loss", `hahitantsoa:${draft.id}`)}
                      className="flex items-center gap-1.5 rounded-xl bg-tit-600 px-4 py-2 font-bold text-white hover:bg-tit-700 text-xs shadow-sm transition-colors"
                    >
                      <i className="fa-solid fa-hand-holding-dollar"></i> Régler la restitution
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => onNavigate("caution")}
                    className="flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 font-bold text-slate-700 hover:bg-slate-50 text-xs shadow-2xs transition-colors"
                  >
                    <i className="fa-solid fa-shield-halved text-slate-600"></i> Suivi des Cautions
                  </button>
                </div>
              </div>

              {currentExecution?.refund_obligation && (
                <div className={`rounded-xl border p-4 flex flex-wrap items-center justify-between gap-3 ${
                  currentExecution.refund_obligation.status === "settled"
                    ? "border-emerald-200 bg-emerald-50/60 text-emerald-900"
                    : "border-blue-200 bg-blue-50/60 text-blue-900"
                }`}>
                  <div>
                    <span className="font-bold text-sm flex items-center gap-2">
                      <i className={`fa-solid ${currentExecution.refund_obligation.status === "settled" ? "fa-circle-check text-emerald-600" : "fa-clock text-blue-600"}`}></i>
                      {currentExecution.refund_obligation.status === "settled"
                        ? "Restitution de caution effectuée et soldée"
                        : "Restitution de caution validée en attente de décaissement"}
                    </span>
                    <p className="text-xs mt-0.5 opacity-90">
                      Montant de la restitution : {formatMoney(currentExecution.refund_obligation.amount)}
                      {currentExecution.refund_obligation.status === "settled" ? " — Reçu de remboursement disponible." : " — À exécuter en caisse."}
                    </p>
                  </div>
                  {refundReceiptDocId ? (
                    <button
                      type="button"
                      onClick={() => setPreviewModal({
                        title: "Reçu de Remboursement de Caution",
                        documentInstanceId: refundReceiptDocId,
                        templateKey: "shared.payment_refund_receipt.v1",
                        type: "recu_remboursement",
                      })}
                      className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50 flex items-center gap-1.5 shadow-2xs"
                    >
                      <i className="fa-solid fa-file-invoice text-emerald-600"></i> Voir le reçu
                    </button>
                  ) : currentExecution.refund_obligation.status === "pending" ? (
                    <button
                      type="button"
                      onClick={() => onNavigate("breakage-loss", `hahitantsoa:${draft.id}`)}
                      className="rounded-lg bg-tit-600 px-3.5 py-1.5 text-xs font-bold text-white hover:bg-tit-700 shadow-sm"
                    >
                      Exécuter le paiement
                    </button>
                  ) : null}
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
                  <span className="text-xs font-bold text-slate-500 block uppercase">Caution Déposée</span>
                  <span className="text-lg font-black text-slate-900 mt-1 block">
                    {formatMoney(cautionDeposited > 0 ? cautionDeposited : standardCautionAmount)}
                  </span>
                  <span className="text-[11px] text-slate-500 mt-1 block">
                    {cautionDeposited > 0 ? "Dépôt effectif encaissé" : `Caution contractuelle (${formatMoney(standardCautionAmount)})`}
                  </span>
                </div>
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
                  <span className="text-xs font-bold text-slate-500 block uppercase">Déduction Casses & Pertes</span>
                  <span className="text-lg font-black text-rose-600 mt-1 block">− {formatMoney(totalDamageCost)}</span>
                  <span className="text-[11px] text-slate-400 mt-1 block">
                    {currentSettlement ? "Constat validé" : "Estimation selon retour"}
                  </span>
                </div>
                <div className={`rounded-xl border p-4 ${
                  totalDamageCost > (cautionDeposited > 0 ? cautionDeposited : standardCautionAmount)
                    ? "border-rose-200 bg-rose-50/60"
                    : "border-emerald-200 bg-emerald-50/60"
                }`}>
                  <span className={`text-xs font-bold block uppercase ${
                    totalDamageCost > (cautionDeposited > 0 ? cautionDeposited : standardCautionAmount)
                      ? "text-rose-800"
                      : "text-emerald-800"
                  }`}>
                    {totalDamageCost > (cautionDeposited > 0 ? cautionDeposited : standardCautionAmount)
                      ? "Excédent Dû par le Client"
                      : "Solde Caution Restituable"}
                  </span>
                  <span className={`text-lg font-black mt-1 block ${
                    totalDamageCost > (cautionDeposited > 0 ? cautionDeposited : standardCautionAmount)
                      ? "text-rose-700"
                      : "text-emerald-700"
                  }`}>
                    {totalDamageCost > (cautionDeposited > 0 ? cautionDeposited : standardCautionAmount)
                      ? formatMoney(totalDamageCost - (cautionDeposited > 0 ? cautionDeposited : standardCautionAmount))
                      : formatMoney(refundableCautionBalance)}
                  </span>
                  <span className={`text-[11px] mt-1 block ${
                    totalDamageCost > (cautionDeposited > 0 ? cautionDeposited : standardCautionAmount)
                      ? "text-rose-600"
                      : "text-emerald-600"
                  }`}>
                    {totalDamageCost > (cautionDeposited > 0 ? cautionDeposited : standardCautionAmount)
                      ? "Dégâts supérieurs à la caution déposée"
                      : currentExecution?.refund_obligation?.status === "settled"
                      ? "Restitution soldée"
                      : currentExecution?.refund_obligation?.status === "pending"
                      ? "En attente de paiement"
                      : "À rembourser au client"}
                  </span>
                </div>
              </div>

              {/* Clôture opérationnelle du dossier (R7) */}
              <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 space-y-3 mt-6">
                <div className="flex items-center justify-between border-b border-slate-200 pb-2">
                  <h4 className="font-bold text-slate-800 text-sm">Clôture opérationnelle du dossier (R7)</h4>
                  {closeoutSummary?.closeout_status === "closed" ? (
                    <span className="rounded-full bg-emerald-100 px-3 py-1 text-xs font-bold text-emerald-800">
                      <i className="fa-solid fa-lock mr-1"></i> Dossier Clôturé
                    </span>
                  ) : (
                    <span className="rounded-full bg-amber-100 px-3 py-1 text-xs font-bold text-amber-800">
                      <i className="fa-solid fa-lock-open mr-1"></i> À clôturer
                    </span>
                  )}
                </div>

                {closeoutSummary ? (
                  <div className="space-y-3">
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                      <div className="rounded-lg border border-slate-200 bg-white p-2.5 text-xs">
                        <span className="font-bold text-slate-500 block">Événements logistiques incomplets</span>
                        <span className="text-sm font-black text-slate-900 mt-0.5 block">{closeoutSummary.incomplete_logistics_event_count}</span>
                      </div>
                      <div className="rounded-lg border border-slate-200 bg-white p-2.5 text-xs">
                        <span className="font-bold text-slate-500 block">Retours non réglés</span>
                        <span className="text-sm font-black text-slate-900 mt-0.5 block">{closeoutSummary.unresolved_return_count}</span>
                      </div>
                      <div className="rounded-lg border border-slate-200 bg-white p-2.5 text-xs">
                        <span className="font-bold text-slate-500 block">Factures ouvertes</span>
                        <span className="text-sm font-black text-slate-900 mt-0.5 block">{closeoutSummary.open_invoice_count}</span>
                      </div>
                    </div>

                    {closeoutSummary.signature_exception_required && closeoutSummary.closeout_status !== "closed" && (
                      <label className="mt-3 block text-xs font-medium text-slate-700">
                        Motif durable de l'exception de signature
                        <textarea
                          value={signatureExceptionReason}
                          onChange={(e) => setSignatureExceptionReason(e.target.value)}
                          className="mt-1 block w-full rounded-xl border border-slate-300 p-2.5 text-xs"
                          rows={2}
                          aria-describedby="signature-exception-help"
                        />
                        <span id="signature-exception-help" className="mt-1 block text-[11px] text-slate-500">
                          Ce motif durable est conservé dans la preuve de clôture auditée.
                        </span>
                      </label>
                    )}

                    {closeoutSummary.closeout_status === "open" && (
                      <button
                        type="button"
                        onClick={() => void closeoutDraft()}
                        disabled={busy !== null}
                        className="rounded-xl bg-slate-900 px-4 py-2 text-xs font-bold text-white hover:bg-slate-800 disabled:opacity-50 transition-colors flex items-center gap-2"
                      >
                        <i className={`fas ${busy === "closeout" ? "fa-spinner fa-spin" : "fa-lock"}`} />
                        Clôturer le dossier
                      </button>
                    )}
                  </div>
                ) : (
                  <div className="rounded-lg border border-slate-200 bg-white p-4 text-center text-slate-500 text-xs">
                    Le résumé de clôture sera disponible une fois le dossier confirmé.
                  </div>
                )}
              </div>
            </div>
          )}

          {/* ── 7. Onglet Avenants (Historique des Avenants Successifs) ─────── */}
          {activeTab === "avenants" && (
            <div className="space-y-6">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
                <div>
                  <h3 className="font-bold text-slate-800 text-base flex items-center gap-2">
                    <i className="fa-solid fa-pen-ruler text-indigo-600"></i> Demandes d'avenant et modifications contractuelles
                  </h3>
                  <p className="text-xs text-slate-500 mt-0.5">
                    Modifications contractuelles d'invités, horaires, prestations et articles validées
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void openAmendmentModal()}
                    className="rounded-xl bg-indigo-600 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-700 transition-colors flex items-center gap-1.5 shadow-xs"
                  >
                    <i className="fa-solid fa-plus"></i> Demander un nouvel avenant
                  </button>
                </div>
              </div>

              {amendments.length === 0 ? (
                <div className="rounded-2xl border border-dashed border-slate-300 bg-slate-50 p-10 text-center text-slate-500 text-sm">
                  <i className="fa-solid fa-pen-ruler text-4xl text-slate-300 block mb-3"></i>
                  <p className="font-bold text-slate-700">Aucun avenant enregistré pour ce dossier.</p>
                  <p className="text-xs text-slate-500 mt-1 mb-4">
                    Les modifications de convives, prestations ou articles peuvent être formalisées via un avenant contractuel.
                  </p>
                  <button
                    type="button"
                    onClick={() => void openAmendmentModal()}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-700"
                  >
                    <i className="fa-solid fa-plus"></i> Créer le premier avenant
                  </button>
                </div>
              ) : (
                <div className="space-y-4">
                  {amendments.map((am, index) => {
                    const seqNum = am.amendment_sequence || (amendments.length - index);
                    return (
                      <div
                        key={am.id}
                        className="rounded-2xl border border-slate-200 p-5 bg-white shadow-2xs hover:shadow-sm transition-all space-y-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
                          <div className="flex items-center gap-2.5">
                            <span className="flex h-7 w-7 items-center justify-center rounded-xl bg-indigo-600 text-white text-xs font-black">
                              {seqNum}
                            </span>
                            <div>
                              <h4 className="font-bold text-slate-900 text-sm">
                                Avenant N°{seqNum} — {am.reason}
                              </h4>
                              <span className="text-[11px] text-slate-400">
                                Demandé le {formatDateTimeFr(am.created_at)}
                              </span>
                            </div>
                          </div>
                          <div className="flex items-center gap-2">
                            <span
                              className={`rounded-full px-2.5 py-0.5 text-xs font-bold capitalize ${
                                am.status === "applied"
                                  ? "bg-emerald-100 text-emerald-800"
                                  : "bg-amber-100 text-amber-800"
                              }`}
                            >
                              {am.status === "applied" ? "Appliqué au contrat" : "En attente"}
                            </span>
                            <button
                              type="button"
                              onClick={() =>
                                setPreviewModal({
                                  title: `Avenant N°${seqNum} — Document Officiel`,
                                  documentInstanceId: am.document_instance_id || amendmentDoc?.id,
                                  templateKey: "hahitantsoa.contract_amendment.v1",
                                  type: "avenant",
                                })
                              }
                              className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-bold text-slate-700 hover:bg-slate-100 flex items-center gap-1"
                            >
                              <i className="fa-solid fa-file-pdf text-rose-500"></i> Voir PDF Avenant
                            </button>
                          </div>
                        </div>

                        {/* Amendment specifics */}
                        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-3 text-xs bg-slate-50 p-3 rounded-xl">
                          <div>
                            <span className="text-[10px] font-bold text-slate-400 uppercase block">Convives Révisés</span>
                            <span className="font-bold text-slate-800">
                              {am.changed_guest_count != null ? `${am.changed_guest_count} invités` : "Inchangé"}
                            </span>
                          </div>
                          <div>
                            <span className="text-[10px] font-bold text-slate-400 uppercase block">Formule / Lieu</span>
                            <span className="font-bold text-slate-800 truncate block">
                              {am.changed_venue_name || (am.changed_rental_type === "logistics" ? "Location + logistique" : "Location nue")}
                            </span>
                          </div>
                          <div>
                            <span className="text-[10px] font-bold text-slate-400 uppercase block">Articles Modifiés</span>
                            <span className="font-bold text-slate-800">
                              {am.lines?.length ?? 0} article(s)
                            </span>
                          </div>
                          <div>
                            <span className="text-[10px] font-bold text-slate-400 uppercase block">Espace Facturé</span>
                            <span className="font-bold text-indigo-700">
                              {am.changed_space_rental_amount ? formatMoney(am.changed_space_rental_amount) : "Inchangé"}
                            </span>
                          </div>
                        </div>

                        {am.notes && (
                          <p className="text-xs text-slate-600 bg-slate-50/50 p-2.5 rounded-lg">
                            <strong className="text-slate-700">Détails :</strong> {am.notes}
                          </p>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* ── Document Preview Modal (Artifact or Live Authentic Draft Preview) ── */}
      {previewModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4 backdrop-blur-xs">
          <div className="relative flex h-[90vh] w-full max-w-5xl flex-col rounded-2xl bg-white shadow-2xl overflow-hidden">
            <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4 bg-slate-50">
              <h3 className="text-base font-bold text-slate-900 flex items-center gap-2">
                <i className="fa-solid fa-file-lines text-indigo-600"></i> {previewModal.title}
              </h3>
              <div className="flex items-center gap-2">
                {((previewModal.type === "proforma" || previewModal.templateKey === "hahitantsoa.proforma.v1") &&
                  !contractSigned &&
                  draft.status !== "confirmed") && (
                  <button
                    type="button"
                    onClick={() => {
                      setPreviewModal(null);
                      onNavigate("reservation-new", `edit-hahitantsoa/${draft.id}`);
                    }}
                    className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-700 transition-colors shadow-xs cursor-pointer"
                  >
                    <i className="fa-solid fa-pen-to-square"></i>
                    <span>Modifier le devis</span>
                  </button>
                )}
                {(previewModal.templateKey === "hahitantsoa.preparation_sheet.v1" ||
                  previewModal.templateKey === "shared.preparation_sheet.v1") && (
                  <button
                    type="button"
                    onClick={() => {
                      const tKey = previewModal.templateKey!;
                      const tTitle = previewModal.title || "Document";
                      setPreviewModal(null);
                      void handleOpenLiveEditor(tKey, tTitle);
                    }}
                    className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-700 transition-colors shadow-xs cursor-pointer"
                  >
                    <i className="fa-solid fa-file-pen"></i>
                    <span>Modifier en direct</span>
                  </button>
                )}
                <button
                  type="button"
                  data-testid="preview-modal-print-button"
                  onClick={() => {
                    if (isUnpaidInvoicePreview) return;
                    const modal = document.querySelector(".fixed.inset-0.z-50");
                    const iframe = modal?.querySelector("iframe");
                    if (iframe?.srcdoc) {
                      printDocumentHtml(iframe.srcdoc);
                    } else if (iframe?.contentWindow) {
                      iframe.contentWindow.focus();
                      iframe.contentWindow.print();
                    }
                  }}
                  disabled={isUnpaidInvoicePreview}
                  title={isUnpaidInvoicePreview ? "Impression verrouillée : le dossier n'est pas intégralement soldé." : "Imprimer"}
                  className="flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-bold text-white hover:bg-slate-800 disabled:opacity-50 disabled:cursor-not-allowed transition-colors shadow-xs"
                >
                  <i className="fa-solid fa-print"></i> Imprimer
                </button>
                <button
                  type="button"
                  aria-label="Fermer"
                  onClick={() => setPreviewModal(null)}
                  className="rounded-lg p-2 text-slate-400 hover:bg-slate-200 hover:text-slate-700 transition-colors"
                >
                  <i className="fa-solid fa-xmark text-lg"></i>
                </button>
              </div>
            </div>
            <div className="flex-1 overflow-auto p-6 bg-slate-100/50">
              {isUnpaidInvoicePreview && (
                <div className="mb-4 rounded-xl bg-amber-50 border border-amber-300 p-3.5 text-xs text-amber-900 font-semibold flex items-center gap-2.5 shadow-2xs">
                  <i className="fa-solid fa-lock text-amber-600 text-sm shrink-0"></i>
                  <span>Aperçu verrouillé : ce dossier présente un solde restant de {formatMoney(remainingTotalAmount)}. La facture définitive et son impression officielle ne seront débloquées qu'après règlement intégral.</span>
                </div>
              )}
              {previewModal.type === "recu_paiement" ? (
                <DocumentPreview type="recu_paiement" domain="hahitantsoa" hahitantsoaEventDraftId={draft.id} documentInstanceId={previewModal.documentInstanceId} />
              ) : previewModal.documentInstanceId ? (
                <DocumentArtifactPreviewPanel documentInstanceId={previewModal.documentInstanceId} />
              ) : (
                <DocumentPreview
                  domain="hahitantsoa"
                  hahitantsoaEventDraftId={draft.id}
                  template={{ templateKey: previewModal.templateKey }}
                  type={previewModal.type}
                />
              )}
            </div>
          </div>
        </div>
      )}

      {/* ── Payment Recording Modal ───────────────────────────────────────── */}
      {showPaymentModal && draft && (
        <PaymentRegistrationModal
          isOpen={showPaymentModal}
          onClose={() => setShowPaymentModal(false)}
          domain="hahitantsoa"
          draftId={param || draft.id}
          draftReference={draft.public_reference || `HAH-${draft.id.slice(0, 8)}`}
          proformaReference={proformaHistory.reference || draft.public_reference || undefined}
          customerName={draft.customer_display_name || customer?.display_name || "Client"}
          customerPhone={customer?.phone}
          customerAddress={customer?.address}
          eventDateLabel={draft.start_at ? formatDateFr(draft.start_at) : undefined}
          totalAmount={totalDossierAmount}
          paidAmount={totalPaidAmount}
          requiredDepositAmount={requiredDepositAmount}
          cautionAmount={cautionAmount}
          contractSigned={contractSigned}
          contractExpired={isContractExpired}
          existingPayments={payments.map((p) => ({
            id: p.id,
            date: p.paid_at || p.created_at,
            method: p.payment_method,
            amount: Number(p.amount),
            note: p.notes || p.payment_kind,
            reference: p.external_reference || undefined,
            receipt_document: p.receipt_document,
            payment_status: p.payment_status,
            payment_kind: p.payment_kind,
          }))}
          onPaymentRecorded={async (result) => {
            if (param) {
              // 1. Auto-regenerate Proforma and Invoice to sync with all lines and totals
              try {
                const pfInst = await createHahitantsoaEventDraftDocumentInstance(param, {
                  template_key: "hahitantsoa.proforma.v1",
                });
                await generateHahitantsoaEventDraftDocumentInstance(param, pfInst.id);
                await generateHahitantsoaEventDraftDocumentInstancePdf(param, pfInst.id);
              } catch (pErr) {
                console.warn("Auto proforma sync after payment:", pErr);
              }

              try {
                const invInst = await createHahitantsoaEventDraftDocumentInstance(param, {
                  template_key: "hahitantsoa.invoice.v1",
                });
                await generateHahitantsoaEventDraftDocumentInstance(param, invInst.id);
                await generateHahitantsoaEventDraftDocumentInstancePdf(param, invInst.id);
              } catch (iErr) {
                console.warn("Auto invoice sync after payment:", iErr);
              }
            }

            await load();
            setActionNotice(
              result?.replayed
                ? "Versement repris sans doublon et chaîne documentaire actualisée."
                : "Versement enregistré et chaîne documentaire synchronisée avec succès.",
            );
          }}
          initialAmount={paymentKindSelection === "night_security" ? "150000" : (depositAmount || undefined)}
          initialPaymentKind={paymentKindSelection}
        />
      )}

      {/* ── Complete 5-Step Amendment Studio Modal ───────────────────────── */}
      {showAmendmentModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4 backdrop-blur-xs overflow-y-auto">
          <div className="relative w-full max-w-4xl rounded-2xl bg-white p-6 shadow-2xl space-y-5 my-8 max-h-[92vh] flex flex-col">
            {/* Header */}
            <div className="flex items-center justify-between border-b border-slate-100 pb-4 shrink-0">
              <div>
                <h3 className="text-lg font-bold text-slate-900 flex items-center gap-2">
                  <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-indigo-100 text-indigo-600">
                    <i className="fa-solid fa-wand-magic-sparkles text-sm"></i>
                  </span>
                  Studio d'Avenant Événementiel
                </h3>
                <p className="text-xs text-slate-500 mt-0.5">
                  Dossier <strong className="text-slate-700">{draft.public_reference}</strong> · {draft.event_name}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setShowAmendmentModal(false)}
                className="rounded-lg p-2 text-slate-400 hover:bg-slate-100 hover:text-slate-700 transition-colors"
                aria-label="Fermer le studio d'avenant"
              >
                <i className="fa-solid fa-xmark text-lg"></i>
              </button>
            </div>

            {/* Modal Error Alert */}
            {modalError && (
              <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800 flex items-center justify-between gap-2 shrink-0">
                <div className="flex items-center gap-2">
                  <i className="fa-solid fa-triangle-exclamation text-rose-600 text-sm"></i>
                  <span>{modalError}</span>
                </div>
                <button type="button" onClick={() => setModalError(null)} className="text-rose-500 hover:text-rose-700">
                  <i className="fa-solid fa-xmark"></i>
                </button>
              </div>
            )}

            {/* Stepper Progress Bar */}
            <div className="grid grid-cols-5 gap-2 border-b border-slate-100 pb-4 shrink-0">
              {[
                { step: 1, label: "1. Motif & Traçabilité", icon: "fa-file-lines" },
                { step: 2, label: "2. Formule & Local", icon: "fa-calendar-days" },
                { step: 3, label: "3. Prestations & Services", icon: "fa-wand-magic-sparkles" },
                { step: 4, label: "4. Matériel & Articles", icon: "fa-boxes-stacked" },
                { step: 5, label: "5. Bilan & Validation", icon: "fa-scale-balanced" },
              ].map((s) => (
                <button
                  key={s.step}
                  type="button"
                  onClick={() => setAmendmentStep(s.step as 1 | 2 | 3 | 4 | 5)}
                  className={`flex flex-col items-center gap-1 p-2 rounded-xl text-center transition-all ${
                    amendmentStep === s.step
                      ? "bg-indigo-600 text-white font-bold shadow-xs"
                      : amendmentStep > s.step
                        ? "bg-indigo-50 text-indigo-700 font-semibold hover:bg-indigo-100"
                        : "bg-slate-50 text-slate-400 font-medium hover:bg-slate-100 hover:text-slate-600"
                  }`}
                >
                  <i className={`fa-solid ${s.icon} text-sm`}></i>
                  <span className="text-[11px] truncate w-full">{s.label}</span>
                </button>
              ))}
            </div>

            {/* Locked Immutable Elements Banner (Always visible as reference) */}
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs flex flex-wrap items-center justify-between gap-3 shrink-0">
              <div className="flex items-center gap-2">
                <i className="fa-solid fa-lock text-slate-400 text-xs"></i>
                <span className="font-bold text-slate-700">Paramètres contractuels fixes :</span>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <span className="bg-white border border-slate-200 px-2.5 py-1 rounded-lg font-semibold text-slate-800 flex items-center gap-1.5 shadow-2xs">
                  <i className="fa-solid fa-calendar-day text-indigo-500"></i>
                  {formatDateFr(draft.start_at)}
                </span>
                <span className="bg-white border border-slate-200 px-2.5 py-1 rounded-lg font-semibold text-slate-800 flex items-center gap-1.5 shadow-2xs">
                  <i className="fa-solid fa-champagne-glasses text-amber-500"></i>
                  {eventTypeLabel(draft.event_type)}
                </span>
                <span className="bg-white border border-slate-200 px-2.5 py-1 rounded-lg font-semibold text-slate-800 flex items-center gap-1.5 shadow-2xs">
                  <i className="fa-solid fa-user text-teal-600"></i>
                  {draft.customer_display_name}
                </span>
              </div>
            </div>

            {/* Step Body (Scrollable) */}
            <div className="overflow-y-auto flex-1 pr-1 space-y-4">
              {/* ── STEP 1: Motif & Traçabilité ───────────────────────────── */}
              {amendmentStep === 1 && (
                <div className="space-y-4 animate-in fade-in duration-150">
                  <div className="rounded-xl border border-indigo-100 bg-indigo-50/50 p-4 text-xs text-indigo-900 flex items-start gap-3">
                    <i className="fa-solid fa-shield-halved text-indigo-600 text-base mt-0.5"></i>
                    <div>
                      <p className="font-bold">Traçabilité légale & conformité contractuelle</p>
                      <p className="text-slate-600 mt-0.5">
                        Cet avenant générera un acte officiel d'avenant horodaté venant amender le contrat initial du dossier. La date d'événement, le type de fête et l'identité du client demeurent fixés par le contrat d'origine.
                      </p>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                    <div>
                      <label className="block text-xs font-bold text-slate-700 uppercase mb-1">
                        Motif principal de l'avenant *
                      </label>
                      <select
                        value={amendmentReasonSelect}
                        onChange={(e) => {
                          setAmendmentReasonSelect(e.target.value);
                          if (!amendmentReason) {
                            setAmendmentReason(e.target.value);
                          }
                        }}
                        className="w-full rounded-xl border border-slate-300 p-2.5 text-sm font-medium focus:border-indigo-500 focus:ring-1 focus:ring-indigo-500 bg-white"
                      >
                        <option value="">Sélectionner un motif standard...</option>
                        {HAHITANTSOA_AMENDMENT_REASONS.map((r) => (
                          <option key={r} value={r}>
                            {r}
                          </option>
                        ))}
                      </select>
                    </div>

                    <div>
                      <label className="block text-xs font-bold text-slate-700 uppercase mb-1">
                        Demandeur de l'avenant
                      </label>
                      <select
                        value={amendmentApplicant}
                        onChange={(e) => setAmendmentApplicant(e.target.value)}
                        className="w-full rounded-xl border border-slate-300 p-2.5 text-sm font-medium focus:border-indigo-500 focus:ring-1 focus:ring-indigo-500 bg-white"
                      >
                        {AMENDMENT_APPLICANTS.map((app) => (
                          <option key={app.value} value={app.value}>
                            {app.label}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div>
                    <label className="block text-xs font-bold text-slate-700 uppercase">
                      Intitulé / Libellé précis de l'avenant *
                      <input
                        type="text"
                        required
                        value={amendmentReason}
                        onChange={(e) => setAmendmentReason(e.target.value)}
                        placeholder="Ex: Rajout de 50 convives, ciel étoilé et formule nuit jusqu'à 03h30"
                        className="mt-1 block w-full rounded-xl border border-slate-300 p-2.5 text-sm font-medium focus:border-indigo-500 focus:ring-1 focus:ring-indigo-500"
                      />
                    </label>
                  </div>

                  <div>
                    <label className="block text-xs font-bold text-slate-700 uppercase">
                      Précisions / Justification opérationnelle & commerciale
                      <textarea
                        rows={3}
                        value={amendmentNotes}
                        onChange={(e) => setAmendmentNotes(e.target.value)}
                        placeholder="Détaillez les accords convenus avec le client ou les contraintes logistiques..."
                        className="mt-1 block w-full rounded-xl border border-slate-300 p-2.5 text-sm font-medium focus:border-indigo-500 focus:ring-1 focus:ring-indigo-500"
                      />
                    </label>
                  </div>
                </div>
              )}

              {/* ── STEP 2: Formule Horaire, Convives, Local & Tarifs ────────── */}
              {amendmentStep === 2 && (
                <div className="space-y-5 animate-in fade-in duration-150">
                  {/* Formule Horaire 2026 */}
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <h4 className="text-xs font-bold text-slate-800 uppercase">
                        Formule Horaire & Prolongation Nocturne (2026)
                      </h4>
                      <span className="text-[11px] text-slate-400">
                        Option 1 sans sécurité nocturne ; option 2 avec sécurité nocturne.
                      </span>
                    </div>

                    <div className="space-y-2.5">
                      {HAHITANTSOA_DURATION_OPTIONS.map((opt) => {
                        const isNight1 = opt.key === "night_1";
                        const isNight2 = opt.key === "night_2";
                        const isSelected = amendmentDurationOption === opt.key;
                        const isCurrent = currentHahitantsoaDurationOption(draft) === opt.key;

                        return (
                          <div
                            key={opt.key}
                            className={`border p-3.5 rounded-xl transition-all ${
                              isSelected
                                ? "border-indigo-600 bg-indigo-50/60 shadow-xs ring-1 ring-indigo-500"
                                : "border-slate-200 bg-white hover:border-indigo-300"
                            }`}
                          >
                            <label className="flex items-start gap-3 cursor-pointer">
                              <input
                                type="radio"
                                name="amendmentDurationOption"
                                value={opt.key}
                                checked={isSelected}
                                onChange={(e) => {
                                  setAmendmentDurationOption(e.target.value as HahitantsoaDurationOption);
                                }}
                                className="w-4 h-4 mt-0.5 text-indigo-600"
                              />
                              <div className="flex-1">
                                <span
                                  className={`font-bold text-sm block ${
                                    isSelected ? "text-indigo-900" : "text-slate-800"
                                  }`}
                                >
                                  {opt.label}
                                  {isCurrent && (
                                    <span className="ml-2 inline-flex rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-black uppercase tracking-wide text-emerald-800">
                                      Formule actuelle
                                    </span>
                                  )}
                                </span>
                                <span className="text-xs text-slate-500">
                                  {isNight1 ? "Sans sécurité nocturne." : isNight2 ? "Avec sécurité nocturne." : "Sortie le jour même."}
                                </span>
                              </div>
                            </label>

                          </div>
                        );
                      })}
                    </div>
                  </div>

                  {/* Type de Location & Convives */}
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-4 border-t border-slate-100">
                    <div>
                      <label className="block text-xs font-bold text-slate-700 uppercase mb-2">
                        Type de location
                      </label>
                      <div className="grid grid-cols-2 gap-2">
                        {["Location nue", "Location + logistique"].map((opt) => {
                          const isCurrent = draft.rental_type === (opt === "Location nue" ? "bare" : "logistics");
                          return (
                            <label
                              key={opt}
                              className={`border p-3 rounded-xl flex items-center gap-2 cursor-pointer text-xs font-bold transition-all ${
                                amendmentRentalType === opt
                                  ? "border-indigo-600 bg-indigo-50 text-indigo-900 shadow-2xs"
                                  : "border-slate-200 bg-white text-slate-700 hover:border-slate-300"
                              }`}
                            >
                              <input
                                type="radio"
                                name="amendmentRentalType"
                                value={opt}
                                checked={amendmentRentalType === opt}
                                onChange={(e) =>
                                  setAmendmentRentalType(e.target.value as "Location nue" | "Location + logistique")
                                }
                                className="w-4 h-4 text-indigo-600"
                              />
                              <span>{opt}</span>
                              {isCurrent && (
                                <span className="ml-auto rounded-full bg-emerald-100 px-1.5 py-0.5 text-[9px] font-black uppercase tracking-wide text-emerald-800">
                                  Actuel
                                </span>
                              )}
                            </label>
                          );
                        })}
                      </div>
                    </div>

                    <div>
                      <label className="block text-xs font-bold text-slate-700 uppercase mb-1">
                        Nombre d'invités estimé
                      </label>
                      <input
                        type="number"
                        min="1"
                        step="1"
                        value={amendmentGuestCount}
                        onChange={(e) => {
                          const next = Math.max(1, Math.trunc(Number(e.target.value) || 1));
                          if (commercialTerms) {
                            const included = Number(commercialTerms.included_guest_count);
                            const rate = Number(commercialTerms.excess_guest_amount);
                            const delta = (Math.max(next - included, 0) - Math.max(amendmentGuestCount - included, 0)) * rate;
                            setAmendmentVenuePrice((price) => Math.max(0, price + delta));
                          }
                          setAmendmentGuestCount(next);
                        }}
                        className="w-full rounded-xl border border-slate-200 bg-slate-50 p-2.5 text-sm font-bold text-slate-600"
                      />
                      <span className="text-[11px] text-slate-500 mt-1 block">
                        Nombre de convives modifiable. Vérifiez le tarif de location négocié avant validation.
                      </span>
                    </div>
                  </div>

                  {/* Local / Lieu & Tarifs de base négociés */}
                  <div className="pt-4 border-t border-slate-100 space-y-4">
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                      <div>
                        <label className="block text-xs font-bold text-slate-700 uppercase mb-1">
                          Local / Lieu Hahitantsoa
                        </label>
                        <select
                          value={amendmentVenueName}
                          onChange={(e) => setAmendmentVenueName(e.target.value)}
                          className="w-full rounded-xl border border-slate-300 p-2.5 text-sm font-medium bg-white"
                        >
                          {amendmentVenueName && !venues.some((venue) => venue.name === amendmentVenueName) && (
                            <option value={amendmentVenueName}>{amendmentVenueName} (lieu actuel)</option>
                          )}
                          {venues
                            .filter((v) => v.active !== false)
                            .map((v) => (
                              <option key={v.id} value={v.name}>
                                {v.name} {v.capacity ? `(${v.capacity})` : ""}
                              </option>
                            ))}
                        </select>
                      </div>

                      <div>
                        <label className="block text-xs font-bold text-slate-700 uppercase mb-1">
                          Prix location local (Ar)
                        </label>
                        <input
                          type="number"
                          min="0"
                          step="100000"
                          value={amendmentVenuePrice}
                          onChange={(e) =>
                            setAmendmentVenuePrice(Math.max(0, parseInt(e.target.value || "0", 10)))
                          }
                          className="w-full rounded-xl border border-slate-300 p-2.5 text-sm font-bold"
                        />
                      </div>
                    </div>

                    {amendmentRentalType === "Location + logistique" && (
                      <div className="rounded-xl border border-indigo-100 bg-indigo-50/40 p-3.5 flex items-center justify-between gap-4">
                        <div>
                          <span className="text-xs font-bold text-indigo-950 block">Logistique & Matériel Hahitantsoa</span>
                          <span className="text-[11px] text-slate-500">
                            Calculé automatiquement à partir des articles et packs sélectionnés à l'étape 4
                          </span>
                        </div>
                        <div className="flex items-center gap-1.5 font-bold text-indigo-900 text-sm">
                          <span>{formatMoney(amendmentFinancialPreview.newLinesTotal)}</span>
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* ── STEP 3: Prestations & Services Scénographiques ─────────── */}
              {amendmentStep === 3 && (
                <div className="space-y-4 animate-in fade-in duration-150">
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-slate-100 pb-3">
                    <div>
                      <h4 className="text-sm font-bold text-slate-900">Prestations & Services Hahitantsoa</h4>
                      <p className="text-xs text-slate-500">
                        Catalogue officiel 2026 et prestations sur-mesure (ex: Sol en gazon synthétique, Ciel étoilé...).
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setShowCustomServiceForm(!showCustomServiceForm)}
                        className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-bold text-xs shadow-xs transition-colors flex items-center gap-1.5"
                      >
                        <i className={`fa-solid ${showCustomServiceForm ? "fa-xmark" : "fa-plus"}`}></i>
                        {showCustomServiceForm ? "Fermer formulaire" : "+ Prestation sur-mesure / libre"}
                      </button>
                      <span className="text-xs font-bold px-3 py-1 bg-indigo-50 text-indigo-700 rounded-full">
                        {amendmentSelectedServices.length} prestation(s) ({formatMoney(amendmentFinancialPreview.newServicesTotal)})
                      </span>
                    </div>
                  </div>

                  {/* Inline Custom Service Creator Form */}
                  {showCustomServiceForm && (
                    <div className="rounded-2xl border-2 border-emerald-300 bg-emerald-50/50 p-4 space-y-3 animate-in fade-in duration-150">
                      <div className="flex items-center justify-between">
                        <span className="text-xs font-black text-emerald-950 uppercase flex items-center gap-1.5">
                          <i className="fa-solid fa-sparkles text-emerald-600"></i> Ajouter une prestation libre / personnalisée
                        </span>
                        <span className="text-[11px] text-emerald-800 font-medium">Saisie directe pour avenant</span>
                      </div>
                      <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-3">
                        <div className="sm:col-span-2">
                          <label className="block text-[11px] font-bold text-slate-700 uppercase mb-1">
                            Nom de la prestation *
                          </label>
                          <input
                            type="text"
                            value={customServiceName}
                            onChange={(e) => setCustomServiceName(e.target.value)}
                            placeholder="Ex: Sol en gazon synthétique, Arche florale, Feux d'artifice..."
                            className="w-full rounded-xl border border-emerald-300 bg-white p-2 text-xs font-bold focus:border-emerald-500 focus:ring-1 focus:ring-emerald-500"
                          />
                        </div>

                        <div>
                          <label className="block text-[11px] font-bold text-slate-700 uppercase mb-1">
                            Catégorie
                          </label>
                          <select
                            value={customServiceCategory}
                            onChange={(e) => setCustomServiceCategory(e.target.value)}
                            className="w-full rounded-xl border border-emerald-300 bg-white p-2 text-xs font-semibold"
                          >
                            <option value="technical_facility">Technique & Sol</option>
                            <option value="scenography">Scénographie & Piste</option>
                            <option value="drapery">Draperie & Habillage</option>
                            <option value="starry_sky">Ciels Étoilés</option>
                            <option value="special_effects">Effets Spéciaux</option>
                            <option value="other">Autre prestation</option>
                          </select>
                        </div>

                        <div>
                          <label className="block text-[11px] font-bold text-slate-700 uppercase mb-1">
                            Prix unitaire (Ar) *
                          </label>
                          <input
                            type="number"
                            min="0"
                            step="10000"
                            value={customServicePrice}
                            onChange={(e) => setCustomServicePrice(Math.max(0, parseInt(e.target.value || "0", 10)))}
                            className="w-full rounded-xl border border-emerald-300 bg-white p-2 text-xs font-bold text-right"
                          />
                        </div>
                      </div>

                      <div className="flex items-center justify-between pt-2 border-t border-emerald-200">
                        <div className="flex items-center gap-2 text-xs">
                          <span className="text-slate-600 font-medium">Quantité :</span>
                          <input
                            type="number"
                            min="1"
                            value={customServiceQty}
                            onChange={(e) => setCustomServiceQty(Math.max(1, parseInt(e.target.value || "1", 10)))}
                            className="w-16 rounded-lg border border-emerald-300 bg-white p-1 text-xs font-bold text-center"
                          />
                          <span className="font-bold text-emerald-900 ml-2">
                            Total: {formatMoney(customServicePrice * customServiceQty)}
                          </span>
                        </div>
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => setShowCustomServiceForm(false)}
                            className="px-3 py-1.5 rounded-lg border border-slate-300 bg-white text-slate-700 font-semibold text-xs hover:bg-slate-50"
                          >
                            Annuler
                          </button>
                          <button
                            type="button"
                            disabled={!customServiceName.trim()}
                            onClick={() => {
                              if (!customServiceName.trim()) return;
                              setAmendmentSelectedServices((prev) => [
                                ...prev,
                                {
                                  id: `custom-srv-${Date.now()}`,
                                  name: customServiceName.trim(),
                                  price: customServicePrice,
                                  quantity: customServiceQty,
                                  unit_label: customServiceUnitLabel || "prestation",
                                  category: customServiceCategory,
                                },
                              ]);
                              setCustomServiceName("");
                              setCustomServiceQty(1);
                              setCustomServicePrice(150000);
                              setShowCustomServiceForm(false);
                            }}
                            className="px-4 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white font-bold text-xs shadow-xs"
                          >
                            <i className="fa-solid fa-check mr-1"></i> Ajouter cette prestation
                          </button>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Category Filter Pills */}
                  <div className="flex flex-wrap gap-2">
                    {[
                      { key: "all", label: "Toutes", icon: "fa-layer-group" },
                      { key: "drapery", label: "Draperie", icon: "fa-ribbon" },
                      { key: "starry_sky", label: "Ciels Étoilés", icon: "fa-star" },
                      { key: "scenography", label: "Piste LED", icon: "fa-gem" },
                      { key: "special_effects", label: "Effets Spéciaux", icon: "fa-wand-magic-sparkles" },
                      { key: "technical_facility", label: "Technique & Sol", icon: "fa-wrench" },
                    ].map((cat) => {
                      const active = serviceCategoryFilter === cat.key;
                      return (
                        <button
                          key={cat.key}
                          type="button"
                          onClick={() => setServiceCategoryFilter(cat.key)}
                          className={`px-3 py-1.5 rounded-lg text-xs font-bold transition-colors flex items-center gap-1.5 ${
                            active
                              ? "bg-indigo-600 text-white shadow-xs"
                              : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                          }`}
                        >
                          <i className={`fa-solid ${cat.icon}`}></i> {cat.label}
                        </button>
                      );
                    })}
                  </div>

                  {/* Standard Services Grid */}
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 max-h-60 overflow-y-auto pr-1">
                    {services
                      .filter((s) => s.active !== false)
                      .filter((s) => serviceCategoryFilter === "all" || s.category === serviceCategoryFilter)
                      .map((srv) => {
                        const existing = amendmentSelectedServices.find((s) => s.id === srv.id);
                        const isSelected = Boolean(existing);
                        const qty = existing ? existing.quantity : 1;
                        const basePrice = Number(srv.price) || 0;

                        return (
                          <div
                            key={srv.id}
                            className={`p-3 rounded-xl border transition-all flex flex-col justify-between ${
                              isSelected
                                ? "border-indigo-600 bg-indigo-50/60 shadow-2xs ring-1 ring-indigo-500"
                                : "border-slate-200 bg-white hover:border-slate-300"
                            }`}
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="flex-1 min-w-0">
                                <span className="font-bold text-xs text-slate-900 block truncate">{srv.name}</span>
                                <span className="text-[11px] text-indigo-700 font-semibold mt-0.5 block">
                                  {formatMoney(basePrice)} {srv.unit_label ? `/ ${srv.unit_label}` : ""}
                                </span>
                              </div>
                              <button
                                type="button"
                                onClick={() => {
                                  if (isSelected) {
                                    setAmendmentSelectedServices(
                                      amendmentSelectedServices.filter((s) => s.id !== srv.id),
                                    );
                                  } else {
                                    setAmendmentSelectedServices([
                                      ...amendmentSelectedServices,
                                      {
                                        id: srv.id,
                                        name: srv.name,
                                        price: basePrice,
                                        quantity: 1,
                                        unit_label: srv.unit_label || "",
                                        category: srv.category,
                                      },
                                    ]);
                                  }
                                }}
                                className={`px-2.5 py-1 rounded-lg text-xs font-bold transition-colors ${
                                  isSelected
                                    ? "bg-rose-50 text-rose-700 hover:bg-rose-100"
                                    : "bg-indigo-50 text-indigo-700 hover:bg-indigo-100"
                                }`}
                              >
                                {isSelected ? "Retirer" : "+ Ajouter"}
                              </button>
                            </div>

                            {isSelected && (
                              <div className="mt-2 pt-2 border-t border-indigo-100/80 flex items-center justify-between text-xs">
                                <span className="text-slate-500 font-medium">Quantité :</span>
                                <div className="flex items-center gap-1.5">
                                  <button
                                    type="button"
                                    onClick={() => {
                                      const nextQty = Math.max(1, qty - 1);
                                      setAmendmentSelectedServices(
                                        amendmentSelectedServices.map((s) =>
                                          s.id === srv.id ? { ...s, quantity: nextQty } : s,
                                        ),
                                      );
                                    }}
                                    className="h-6 w-6 rounded border border-slate-300 bg-white font-bold hover:bg-slate-50 flex items-center justify-center text-slate-700"
                                  >
                                    -
                                  </button>
                                  <input
                                    type="number"
                                    min="1"
                                    value={qty}
                                    onChange={(e) => {
                                      const nextQty = Math.max(1, parseInt(e.target.value || "1", 10));
                                      setAmendmentSelectedServices(
                                        amendmentSelectedServices.map((s) =>
                                          s.id === srv.id ? { ...s, quantity: nextQty } : s,
                                        ),
                                      );
                                    }}
                                    className="w-12 text-center font-bold text-slate-900 border border-slate-300 rounded px-1 py-0.5 text-xs"
                                  />
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setAmendmentSelectedServices(
                                        amendmentSelectedServices.map((s) =>
                                          s.id === srv.id ? { ...s, quantity: qty + 1 } : s,
                                        ),
                                      );
                                    }}
                                    className="h-6 w-6 rounded border border-slate-300 bg-white font-bold hover:bg-slate-50 flex items-center justify-center text-slate-700"
                                  >
                                    +
                                  </button>
                                  <span className="font-bold text-indigo-900 ml-2">
                                    = {formatMoney(basePrice * qty)}
                                  </span>
                                </div>
                              </div>
                            )}
                          </div>
                        );
                      })}
                  </div>

                  {/* Summary of Selected Services & Custom Additions */}
                  {amendmentSelectedServices.length > 0 && (
                    <div className="rounded-xl border border-indigo-200 bg-indigo-50/40 p-3 space-y-2">
                      <span className="text-xs font-bold text-indigo-950 uppercase block">
                        Prestations sélectionnées dans cet avenant ({amendmentSelectedServices.length}) :
                      </span>
                      <div className="divide-y divide-indigo-100 max-h-48 overflow-y-auto">
                        {amendmentSelectedServices.map((srv) => (
                          <div key={srv.id} className="py-2 flex items-center justify-between gap-3 text-xs">
                            <div className="flex-1 min-w-0">
                              <div className="flex items-center gap-1.5">
                                <span className="font-bold text-slate-900 truncate">{srv.name}</span>
                                {srv.id.startsWith("custom-srv") && (
                                  <span className="px-1.5 py-0.2 rounded text-[9px] font-bold bg-emerald-100 text-emerald-800">
                                    Sur-mesure
                                  </span>
                                )}
                              </div>
                              <span className="text-[10px] text-slate-500">
                                {formatMoney(srv.price)} / unité · Total: {formatMoney(srv.price * srv.quantity)}
                              </span>
                            </div>
                            <div className="flex items-center gap-2 shrink-0">
                              <input
                                type="number"
                                min="1"
                                value={srv.quantity}
                                onChange={(e) => {
                                  const nQty = Math.max(1, parseInt(e.target.value || "1", 10));
                                  setAmendmentSelectedServices(
                                    amendmentSelectedServices.map((s) =>
                                      s.id === srv.id ? { ...s, quantity: nQty } : s,
                                    ),
                                  );
                                }}
                                className="w-14 rounded-lg border border-slate-300 px-2 py-1 text-center font-bold text-xs"
                              />
                              <button
                                type="button"
                                aria-label={`Supprimer ${srv.name}`}
                                title={`Supprimer ${srv.name}`}
                                onClick={() =>
                                  setAmendmentSelectedServices(
                                    amendmentSelectedServices.filter((s) => s.id !== srv.id),
                                  )
                                }
                                className="text-rose-500 hover:text-rose-700 p-1"
                              >
                                <i className="fa-solid fa-trash"></i>
                              </button>
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  <div>
                    <label className="block text-xs font-bold text-slate-700 uppercase">
                      Consignes particulières scénographie & services
                      <textarea
                        rows={2}
                        value={amendmentServiceNotes}
                        onChange={(e) => setAmendmentServiceNotes(e.target.value)}
                        placeholder="Ex: Emplacement de la piste LED au centre de la salle..."
                        className="mt-1 block w-full rounded-xl border border-slate-300 p-2.5 text-sm font-medium"
                      />
                    </label>
                  </div>
                </div>
              )}

              {/* ── STEP 4: Matériels & Articles du Catalogue ─────────────────── */}
              {amendmentStep === 4 && (
                <div className="space-y-4 animate-in fade-in duration-150">
                  {amendmentRentalType === "Location nue" ? (
                    <div className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-900 space-y-3">
                      <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3">
                        <div>
                          <div className="flex items-center gap-2 font-bold text-sm text-amber-950">
                            <i className="fa-solid fa-circle-info text-amber-600"></i> Formule sélectionnée : Location Nue
                          </div>
                          <p className="mt-1 text-slate-600 leading-relaxed">
                            La location nue n'inclut aucun matériel ni mobilier. Les articles actuellement présents dans le dossier ({draft.lines.length}) seront automatiquement retirés et le stock réservé sera libéré à l'application de cet avenant.
                          </p>
                        </div>
                        <button
                          type="button"
                          onClick={() => setAmendmentRentalType("Location + logistique")}
                          className="px-3.5 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white font-bold text-xs shadow-xs shrink-0 whitespace-nowrap"
                        >
                          <i className="fa-solid fa-truck-ramp-box mr-1.5"></i> Passer en Location + logistique
                        </button>
                      </div>
                      {draft.lines.length > 0 && (
                        <div className="pt-2 border-t border-amber-200/60 text-[11px] text-amber-800">
                          <span className="font-semibold">Articles retirés lors de l'application de l'avenant :</span>{" "}
                          {draft.lines.map((l) => `${l.quantity}x ${l.inventory_item_name}`).join(", ")}
                        </div>
                      )}
                    </div>
                  ) : (
                    <>
                      {/* Existing Lines */}
                      <div>
                    <span className="text-xs font-bold text-slate-700 uppercase block mb-2">
                      Articles déjà prévus dans le dossier ({draft.lines.length}) :
                    </span>
                    <div className="rounded-xl border border-slate-200 divide-y divide-slate-100 max-h-48 overflow-y-auto bg-white">
                      {draft.lines.length === 0 ? (
                        <p className="p-4 text-xs text-slate-400 text-center">Aucun article initial dans ce dossier</p>
                      ) : (
                        draft.lines.map((line) => {
                          const currentQty =
                            amendmentQuantities[line.id] !== undefined
                              ? amendmentQuantities[line.id]
                              : line.quantity;
                          const unitP = Number(
                            line.unit_rental_price ||
                              (line.total_price && line.quantity ? Number(line.total_price) / line.quantity : 0) ||
                              5000,
                          );
                          return (
                            <div key={line.id} className="flex items-center justify-between p-3 text-xs gap-3">
                              <div className="flex-1 min-w-0">
                                <div className="flex items-center gap-2">
                                  <span className="font-bold text-slate-900 truncate">
                                    {line.inventory_item_name}
                                  </span>
                                  {itemKindBadge(line.inventory_item_kind)}
                                </div>
                                <span className="text-[11px] text-slate-400">
                                  {formatMoney(unitP)} / unité · Total: {formatMoney(currentQty * unitP)}
                                </span>
                              </div>

                              <div className="flex items-center gap-2 shrink-0">
                                <button
                                  type="button"
                                  onClick={() =>
                                    setAmendmentQuantities({
                                      ...amendmentQuantities,
                                      [line.id]: Math.max(0, currentQty - 1),
                                    })
                                  }
                                  className="h-7 w-7 rounded-lg border border-slate-300 bg-slate-50 font-bold hover:bg-slate-100 flex items-center justify-center text-slate-700"
                                >
                                  -
                                </button>
                                <input
                                  type="number"
                                  min="0"
                                  value={currentQty}
                                  onChange={(e) =>
                                    setAmendmentQuantities({
                                      ...amendmentQuantities,
                                      [line.id]: Math.max(0, parseInt(e.target.value || "0", 10)),
                                    })
                                  }
                                  className="w-16 rounded-lg border border-slate-300 px-2 py-1 text-center font-bold text-slate-900 text-xs"
                                />
                                <button
                                  type="button"
                                  onClick={() =>
                                    setAmendmentQuantities({
                                      ...amendmentQuantities,
                                      [line.id]: currentQty + 1,
                                    })
                                  }
                                  className="h-7 w-7 rounded-lg border border-slate-300 bg-slate-50 font-bold hover:bg-slate-100 flex items-center justify-center text-slate-700"
                                >
                                  +
                                </button>
                              </div>
                            </div>
                          );
                        })
                      )}
                    </div>
                  </div>

                  {/* Added Lines from Catalog */}
                  <div>
                    <span className="text-xs font-bold text-slate-700 uppercase block mb-2">
                      Ajouter des articles du catalogue d'inventaire :
                    </span>

                    {/* Category Filter Tabs for Catalog */}
                    <div className="flex flex-wrap gap-1.5 mb-2.5">
                      {[
                        { key: "all", label: "Toutes les catégories" },
                        { key: "furniture", label: "Mobilier & Chaises" },
                        { key: "tableware", label: "Vaisselle & Couverts" },
                        { key: "linen", label: "Nappes & Textiles" },
                        { key: "tent", label: "Tentes & Chapiteaux" },
                        { key: "pack", label: "Packs Matériels" },
                      ].map((c) => (
                        <button
                          key={c.key}
                          type="button"
                          onClick={() => setCatalogCategoryFilter(c.key)}
                          className={`px-2.5 py-1 rounded-lg text-xs font-bold transition-colors ${
                            catalogCategoryFilter === c.key
                              ? "bg-indigo-600 text-white shadow-xs"
                              : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                          }`}
                        >
                          {c.label}
                        </button>
                      ))}
                    </div>

                    <div className="relative mb-3">
                      <input
                        type="text"
                        value={catalogSearch}
                        onChange={(e) => setCatalogSearch(e.target.value)}
                        placeholder="Rechercher un article par nom, référence ou description (ex: Chaise Napoléon, Table ronde 8p, Pack...)"
                        className="w-full rounded-xl border border-slate-300 pl-9 pr-3 py-2 text-xs font-medium focus:border-indigo-500 focus:ring-1 focus:ring-indigo-500"
                      />
                      <i className="fa-solid fa-search absolute left-3 top-2.5 text-slate-400 text-xs"></i>
                    </div>

                    {filteredCatalogItems.length > 0 ? (
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-56 overflow-y-auto mb-3 pr-1">
                        {filteredCatalogItems.map((catItem) => {
                          const alreadyInDraft = draft.lines.some((l) => l.inventory_item_id === catItem.id);
                          const alreadyAdded = amendmentAddedLines.some((l) => l.inventory_item_id === catItem.id);
                          return (
                            <div
                              key={catItem.id}
                              className="flex items-center justify-between p-2.5 rounded-xl border border-slate-200 bg-white text-xs gap-2 hover:border-indigo-200 transition-colors"
                            >
                              <div className="min-w-0">
                                <p className="font-bold text-slate-900 truncate">{catItem.name}</p>
                                <div className="flex items-center gap-2 mt-0.5">
                                  <span className="text-[10px] text-indigo-700 font-semibold">
                                    {catItem.rental_price ? `${formatMoney(catItem.rental_price)} / u` : "Tarif non renseigné"}
                                  </span>
                                  <span className="text-[10px] text-slate-400">
                                    Stock: {catItem.stock_summary?.available_stock ?? catItem.reported_inventory_quantity ?? "Dispo"}
                                  </span>
                                </div>
                              </div>
                              <button
                                type="button"
                                disabled={alreadyInDraft || alreadyAdded || !catItem.rental_price}
                                onClick={() => {
                                  setAmendmentAddedLines([
                                    ...amendmentAddedLines,
                                    {
                                      inventory_item_id: catItem.id,
                                      inventory_item_name: catItem.name,
                                      inventory_item_kind: catItem.kind,
                                      quantity: 1,
                                      unit_rental_price: Number(catItem.rental_price),
                                      notes: "",
                                    },
                                  ]);
                                }}
                                className="shrink-0 rounded-lg bg-indigo-50 px-2.5 py-1 text-xs font-bold text-indigo-700 hover:bg-indigo-100 disabled:opacity-40 disabled:hover:bg-indigo-50"
                              >
                                {alreadyInDraft || alreadyAdded ? "Déjà inclus" : "+ Ajouter"}
                              </button>
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      <div className="p-4 rounded-xl border border-dashed border-slate-200 text-center text-xs text-slate-400 mb-3">
                        Aucun article ne correspond aux filtres.
                      </div>
                    )}

                    {amendmentAddedLines.length > 0 && (
                      <div className="rounded-xl border border-emerald-200 bg-emerald-50/40 p-3 space-y-2">
                        <span className="text-xs font-bold text-emerald-800 uppercase block">
                          Nouveaux articles ajoutés via cet avenant ({amendmentAddedLines.length}) :
                        </span>
                        {amendmentAddedLines.map((line, idx) => (
                          <div
                            key={line.inventory_item_id}
                            className="flex items-center justify-between bg-white p-2.5 rounded-xl border border-emerald-200 text-xs gap-2"
                          >
                            <div className="flex-1 min-w-0">
                              <p className="font-bold text-slate-900 truncate">{line.inventory_item_name}</p>
                              <span className="text-[10px] text-slate-500">
                                {formatMoney(line.unit_rental_price)} · Total:{" "}
                                {formatMoney(line.quantity * line.unit_rental_price)}
                              </span>
                            </div>
                            <div className="flex items-center gap-2">
                              <input
                                type="number"
                                min="1"
                                value={line.quantity}
                                onChange={(e) => {
                                  const val = Math.max(1, parseInt(e.target.value || "1", 10));
                                  const updated = [...amendmentAddedLines];
                                  updated[idx].quantity = val;
                                  setAmendmentAddedLines(updated);
                                }}
                                className="w-16 rounded-lg border border-slate-300 px-2 py-1 text-center font-bold text-xs"
                              />
                              <button
                                type="button"
                                onClick={() => {
                                  setAmendmentAddedLines(amendmentAddedLines.filter((_, i) => i !== idx));
                                }}
                                className="text-rose-500 hover:text-rose-700 p-1"
                              >
                                <i className="fa-solid fa-trash"></i>
                              </button>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>
          )}

              {/* ── STEP 5: Bilan Financier & Confirmation ──────────────────── */}
              {amendmentStep === 5 && (
                <div className="space-y-4 animate-in fade-in duration-150">
                  <div className="rounded-2xl border border-slate-200 bg-slate-50 p-4 space-y-3">
                    <h4 className="text-xs font-bold text-slate-700 uppercase flex items-center justify-between">
                      <span>Bilan Comparatif Financier de l'Avenant</span>
                      <span className="text-indigo-600 font-mono">Dossier {draft.public_reference}</span>
                    </h4>

                    {/* Breakdown */}
                    <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-xs">
                      <div className="rounded-xl bg-white p-3 border border-slate-200">
                        <span className="text-slate-400 font-semibold block uppercase text-[10px]">
                          Espace / Local ({amendmentVenueName || "Espace Hahitantsoa"})
                        </span>
                        <span className="font-bold text-slate-900 text-sm block mt-1">
                          {formatMoney(amendmentFinancialPreview.newSpaceTotal)}
                        </span>
                      </div>

                      <div className="rounded-xl bg-white p-3 border border-slate-200">
                        <span className="text-slate-400 font-semibold block uppercase text-[10px]">
                          Prestations Scéniques ({amendmentSelectedServices.length})
                        </span>
                        <span className="font-bold text-slate-900 text-sm block mt-1">
                          {formatMoney(amendmentFinancialPreview.newServicesTotal)}
                        </span>
                      </div>

                      <div className="rounded-xl bg-white p-3 border border-slate-200 col-span-2 sm:col-span-1">
                        <span className="text-slate-400 font-semibold block uppercase text-[10px]">
                          Matériels & Logistique ({amendmentRentalType})
                        </span>
                        <span className="font-bold text-slate-900 text-sm block mt-1">
                          {formatMoney(amendmentFinancialPreview.newLinesTotal)}
                        </span>
                      </div>
                    </div>

                    {/* Total comparison banner */}
                    <div className="rounded-xl bg-indigo-900 text-white p-4 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3">
                      <div>
                        <span className="text-[10px] font-bold text-indigo-300 uppercase block">
                          Nouveau Total Dossier Révisé
                        </span>
                        <div className="flex items-baseline gap-2 mt-0.5">
                          <span className="text-xl font-black">{formatMoney(amendmentFinancialPreview.newTotal)}</span>
                          <span className="text-xs text-indigo-300 line-through">
                            (Ancien: {formatMoney(amendmentFinancialPreview.oldTotal)})
                          </span>
                        </div>
                      </div>
                      <div className="text-left sm:text-right">
                        <span className="text-[10px] font-bold text-indigo-300 uppercase block">
                          Variation Nette (Δ Net)
                        </span>
                        <span
                          className={`inline-block text-xs font-black px-2.5 py-0.5 rounded-full mt-0.5 ${
                            amendmentFinancialPreview.delta > 0
                              ? "bg-emerald-500 text-white"
                              : amendmentFinancialPreview.delta < 0
                                ? "bg-amber-400 text-amber-950"
                                : "bg-slate-700 text-slate-200"
                          }`}
                        >
                          {amendmentFinancialPreview.delta > 0
                            ? `+ ${formatMoney(amendmentFinancialPreview.delta)}`
                            : amendmentFinancialPreview.delta < 0
                              ? `- ${formatMoney(Math.abs(amendmentFinancialPreview.delta))}`
                              : "0 Ar (Inchangé)"}
                        </span>
                      </div>
                    </div>

                    {/* Schedule impact */}
                    <div className="grid grid-cols-3 gap-2 text-xs pt-2">
                      <div className="rounded-lg bg-white p-2.5 border border-slate-200 text-center">
                        <span className="text-[10px] font-semibold text-slate-400 uppercase block">
                          Nouveau Versement Contractuel
                        </span>
                        <span className="font-bold text-amber-600 block mt-0.5">
                          {formatMoney(amendmentFinancialPreview.effectiveNewDeposit)}
                        </span>
                      </div>
                      <div className="rounded-lg bg-white p-2.5 border border-slate-200 text-center">
                        <span className="text-[10px] font-semibold text-slate-400 uppercase block">Total Déjà Versé</span>
                        <span className="font-bold text-emerald-600 block mt-0.5">{formatMoney(totalPaidAmount)}</span>
                      </div>
                      <div className="rounded-lg bg-white p-2.5 border border-slate-200 text-center">
                        <span className="text-[10px] font-semibold text-slate-400 uppercase block">
                          Nouveau Reste à Payer
                        </span>
                        <span className="font-bold text-rose-600 block mt-0.5">
                          {formatMoney(amendmentFinancialPreview.newRemainingToPay)}
                        </span>
                      </div>
                    </div>
                  </div>

                  {documents.some((doc) => doc.contract_revision?.state === "effective") ? (
                    <p className="text-sm text-slate-700">La préparation conserve le dossier actuel. Joignez l’avenant signé pour le faire examiner avant application.</p>
                  ) : (
                  <div className="rounded-xl border border-slate-200 p-3 bg-white flex items-center gap-3">
                    <input
                      type="checkbox"
                      id="autoApply"
                      checked={autoApplyAmendment}
                      onChange={(e) => setAutoApplyAmendment(e.target.checked)}
                      className="h-4 w-4 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                    />
                    <label htmlFor="autoApply" className="text-xs text-slate-700 cursor-pointer">
                      <strong className="block text-slate-900">Appliquer directement l'avenant</strong>
                      Mettre à jour immédiatement les lignes, tarifs et générer l'acte d'avenant contractuel.
                    </label>
                  </div>
                  )}
                </div>
              )}
            </div>

            {/* Footer Navigation */}
            <div className="flex items-center justify-between pt-4 border-t border-slate-100 shrink-0">
              <span className="text-xs text-slate-400 font-medium">Étape {amendmentStep} sur 5</span>

              <div className="flex items-center gap-2">
                {amendmentStep > 1 && (
                  <button
                    type="button"
                    onClick={() => setAmendmentStep((s) => (s - 1) as 1 | 2 | 3 | 4 | 5)}
                    className="rounded-xl border border-slate-300 px-4 py-2 text-xs font-bold text-slate-700 hover:bg-slate-50 transition-colors"
                  >
                    ← Précédent
                  </button>
                )}

                <button
                  type="button"
                  onClick={() => setShowAmendmentModal(false)}
                  className="rounded-xl border border-slate-200 px-3.5 py-2 text-xs font-bold text-slate-500 hover:bg-slate-50 transition-colors"
                >
                  Annuler
                </button>

                {amendmentStep < 5 ? (
                  <button
                    type="button"
                    onClick={() => {
                      if (amendmentStep === 1 && !amendmentReason.trim() && !amendmentReasonSelect.trim()) {
                        setError("Le motif de l'avenant est obligatoire.");
                        return;
                      }
                      setError(null);
                      setAmendmentStep((s) => (s + 1) as 1 | 2 | 3 | 4 | 5);
                    }}
                    className="rounded-xl bg-indigo-600 px-5 py-2 text-xs font-bold text-white hover:bg-indigo-700 transition-colors"
                  >
                    Suivant →
                  </button>
                ) : (
                  <>
                  {amendmentStep === 5 && documents.some((doc) => doc.contract_revision?.state === "effective") && (
                    <label className="flex items-center gap-2 text-sm">
                      <input type="checkbox" checked={correctiveAmendment}
                        onChange={(event) => setCorrectiveAmendment(event.target.checked)} />
                      Préparer un avenant correctif après facturation ou sortie
                    </label>
                  )}
                  <button
                    type="button"
                    onClick={(e) => void submitAmendment(e)}
                    disabled={busy !== null}
                    className="rounded-xl bg-emerald-600 px-6 py-2 text-xs font-bold text-white hover:bg-emerald-700 disabled:opacity-50 transition-colors flex items-center gap-1.5 shadow-sm"
                  >
                    {busy === "amendment" ? (
                      <>
                        <i className="fa-solid fa-spinner fa-spin"></i> Traitement...
                      </>
                    ) : (
                      <>
                        <i className="fa-solid fa-check"></i> Valider et Créer l'Avenant
                      </>
                    )}
                  </button>
                  </>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ── Conflict Arbitration & Rescheduling Modal ────────────────────── */}
      <DraftConflictResolutionModal
        isOpen={showConflictModal}
        onClose={() => setShowConflictModal(false)}
        event={conflictModalTarget}
        initialTab={conflictModalTab}
        onResolved={load}
      />

      {/* ── Edit Reference Modal ────────────────────────────────────────── */}
      {showEditRefModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <div className="w-full max-w-md rounded-2xl bg-white dark:bg-slate-900 p-6 shadow-2xl border border-slate-200 dark:border-slate-800 space-y-4 animate-in fade-in zoom-in-95">
            <div className="flex items-center justify-between">
              <h3 className="text-lg font-bold text-slate-900 dark:text-slate-100 flex items-center gap-2">
                <i className="fa-solid fa-pen-to-square text-indigo-600"></i>
                Modifier la référence du dossier
              </h3>
              <button
                type="button"
                onClick={() => setShowEditRefModal(false)}
                className="text-slate-400 hover:text-slate-600"
              >
                <i className="fa-solid fa-xmark text-lg"></i>
              </button>
            </div>

            <p className="text-xs text-slate-500 dark:text-slate-400 leading-relaxed">
              La modification de la référence met à jour automatiquement l'ensemble du dossier :
              <strong> proforma, contrat, fiches de préparation, bons de livraison et de retour, factures, reçus de paiement</strong> et <strong>journal d'audit</strong>.
            </p>

            <form onSubmit={handleUpdateReference} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-slate-700 dark:text-slate-300 uppercase mb-1">
                  Nouvelle référence (ex: H-050/2026)
                </label>
                <input
                  type="text"
                  value={editRefInput}
                  onChange={(e) => setEditRefInput(e.target.value)}
                  placeholder="ex: H-050/2026"
                  className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 px-3.5 py-2 text-sm font-mono font-bold text-slate-900 dark:text-slate-100 focus:border-indigo-500 focus:outline-none"
                  required
                />
              </div>

              {editRefError && (
                <div className="rounded-xl bg-rose-50 border border-rose-200 p-3 text-xs text-rose-700 font-medium flex items-center gap-2">
                  <i className="fa-solid fa-triangle-exclamation shrink-0"></i>
                  {editRefError}
                </div>
              )}

              <div className="flex justify-end gap-3 pt-2">
                <button
                  type="button"
                  onClick={() => setShowEditRefModal(false)}
                  className="px-4 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-100 rounded-xl"
                >
                  Annuler
                </button>
                <button
                  type="submit"
                  disabled={editRefLoading}
                  className="inline-flex items-center gap-2 px-4 py-2 bg-indigo-600 hover:bg-indigo-700 text-white rounded-xl text-xs font-bold shadow-sm transition disabled:opacity-50"
                >
                  {editRefLoading ? (
                    <>
                      <i className="fa-solid fa-spinner fa-spin"></i>
                      Mise à jour...
                    </>
                  ) : (
                    <>
                      <i className="fa-solid fa-check"></i>
                      Enregistrer la référence
                    </>
                  )}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Proforma Version History Modal */}
      <ProformaVersionHistoryModal
        isOpen={showProformaHistoryModal}
        onClose={() => setShowProformaHistoryModal(false)}
        summary={proformaHistory}
        onPreviewVersion={(version) => {
          setShowProformaHistoryModal(false);
          setPreviewModal({
            title: `Proforma / Devis Hahitantsoa — ${version.versionLabel} (${version.statusLabel})`,
            documentInstanceId: version.id,
            templateKey: version.instance.template_key || "hahitantsoa.proforma.v1",
            type: "proforma",
          });
        }}
        onCreateNewRevision={handleCreateProformaRevision}
        isCreatingRevision={busy === "create-proforma-revision"}
        isConfirmed={contractSigned}
        domain="hahitantsoa"
      />

      {/* ── Document Live Editor Modal ───────────────────────────────── */}
      {liveEditorState && (
        <DocumentLiveEditorModal
          isOpen={liveEditorState.isOpen}
          onClose={() => setLiveEditorState(null)}
          documentInstanceId={liveEditorState.documentInstanceId}
          title={liveEditorState.title}
          templateKey={liveEditorState.templateKey}
          onSaved={async () => {
            await load();
            setActionNotice("Document modifié et PDF synchronisé avec succès.");
          }}
        />
      )}

      {/* ── Cancellation Modal (Force Majeure) ───────────────────────── */}
      {showCancelModal && (
        <div
          data-testid="cancellation-modal"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 backdrop-blur-sm animate-in fade-in"
        >
          <div className="w-full max-w-lg rounded-3xl bg-white dark:bg-slate-900 p-6 shadow-2xl border border-slate-200 dark:border-slate-800 space-y-5">
            <div className="flex items-start justify-between">
              <div className="flex items-center gap-3">
                <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-rose-100 dark:bg-rose-900/40 text-rose-600 dark:text-rose-400 text-xl">
                  <i className="fa-solid fa-triangle-exclamation"></i>
                </div>
                <div>
                  <h3 className="text-lg font-bold text-slate-900 dark:text-white">
                    Annulation de l'événement
                  </h3>
                  <p className="text-xs font-medium text-rose-600 dark:text-rose-400">
                    Cas de force majeure exclusivement
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => {
                  setShowCancelModal(false);
                  setCancelError(null);
                }}
                className="text-slate-400 hover:text-slate-600 dark:hover:text-slate-200 p-1"
              >
                <i className="fa-solid fa-xmark text-lg"></i>
              </button>
            </div>

            {/* Contractual Warning */}
            <div className="rounded-2xl border border-rose-200 dark:border-rose-900/60 bg-rose-50/80 dark:bg-rose-950/30 p-4 text-xs text-rose-900 dark:text-rose-200 space-y-2">
              <div className="flex items-center gap-2 font-bold text-rose-700 dark:text-rose-400 uppercase tracking-wide">
                <i className="fa-solid fa-scale-balanced"></i>
                Conditions Contractuelles Hahitantsoa
              </div>
              <p className="leading-relaxed">
                Conformément aux conditions générales du contrat Hahitantsoa, une réservation confirmée ne peut être annulée qu'en cas de <strong>force majeure dument justifié</strong> (catastrophe naturelle, deuil direct, arrêté administratif).
              </p>
              <p className="leading-relaxed font-semibold text-rose-800 dark:text-rose-300">
                ⚠️ Aucun remboursement des versements contractuels déjà effectués ne sera consenti en cas d'annulation Client. Les sommes versées restent acquises à titre d'indemnité contractuelle forfaitaire (sauf force majeure Prestataire, Article 10 al. 3).
              </p>
            </div>

            {cancelError && (
              <div className="rounded-xl border border-rose-200 bg-rose-100 p-3 text-xs font-semibold text-rose-800">
                {cancelError}
              </div>
            )}

            {/* Mandatory detailed reason */}
            <div className="space-y-2">
              <label className="block text-xs font-bold text-slate-700 dark:text-slate-300 uppercase tracking-wide">
                Motif détaillé de force majeure *
              </label>
              <textarea
                value={cancellationReason}
                onChange={(e) => {
                  setCancellationReason(e.target.value);
                  if (cancelError) setCancelError(null);
                }}
                rows={4}
                placeholder="Décrivez précisément les circonstances de force majeure (ex : inondation majeure, arrêté préfectoral interdisant les rassemblements)..."
                className="w-full rounded-2xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 p-3 text-sm text-slate-900 dark:text-white placeholder-slate-400 focus:border-rose-500 focus:outline-none focus:ring-2 focus:ring-rose-500/20"
              />
              <div className="flex justify-between items-center text-xs text-slate-500">
                <span>Au moins 15 caractères requis</span>
                <span className={cancellationReason.trim().length >= 15 ? "text-emerald-600 font-bold" : "text-amber-600"}>
                  {cancellationReason.trim().length} / 15 min.
                </span>
              </div>
            </div>

            {/* Actions */}
            <div className="flex justify-end gap-3 pt-2">
              <button
                type="button"
                onClick={() => {
                  setShowCancelModal(false);
                  setCancelError(null);
                }}
                disabled={busy !== null}
                className="rounded-xl border border-slate-200 dark:border-slate-700 px-4 py-2.5 text-sm font-semibold text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                Retour
              </button>
              <button
                type="button"
                onClick={() => void handleCancelEvent()}
                disabled={cancellationReason.trim().length < 15 || busy !== null}
                className="flex items-center gap-2 rounded-xl bg-rose-600 px-5 py-2.5 text-sm font-bold text-white shadow-sm hover:bg-rose-700 disabled:opacity-50 disabled:cursor-not-allowed transition-all"
              >
                {busy === "cancel" ? (
                  <>
                    <i className="fa-solid fa-spinner fa-spin"></i> Annulation...
                  </>
                ) : (
                  <>
                    <i className="fa-solid fa-ban"></i> Confirmer l'annulation
                  </>
                )}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
