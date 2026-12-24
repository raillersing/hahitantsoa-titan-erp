import ProformaRequestButton from "../components/ProformaRequestButton";
import { DossierAttachmentsPanel } from "../components/DossierAttachmentsPanel";
import { hasAppliedRevision, type AppliedRevisionExpectation } from "../syncAppliedRevision";
import { CurrentContractFinancePanel } from "../components/CurrentContractFinancePanel";
import { useLiveRefresh, optionalLiveRead } from "../useLiveRefresh";
import React, { useState, useEffect, useRef, useCallback, useMemo } from "react";
import { AppScope } from "../App";
import DocumentArtifactPreviewPanel from "../DocumentArtifactPreviewPanel";
import DocumentLiveEditorModal from "../DocumentLiveEditorModal";
import { DocumentPreview } from "./DocumentPreview";
import { printDocumentHtml } from "./DocumentCanvasViewer";
import { DocumentPreviewDispatcher } from "../documents/document-preview-dispatcher";
import { ProspectConversionAssistant } from "./ProspectConversionAssistant";
import PaymentWhatsAppReminderButton from "../PaymentWhatsAppReminderButton";
import LifecycleTimeline, { type LifecycleGuideActionKey } from "./LifecycleTimeline";
import PaymentRegistrationModal from "./PaymentRegistrationModal";
import { useOptionalAuth } from "../AuthContext";
import { capabilitiesForUser } from "../capabilities";
import { ProformaVersionHistoryModal } from "../components/ProformaVersionHistoryModal";
import { buildProformaVersionHistory } from "../proformaVersionHistory";
import { getAppliedTitanAmendments, hasContractSignature } from "../syncContractEvidence";
import { DossierCommercialSignatureSection } from "../features/signatures/components/DossierCommercialSignatureSection";
import { PreconfirmationRevisionPanel } from "../features/contractRevision/PreconfirmationRevisionPanel";
import { formatOperationalRevision, listFiscalDocuments, selectFiscalArtifact } from "../syncFiscalDocuments";
import { generateInitialContractRespectingWorkflow } from "../contractGeneration";
import {
  DraftConflictResolutionModal,
  type ConflictResolutionTarget,
} from "./DraftConflictResolutionModal";
import {
  getReservationDraft,
  getCustomer,
  getContractWorkflow,
  prepareContractAmendment,
  getReservationDraftDocumentInstances,
  markReservationDraftContractSigned,
  confirmReservationDraft,
  convertProformaToContract,
  createReservationDraftDocumentInstance,
  generateReservationDraftDocumentInstance,
  generateReservationDraftDocumentInstancePdf,
  voidProforma,
  getPayments,
  recordConfirmedDeposit,
  createReservationDraftAmendment,
  closeReservationDraft,
  getReservationDraftCloseoutSummary,
  getReservationDraftLifecycle,
  getInventoryItems,
  updateReservationDraftPublicReference,
  getReturnOperations,
  createReturnOperation,
  validateReturnOperation,
  getDamageLossSettlements,
  getDamageLossSettlementExecutions,
  createDamageLossSettlement,
  validateDamageLossSettlement,
} from "../api";
import type {
  LifecycleSummary,
  ReservationCloseoutSummary,
  ReservationDraft,
  Customer,
  DocumentInstance,
  Payment,
  InventoryItem,
  InventoryReturnOperation,
  InventoryDamageLossSettlement,
  InventoryDamageLossSettlementExecution,
} from "../types";
import { calculateTitanCautionAmount } from "../utils";

/* ── inline helpers ────────────────────────────────────────────────── */

function safeNumber(
  value: number | string | undefined | null,
  fallback = 0,
): number {
  if (value === undefined || value === null || value === "") return fallback;
  const num =
    typeof value === "string"
      ? parseFloat(value.replace(/\s/g, "").replace(/,/g, "."))
      : Number(value);
  return Number.isNaN(num) ? fallback : num;
}

function formatMoney(
  value: number | string | undefined | null,
  fallback = "0 Ar",
): string {
  const num =
    typeof value === "string"
      ? parseFloat(value.replace(/\s/g, "").replace(/,/g, "."))
      : Number(value);
  if (Number.isNaN(num)) return fallback;
  return `${num.toLocaleString("fr-FR")} Ar`;
}

function formatDateFr(dateStr: string | undefined): string {
  if (!dateStr) return "Date non renseignée";
  const parts = dateStr.split("-");
  if (parts.length >= 3) {
    const year = parts[0];
    const month = parseInt(parts[1], 10);
    const day = parseInt(parts[2].substring(0, 2), 10);
    const months = [
      "janvier",
      "février",
      "mars",
      "avril",
      "mai",
      "juin",
      "juillet",
      "août",
      "septembre",
      "octobre",
      "novembre",
      "décembre",
    ];
    if (month >= 1 && month <= 12 && !isNaN(day)) {
      const dayStr = day < 10 ? `0${day}` : `${day}`;
      return `${dayStr} ${months[month - 1]} ${year}`;
    }
  }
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
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

/* ── types ────────────────────────────────────────────────────────── */

type PreviewDoc =
  | "proforma"
  | "facture"
  | "contrat"
  | "annexes"
  | "bon_livraison"
  | "fiche_preparation"
  | "bon_retour"
  | "facture_casse"
  | "recu_remboursement"
  | "avenant"
  | "recu_paiement"
  | null;

type PreviewModalState = {
  title: string;
  documentInstanceId?: string | null;
  templateKey?: string;
  type?: string;
} | null;

interface ReservationDetailPageProps {
  onNavigate: (scope: any, param?: string) => void;
  param?: string;
  onBack?: () => void;
  returnContext?: { from: string; param?: string } | null;
  /** "Titan" | "Hahitantsoa" – passed by the router / parent */
  domain?: string;
  onResolveRouteHeader?: (header: { title: string; breadcrumbLabel?: string } | null) => void;
}

/* ── component ────────────────────────────────────────────────────── */

export default function ReservationDetailPage({
  onNavigate,
  param,
  onBack,
  returnContext,
  domain = "Titan",
  onResolveRouteHeader,
}: ReservationDetailPageProps) {
  const draftId = param || "";
  const auth = useOptionalAuth();
  const user = auth?.state.status === "authenticated" ? auth.state.user : null;
  const caps = user ? capabilitiesForUser(user) : null;
  const canSensitiveWrite = caps ? caps.canSensitiveWrite : true;
  const canWriteFinancials = caps ? (caps.canManageFinance || caps.canSensitiveWrite) : true;

  /* ── data state ───────────────────────────────────────────────── */
  const [draft, setDraft] = useState<ReservationDraft | null>(null);
  const [customer, setCustomer] = useState<Customer | null>(null);
  const [documentInstances, setDocumentInstances] = useState<DocumentInstance[]>([]);
  const [contractWorkflow, setContractWorkflow] = useState<{ initial_proposal_enabled: boolean; has_bound_contract: boolean } | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionLoading, setActionLoading] = useState<string | null>(null);
  const [showAmendmentForm, setShowAmendmentForm] = useState(false);
  const [showProformaHistoryModal, setShowProformaHistoryModal] = useState(false);
  const [correctiveAmendment, setCorrectiveAmendment] = useState(false);
  const amendmentSubmission = useRef(false);
  const [amendmentReason, setAmendmentReason] = useState("");
  const [amendmentNotes, setAmendmentNotes] = useState("");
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
  const [catalogItems, setCatalogItems] = useState<InventoryItem[]>([]);
  const [catalogSearch, setCatalogSearch] = useState("");
  const [titanCatalogCategory, setTitanCatalogCategory] = useState("all");
  const [amendmentStep, setAmendmentStep] = useState(1);
  const [amendmentError, setAmendmentError] = useState<string | null>(null);
  const [payments, setPayments] = useState<
    {
      id: string;
      date: string;
      method: string;
      amount: number;
      note: string;
      reference?: string;
      receipt_document?: DocumentInstance | null;
      payment_kind?: string;
    }[]
  >([]);
  const depositRecordingKeyRef = useRef<string | null>(null);
  const [closeoutSummary, setCloseoutSummary] = useState<ReservationCloseoutSummary | null>(null);
  const [lifecycleSummary, setLifecycleSummary] = useState<LifecycleSummary | null>(null);
  const [lifecycleError, setLifecycleError] = useState(false);
  const [previewModal, setPreviewModal] = useState<PreviewModalState>(null);
  const [showPaymentModal, setShowPaymentModal] = useState(false);
  const [paymentModalInitialKind, setPaymentModalInitialKind] = useState<string>("deposit");
  const [signatureRefreshKey, setSignatureRefreshKey] = useState(0);
  const [revisionRefreshKey, setRevisionRefreshKey] = useState(0);

  const [liveEditorState, setLiveEditorState] = useState<{
    isOpen: boolean;
    documentInstanceId: string;
    title: string;
    templateKey: string;
  } | null>(null);

  const handleOpenLiveEditor = async (templateKey: string, title: string) => {
    if (!draft) return;
    let targetInstance = documentInstances.find(
      (d) => d.template_key === templateKey && d.status !== "voided",
    );
    if (!targetInstance) {
      try {
        setActionLoading(`prep-live-editor-${templateKey}`);
        targetInstance = await createReservationDraftDocumentInstance(draft.id, {
          template_key: templateKey,
        });
        await generateReservationDraftDocumentInstance(draft.id, targetInstance.id);
        await generateReservationDraftDocumentInstancePdf(draft.id, targetInstance.id);
        const docs = await getReservationDraftDocumentInstances(draft.id);
        setDocumentInstances(docs);
      } catch (err: any) {
        showToast(
          err?.message || "Erreur lors de la préparation du document pour modification.",
          "error",
        );
        return;
      } finally {
        setActionLoading(null);
      }
    }

    setLiveEditorState({
      isOpen: true,
      documentInstanceId: targetInstance.id,
      title,
      templateKey,
    });
  };

  const [showConflictModal, setShowConflictModal] = useState(false);
  const [conflictModalTarget, setConflictModalTarget] = useState<ConflictResolutionTarget | null>(null);
  const [conflictModalTab, setConflictModalTab] = useState<"reschedule" | "waitlist" | "cancel">("reschedule");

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
      const updated = await updateReservationDraftPublicReference(draft.id, trimmed);
      setDraft(updated);
      setShowEditRefModal(false);
      setToast({ message: `Numéro de dossier mis à jour : ${updated.public_reference}`, type: "success" });
      try {
        const instances = await getReservationDraftDocumentInstances(draft.id);
        setDocumentInstances(instances);
      } catch {}
    } catch (err: any) {
      setEditRefError(err?.message || "Erreur lors de la modification de la référence.");
    } finally {
      setEditRefLoading(false);
    }
  };

  const toConflictTarget = useCallback((targetDraft: ReservationDraft): ConflictResolutionTarget => {
    return {
      id: targetDraft.id,
      category: "titan",
      title: targetDraft.public_reference,
      customerName: targetDraft.customer_display_name || "Client",
      startAt: targetDraft.start_at,
      endAt: targetDraft.end_at,
      location: "Enlèvement magasin / Dépôt",
      raw: targetDraft,
    };
  }, []);

  /* ── fetch on mount ───────────────────────────────────────────── */
  const load = useCallback(async () => {
    if (!draftId) {
      setError("Aucun identifiant de réservation fourni.");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const d = await getReservationDraft(draftId);
      setDraft(d);

      // Fetch the linked customer
      if (d.customer_id) {
        try {
          const c = await getCustomer(d.customer_id);
          setCustomer(c);
        } catch {
          // Non-fatal: customer fetch failed
        }
      }

      // Fetch document instances (proforma, contract, etc.)
      try {
        const instances = await getReservationDraftDocumentInstances(d.id);
        setDocumentInstances(instances);
      } catch {
        // Non-fatal: document instances fetch failed
      }
      try {
        const paymentRecords = await getPayments(d.id);
        setPayments(paymentRecords
          .filter((payment: Payment) =>
            payment.payment_status === "confirmed" || payment.payment_status === "reconciled",
          )
          .map((payment: Payment) => ({
            id: payment.id,
            date: payment.paid_at || payment.created_at,
            method: payment.payment_method,
            amount: Number(payment.amount),
            note: payment.notes || payment.payment_kind,
            reference: payment.external_reference || undefined,
            receipt_document: payment.receipt_document,
            payment_kind: payment.payment_kind,
          })));
      } catch {
        // Non-fatal: payment loading failure does not hide the dossier.
      }
      try {
        const summary = await getReservationDraftCloseoutSummary(d.id);
        setCloseoutSummary(summary);
      } catch {
        // Non-fatal: closeout access may be unavailable for the current role.
      }
      try {
        const summary = await getReservationDraftLifecycle(d.id);
        setLifecycleSummary(summary);
        setLifecycleError(false);
      } catch {
        setLifecycleError(true);
      }
      try {
        const [returnOps, settlements, executions, items] = await Promise.all([
          getReturnOperations().catch(() => []),
          getDamageLossSettlements().catch(() => []),
          getDamageLossSettlementExecutions().catch(() => []),
          getInventoryItems().catch(() => []),
        ]);
        setReturnOperations(returnOps);
        setDamageSettlements(settlements);
        setDamageSettlementExecutions(executions);
        if (items && items.length > 0) setCatalogItems(items);
      } catch {
        // Non-fatal: logistics records may be empty
      }
    } catch (err: any) {
      setError(
        err?.message || "Erreur lors du chargement de la réservation.",
      );
    } finally {
      setLoading(false);
    }
  }, [draftId]);

  useEffect(() => {
    void load();
  }, [load]);
  const refreshEpoch = useRef(0);
  const applicationRefresh = useRef<AbortSignal | null>(null);
  useEffect(() => () => { refreshEpoch.current++; applicationRefresh.current = null; }, [draftId]);

  const refreshDossierFacts = async (signal: AbortSignal, strict = false, expected?: AppliedRevisionExpectation) => {
    if (!draftId || signal.aborted) return;
    if (!strict && applicationRefresh.current) return;
    const epoch = ++refreshEpoch.current;
    if (strict) applicationRefresh.current = signal;
    const read = <T,>(request: Promise<T>) => strict ? request : optionalLiveRead(request);
    try {
      const revisionBefore = strict ? (await getContractWorkflow("titan", draftId, signal)).effective_revision : null;
      const current = await getReservationDraft(draftId, signal);
      const [instances, records, lifecycle, summary, returns, settlements, executions] = await Promise.all([
        read(getReservationDraftDocumentInstances(draftId, signal)),
        read(getPayments(draftId, signal)),
        read(getReservationDraftLifecycle(draftId, signal)),
        optionalLiveRead(getReservationDraftCloseoutSummary(draftId, signal)),
        optionalLiveRead(getReturnOperations(signal)),
        optionalLiveRead(getDamageLossSettlements(signal)),
        optionalLiveRead(getDamageLossSettlementExecutions(undefined, signal)),
      ]);
      if (strict) {
        const latest = await getReservationDraft(draftId, signal);
        const revisionAfter = (await getContractWorkflow("titan", draftId, signal)).effective_revision;
        if (!instances || current.id !== draftId || latest.id !== draftId || !current.updated_at ||
            current.updated_at !== latest.updated_at ||
            !hasAppliedRevision(instances, "titan", draftId, expected, revisionBefore, revisionAfter)) {
          throw new Error("Révision appliquée ou données du dossier non vérifiables après actualisation.");
        }
      }
      if (signal.aborted || epoch !== refreshEpoch.current) {
        if (strict) throw new Error("Actualisation remplacée ou annulée.");
        return;
      }
      setCloseoutSummary(summary);
      setReturnOperations(returns ?? []);
      setDamageSettlements(settlements ?? []);
      setDamageSettlementExecutions(executions ?? []);
      setDraft(current);
      setDocumentInstances(instances ?? []);
      setPayments((records ?? []).filter((payment) => payment.payment_status === "confirmed" || payment.payment_status === "reconciled").map((payment) => ({
        id: payment.id, date: payment.paid_at || payment.created_at, method: payment.payment_method,
        amount: Number(payment.amount), note: payment.notes || payment.payment_kind,
        reference: payment.external_reference || undefined, receipt_document: payment.receipt_document,
        payment_kind: payment.payment_kind,
      })));
      setLifecycleSummary(lifecycle);
      setLifecycleError(!lifecycle);
    } finally {
      if (strict && applicationRefresh.current === signal) applicationRefresh.current = null;
    }
  };
  useLiveRefresh((signal) => refreshDossierFacts(signal), draftId ?? "", Boolean(draft && draft.id === draftId && !loading));

  /* ── local UI state ───────────────────────────────────────────── */
  const [activeTab, setActiveTab] = useState("contrat");
  const [returnOperations, setReturnOperations] = useState<InventoryReturnOperation[]>([]);
  const [damageSettlements, setDamageSettlements] = useState<InventoryDamageLossSettlement[]>([]);
  const [damageSettlementExecutions, setDamageSettlementExecutions] = useState<InventoryDamageLossSettlementExecution[]>([]);
  const [returnCheckedItems, setReturnCheckedItems] = useState<Record<string, { returned: number; status: "conforme" | "degrade" | "manquant" }>>({});
  const [breakageDeductions, setBreakageDeductions] = useState<Record<string, { qty: number; unitCost: number; notes: string }>>({});
  const [busyOp, setBusyOp] = useState<string | null>(null);
  const [toast, setToast] = useState<{
    message: string;
    type: "info" | "success" | "warning" | "error";
  } | null>(null);
  const [paymentError, setPaymentError] = useState<string | null>(null);
  const [previewDoc, setPreviewDoc] = useState<PreviewDoc>(null);
  const [showConversionAssistant, setShowConversionAssistant] =
    useState(false);
  const preparationStep = lifecycleSummary?.steps.find((step) => step.key === "preparation");
  const preparationReady = preparationStep?.status === "done";

  const showToast = (
    message: string,
    type: "info" | "success" | "warning" | "error" = "info",
  ) => {
    setToast({ message, type });
    setTimeout(() => setToast(null), 3000);
  };

  const refreshLifecycle = async (reservationDraftId: string) => {
    try {
      setLifecycleSummary(await getReservationDraftLifecycle(reservationDraftId));
      setLifecycleError(false);
    } catch {
      // Keep the last successfully loaded operational context on a transient refresh failure.
      setLifecycleError(true);
    }
  };

  const closePreview = () => setPreviewDoc(null);

  const openAmendmentWizard = async () => {
    setCorrectiveAmendment(false);
    setAmendmentStep(1);
    setAmendmentReason("");
    setAmendmentNotes("");
    const initialQuantities: Record<string, number> = {};
    (draft?.lines || []).forEach((l) => {
      initialQuantities[l.id] = l.quantity;
    });
    setAmendmentQuantities(initialQuantities);
    setAmendmentAddedLines([]);
    setCatalogSearch("");
    setShowAmendmentForm(true);

    try {
      const items = await getInventoryItems();
      setCatalogItems(items);
    } catch {
      // Keep empty fallback
    }
  };

  const amendmentStepTitles = ["Motif", "Période", "Articles", "Résumé"];

  const goToNextAmendmentStep = () => {
    if (amendmentStep === 1 && !amendmentReason.trim()) return;
    setAmendmentStep((current) => Math.min(4, current + 1));
  };

  const handleCreateTitanAmendment = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!draft) return;
    setAmendmentError(null);
    if (amendmentSubmission.current) return;
    amendmentSubmission.current = true;
    setActionLoading("amendment");
    try {
      const activeExistingLines = draft.lines
        .map((line) => ({
          inventory_item_id: line.inventory_item_id,
          quantity: amendmentQuantities[line.id] !== undefined ? amendmentQuantities[line.id] : line.quantity,
          notes: line.notes || "",
        }))
        .filter((l) => l.quantity > 0);

      const addedLines = amendmentAddedLines
        .map((line) => ({
          inventory_item_id: line.inventory_item_id,
          quantity: line.quantity,
          notes: line.notes || "",
        }))
        .filter((l) => l.quantity > 0);

      const allLines = [...activeExistingLines, ...addedLines];

      if (allLines.length === 0) {
        setAmendmentError("L'avenant doit comporter au moins un article.");
        showToast("L'avenant doit comporter au moins un article.", "error");
        return;
      }

      const workflow = await getContractWorkflow("titan", draft.id);
      if (workflow.amendment_mode === "blocked") {
        throw new Error("Ce dossier ne permet pas de préparer un avenant dans son état actuel.");
      }
      if (workflow.amendment_mode === "versioned") {
        await prepareContractAmendment("titan", draft.id, {
          reason: amendmentReason.trim(), notes: amendmentNotes.trim(), lines: allLines,
          ...(correctiveAmendment ? { corrective: true } : {}),
        });
        setShowAmendmentForm(false);
        showToast("Avenant préparé. Joignez le document signé pour le faire examiner.", "success");
        await refreshDossierFacts(new AbortController().signal);
        return;
      }
      await createReservationDraftAmendment(draft.id, {
        reason: amendmentReason.trim(),
        notes: amendmentNotes.trim(),
        changed_lines: allLines,
      });

      // Regenerate proforma if it was previously generated to keep amounts in sync
      if (proformaInstance) {
        try {
          const newProforma = await createReservationDraftDocumentInstance(draft.id, { template_key: "titan.proforma.v1" });
          await generateReservationDraftDocumentInstance(draft.id, newProforma.id);
          await generateReservationDraftDocumentInstancePdf(draft.id, newProforma.id);
        } catch (docErr) {
          console.warn("Could not regenerate Titan proforma:", docErr);
          showToast("Avenant appliqué, mais la régénération du devis/proforma a rencontré une erreur.", "warning");
        }
      }

      setShowAmendmentForm(false);
      setAmendmentReason("");
      setAmendmentNotes("");
      setAmendmentQuantities({});
      setAmendmentAddedLines([]);
      showToast("Avenant Titan généré et appliqué avec succès.", "success");

      const updatedDraft = await getReservationDraft(draft.id);
      setDraft(updatedDraft);
      await refreshLifecycle(draft.id);
      const instances = await getReservationDraftDocumentInstances(draft.id);
      setDocumentInstances(instances);
    } catch (err: any) {
      const msg = err?.message || "Erreur lors de la génération de l'avenant.";
      setAmendmentError(msg);
      showToast(msg, "error");
    } finally {
      amendmentSubmission.current = false;
      setActionLoading(null);
    }
  };

  const handleGenerateTitanContract = async () => {
    if (!draft) return;
    if (!canSensitiveWrite) {
      showToast("Action non autorisée : la génération du contrat est réservée au pôle commercial.", "error");
      return;
    }
    setActionLoading("generate-contract");
    try {
      const result = await generateInitialContractRespectingWorkflow({
        scope: "titan",
        dossierId: draft.id,
        documents: documentInstances,
        legacyGenerate: async () => {
          const inst = await createReservationDraftDocumentInstance(draft.id, {
            template_key: "titan.material_contract.v1",
          });
          await generateReservationDraftDocumentInstance(draft.id, inst.id);
          return inst;
        },
      });
      const updatedDocs = await getReservationDraftDocumentInstances(draft.id);
      setDocumentInstances(updatedDocs);
      await refreshLifecycle(draft.id);
      if (result.mode === "versioned") {
        setSignatureRefreshKey((value) => value + 1);
        showToast("Contrat officiel Titan généré et prêt pour signature (TitanSign ou scan papier).", "success");
      } else {
        showToast("Contrat officiel Titan généré avec succès.", "success");
      }
    } catch (err: any) {
      showToast(err?.message || "Erreur lors de la génération du contrat officiel.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  /* ── action handlers (real API) ───────────────────────────────── */
  const handleContractSigned = async () => {
    if (!draft) return;
    if (!canSensitiveWrite) {
      showToast("Action non autorisée : la signature de contrat est réservée au pôle commercial.", "error");
      return;
    }
    setActionLoading("contract");
    try {
      const result = await markReservationDraftContractSigned(draft.id);
      setDraft(result.reservation_draft);
      await refreshLifecycle(draft.id);
      showToast("Contrat marqué comme signé.", "success");
    } catch (err: any) {
      showToast(
        err?.message || "Erreur lors de la signature du contrat.",
        "error",
      );
    } finally {
      setActionLoading(null);
    }
  };

  const handleDepositReceived = async () => {
    if (!draft) return;
    setActionLoading("deposit");
    try {
      const amount = Number(depositAmount);
      if (!Number.isFinite(amount) || amount <= 0) {
        throw new Error("Saisissez un montant d'acompte supérieur à zéro.");
      }
      const idempotencyKey = depositRecordingKeyRef.current ?? crypto.randomUUID();
      depositRecordingKeyRef.current = idempotencyKey;
      const result = await recordConfirmedDeposit({
        reservation_draft: draft.id,
        payment_method: "cash",
        amount: amount.toFixed(2),
        notes: "Acompte enregistré depuis le dossier Titan.",
        idempotency_key: idempotencyKey,
      });
      const [updatedDraft, paymentRecords] = await Promise.all([
        getReservationDraft(draft.id),
        getPayments(draft.id),
      ]);
      setDraft(updatedDraft);
      await refreshLifecycle(draft.id);
      setPayments(paymentRecords
        .filter((payment: Payment) =>
          payment.payment_status === "confirmed" || payment.payment_status === "reconciled",
        )
        .map((payment: Payment) => ({
          id: payment.id,
          date: payment.paid_at || payment.created_at,
          method: payment.payment_method,
          amount: Number(payment.amount),
          note: payment.notes || payment.payment_kind,
          reference: payment.external_reference || undefined,
        })));
      depositRecordingKeyRef.current = null;
      setDepositAmount("");
      showToast(
        result.replayed ? "L'acompte déjà enregistré a été repris sans doublon." : "Acompte enregistré et confirmé.",
        "success",
      );
    } catch (err: any) {
      showToast(
        err?.message || "Erreur lors de l'enregistrement de l'acompte.",
        "error",
      );
    } finally {
      setActionLoading(null);
    }
  };

  const handlePaymentRecorded = async () => {
    if (!draft) return;
    try {
      // Auto-regenerate proforma to keep in sync (contracts are bound before payment per DEC-009)
      try {
        const pf = await createReservationDraftDocumentInstance(draft.id, {
          template_key: "titan.proforma.v1",
        });
        await generateReservationDraftDocumentInstance(draft.id, pf.id);
      } catch (pErr) {
        console.warn("Auto titan proforma sync after payment:", pErr);
      }

      const [updatedDraft, paymentRecords, docInstances] = await Promise.all([
        getReservationDraft(draft.id),
        getPayments(draft.id).catch(() => []),
        getReservationDraftDocumentInstances(draft.id).catch(() => []),
      ]);
      setDraft(updatedDraft);
      await refreshLifecycle(draft.id);
      setDocumentInstances(docInstances);
      setPayments(
        paymentRecords
          .filter(
            (payment: Payment) =>
              payment.payment_status === "confirmed" || payment.payment_status === "reconciled",
          )
          .map((payment: Payment) => ({
            id: payment.id,
            date: payment.paid_at || payment.created_at,
            method: payment.payment_method,
            amount: Number(payment.amount),
            note: payment.notes || payment.payment_kind,
            reference: payment.external_reference || undefined,
            receipt_document: payment.receipt_document,
            payment_kind: payment.payment_kind,
          })),
      );
      showToast("Versement enregistré et chaîne documentaire synchronisée avec succès.", "success");
    } catch (err: any) {
      showToast(err?.message || "Erreur lors de l'actualisation du dossier.", "error");
    }
  };

  const handleConfirm = async () => {
    if (!draft) return;
    if (!canSensitiveWrite) {
      showToast("Action non autorisée : la confirmation de réservation est réservée au pôle commercial.", "error");
      return;
    }
    setActionLoading("confirm");
    try {
      const result = await confirmReservationDraft(draft.id);
      setDraft(result.reservation_draft);
      await refreshLifecycle(draft.id);
      if (result.blocked_item_count > 0) {
        showToast(
          `Réservation confirmée avec succès (${result.blocked_item_count} article(s) réservé(s)).`,
          "success",
        );
      } else {
        showToast("Réservation confirmée avec succès.", "success");
      }
    } catch (err: any) {
      showToast(
        err?.message || "Erreur lors de la confirmation.",
        "error",
      );
    } finally {
      setActionLoading(null);
    }
  };

  const handleCloseout = async () => {
    if (!draft || closeoutSummary?.closeout_status === "closed") return;
    setActionLoading("closeout");
    try {
      const summary = await closeReservationDraft(draft.id, `reservation-closeout-${draft.id}`);
      setCloseoutSummary(summary);
      await refreshLifecycle(draft.id);
      showToast(summary.replayed ? "Clôture déjà enregistrée, résumé rechargé." : "Dossier clôturé avec succès.", "success");
    } catch (err: any) {
      showToast(err?.message || "Le dossier n'est pas encore prêt pour la clôture.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleConversionSuccess = (_updatedClient: any, _payment: any) => {
    setShowConversionAssistant(false);
    showToast(
      "Conversion réussie. Redirection vers le dossier confirmé...",
      "success",
    );
    setTimeout(() => {
      onNavigate("reservation-detail", draftId);
    }, 1500);
  };

  const isVersionedSignatureRequired = Boolean(
    contractWorkflow?.has_bound_contract || contractWorkflow?.initial_proposal_enabled,
  );
  useEffect(() => {
    if (!draft?.id) return;
    let active = true;
    void getContractWorkflow("titan", draft.id)
      .then((wf) => { if (active) setContractWorkflow(wf); })
      .catch(() => { if (active) setContractWorkflow(null); });
    return () => { active = false; };
  }, [draft?.id, documentInstances.length, signatureRefreshKey]);

  const generatedTitanContracts = documentInstances
    .filter(
      (documentInstance) =>
        (documentInstance.template_key === "titan.material_contract.v1" ||
          documentInstance.template_key === "titan.material_amendment.v1") &&
        (documentInstance.status === "generated" || documentInstance.status === "issued"),
    )
    .sort((a, b) => new Date(b.created_at || 0).getTime() - new Date(a.created_at || 0).getTime());
  const titanContractInstance =
    generatedTitanContracts[0] ||
    documentInstances.find(
      (documentInstance) =>
        (documentInstance.template_key === "titan.material_contract.v1" ||
          documentInstance.template_key === "titan.material_amendment.v1") &&
        documentInstance.status !== "voided",
    );
  const hasGeneratedTitanContract = generatedTitanContracts.length > 0;
  const isTitanContractExpired = Boolean(
    hasGeneratedTitanContract &&
      generatedTitanContracts[0]?.valid_until &&
      new Date(generatedTitanContracts[0].valid_until).getTime() < Date.now(),
  );
  const contractWarnings = titanContractInstance?.contract_warnings ?? [];

  useEffect(() => {
    if (draft?.public_reference) {
      onResolveRouteHeader?.({
        title: draft.public_reference,
        breadcrumbLabel: draft.public_reference,
      });
    } else if (!loading && error) {
      onResolveRouteHeader?.({
        title: `Dossier ${domain}`,
        breadcrumbLabel: "Indisponible",
      });
    }
  }, [draft?.public_reference, loading, error, domain, onResolveRouteHeader]);

  const handleLifecycleGuideAction = useCallback((action: LifecycleGuideActionKey) => {
    const targetIdMap: Record<LifecycleGuideActionKey, string> = {
      generate_contract: "titan-action-generate-contract",
      renew_contract: "titan-action-generate-contract",
      sign_contract: "titan-action-sign-contract",
      record_deposit: "titan-action-record-deposit",
      confirm_draft: "titan-action-confirm",
    };
    const el = document.getElementById(targetIdMap[action]);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      el.focus({ preventScroll: true });
    }
  }, []);

  const titanAmendments = useMemo(() => getAppliedTitanAmendments(documentInstances), [documentInstances]);
  const hasAppliedContract = hasContractSignature(draft?.status, draft?.contract_signed_at);

  const proformaHistory = useMemo(() => {
    return buildProformaVersionHistory({
      documentInstances,
      isConfirmed: hasAppliedContract,
      confirmedAt: draft?.contract_signed_at,
      requireKnownConfirmationTime: true,
      amendments: titanAmendments,
      publicReference: draft?.public_reference || "",
      defaultReferencePrefix: "PF",
    });
  }, [documentInstances, hasAppliedContract, draft?.contract_signed_at, draft?.public_reference, titanAmendments]);

  const proformaInstance =
    proformaHistory.currentOfficialVersion?.instance ||
    proformaHistory.latestUsableVersion?.instance ||
    documentInstances.find(
      (di) =>
        (di.document_type?.toLowerCase() === "proforma" ||
          di.template_key?.toLowerCase().includes("proforma")) &&
        (di.status === "generated" || di.status === "issued"),
    );

  const handleCreateProformaRevision = async () => {
    if (!draft) return;
    setActionLoading("create-proforma-revision");
    try {
      const isConfirmed = hasAppliedContract;
      const newDoc = await createReservationDraftDocumentInstance(draft.id, {
        template_key: "titan.proforma.v1",
        notes: isConfirmed ? "Brouillon de révision post-confirmation (en attente d'avenant)" : "Révision devis proforma",
      });
      await generateReservationDraftDocumentInstance(draft.id, newDoc.id);
      await generateReservationDraftDocumentInstancePdf(draft.id, newDoc.id);
      const updatedDocs = await getReservationDraftDocumentInstances(draft.id);
      setDocumentInstances(updatedDocs);
      showToast(`Nouvelle révision (v${proformaHistory.totalVersionsCount + 1}) générée avec succès.`, "success");
    } catch (err: any) {
      showToast(err?.message || "Erreur lors de la génération de la nouvelle version du proforma.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const fiscalDocuments = useMemo(() => listFiscalDocuments(documentInstances, "titan", draftId), [documentInstances, draftId]);
  const titanInvoiceInstance = selectFiscalArtifact(fiscalDocuments, "invoice");
  const titanDeliveryNoteInstance = selectFiscalArtifact(fiscalDocuments, "delivery_note");

  const canGenerateInvoice =
    hasAppliedContract && !titanInvoiceInstance;

  const hasIssuedTitanInvoice = Boolean(titanInvoiceInstance && (titanInvoiceInstance.status === "issued" || (titanInvoiceInstance.status === "generated" && titanInvoiceInstance.pdf_generated_at && titanInvoiceInstance.pdf_storage_path)));
  const canGenerateDeliveryNote =
    (draft?.commercial_status ?? draft?.status) === "confirmed" && hasIssuedTitanInvoice && !titanDeliveryNoteInstance;

  const handleGenerateInvoice = async () => {
    if (!draft) return;
    if (remainingAmount > 0) {
      showToast("La facture définitive ne peut être émise tant que le dossier n'est pas intégralement soldé.", "warning");
      return;
    }
    setActionLoading("generate-invoice");
    try {
      let instance = titanInvoiceInstance;
      if (!instance) {
        instance = await createReservationDraftDocumentInstance(draft.id, {
          template_key: "titan.invoice.v1",
          notes: "Facture définitive émise depuis le dossier de réservation",
        });
      }
      if (instance.status === "prepared") {
        await generateReservationDraftDocumentInstance(draft.id, instance.id);
      }
      await generateReservationDraftDocumentInstancePdf(draft.id, instance.id);
      const updatedDocs = await getReservationDraftDocumentInstances(draft.id);
      setDocumentInstances(updatedDocs);
      showToast("Facture définitive générée avec succès.", "success");
      setPreviewModal({
        title: `Facture de location Titan — ${instance.document_reference || instance.id.slice(0, 8)}`,
        documentInstanceId: instance.id,
        templateKey: "titan.invoice.v1",
        type: "facture",
      });
    } catch (err: any) {
      showToast(err?.message || "Erreur lors de la génération de la facture.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleGenerateDeliveryNote = async () => {
    if (!draft) return;
    if (!hasIssuedTitanInvoice || remainingAmount > 0 || (draft.commercial_status ?? draft.status) !== "confirmed") {
      showToast("Le bon de livraison nécessite une réservation confirmée, intégralement soldée et une facture émise.", "warning");
      return;
    }
    setActionLoading("generate-delivery-note");
    try {
      let instance = titanDeliveryNoteInstance;
      if (!instance) {
        instance = await createReservationDraftDocumentInstance(draft.id, {
          template_key: "titan.delivery_note.v1",
          notes: "Bon de livraison / sortie émis depuis le dossier de réservation",
        });
      }
      if (instance.status === "prepared") {
        await generateReservationDraftDocumentInstance(draft.id, instance.id);
      }
      await generateReservationDraftDocumentInstancePdf(draft.id, instance.id);
      const updatedDocs = await getReservationDraftDocumentInstances(draft.id);
      setDocumentInstances(updatedDocs);
      showToast("Bon de livraison généré avec succès.", "success");
      setPreviewModal({
        title: `Bon de livraison / Sortie Titan — ${instance.document_reference || instance.id.slice(0, 8)}`,
        documentInstanceId: instance.id,
        templateKey: "titan.delivery_note.v1",
        type: "bon_livraison",
      });
    } catch (err: any) {
      showToast(err?.message || "Erreur lors de la génération du bon de livraison.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const titanReturnNoteInstance = useMemo(() => {
    return documentInstances.find(
      (di) =>
        (di.template_key === "shared.return_note.v1" || di.document_type === "return_note" || di.document_type === "bon_retour") &&
        di.status !== "voided",
    );
  }, [documentInstances]);

  const titanBreakageInvoiceInstance = useMemo(() => {
    return documentInstances.find(
      (di) =>
        (di.template_key === "titan.breakage_repair_invoice.v1" || di.document_type === "breakage_repair_invoice" || di.document_type === "facture_casse") &&
        di.status !== "voided",
    );
  }, [documentInstances]);

  const titanRefundReceiptInstance = useMemo(() => {
    return documentInstances.find(
      (di) =>
        (di.template_key === "shared.payment_refund_receipt.v1" || di.document_type === "payment_refund_receipt" || di.document_type === "recu_remboursement") &&
        di.status !== "voided",
    );
  }, [documentInstances]);

  const currentReturnOp = useMemo(() => {
    return returnOperations.find(
      (r) =>
        (draft && r.reservation_draft === draft.id) ||
        r.reservation_draft === draftId,
    );
  }, [returnOperations, draft, draftId]);

  const currentSettlement = useMemo(() => {
    if (!currentReturnOp) return undefined;
    return damageSettlements.find((s) => s.return_operation === currentReturnOp.id);
  }, [damageSettlements, currentReturnOp]);

  const currentExecution = useMemo(() => {
    if (!currentSettlement) return undefined;
    return damageSettlementExecutions.find((e) => e.settlement === currentSettlement.id);
  }, [damageSettlementExecutions, currentSettlement]);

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

  const refundReceiptDocId =
    currentExecution?.refund_obligation?.receipt_document_id ||
    payments.find((p) => p.payment_kind === "refund")?.receipt_document?.id ||
    titanRefundReceiptInstance?.id ||
    null;

  const handleCreateReturn = async () => {
    if (!draft) return;
    setBusyOp("create-return");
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
        reservation_draft: draft.id,
        notes: `Retour matériel réservation Titan ${draft.public_reference || draft.id}`,
        lines: payloadLines,
      });
      setReturnOperations((prev) => [op, ...prev]);
      showToast("Opération de retour enregistrée avec succès.", "success");
    } catch (err: any) {
      showToast(err?.message || "Impossible d'enregistrer l'opération de retour.", "error");
    } finally {
      setBusyOp(null);
    }
  };

  const handleValidateReturn = async () => {
    if (!currentReturnOp) return;
    setBusyOp("validate-return");
    try {
      const updated = await validateReturnOperation(currentReturnOp.id);
      setReturnOperations((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      showToast("Opération de retour validée avec succès.", "success");
      void load();
    } catch (err: any) {
      showToast(err?.message || "Impossible de valider l'opération de retour.", "error");
    } finally {
      setBusyOp(null);
    }
  };

  const handleCreateSettlement = async () => {
    if (!currentReturnOp) return;
    setBusyOp("create-settlement");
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
          : `Règlement suite au retour de la réservation Titan ${draft?.public_reference || draft?.id || ""}`,
        lines: linesToSettle,
      });
      setDamageSettlements((prev) => [newSettlement, ...prev]);
      showToast("Règlement de casse enregistré.", "success");
      void load();
    } catch (err: any) {
      showToast(err?.message || "Impossible de créer le règlement.", "error");
    } finally {
      setBusyOp(null);
    }
  };

  const handleValidateSettlement = async () => {
    if (!currentSettlement) return;
    setBusyOp("validate-settlement");
    try {
      const updated = await validateDamageLossSettlement(currentSettlement.id);
      setDamageSettlements((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
      showToast("Règlement de casse validé avec succès.", "success");
      void load();
    } catch (err: any) {
      showToast(err?.message || "Impossible de valider le règlement.", "error");
    } finally {
      setBusyOp(null);
    }
  };

  const handleGenerateReturnNote = async () => {
    if (!draft) return;
    setActionLoading("generate-return-note");
    try {
      const inst = await createReservationDraftDocumentInstance(draft.id, {
        template_key: "shared.return_note.v1",
        notes: "Bon de retour / restitution",
      });
      await generateReservationDraftDocumentInstance(draft.id, inst.id);
      const docs = await getReservationDraftDocumentInstances(draft.id);
      setDocumentInstances(docs);
      showToast("Bon de retour émis avec succès.", "success");
    } catch (err: any) {
      showToast(err?.message || "Erreur lors de l'émission du bon de retour.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleGenerateBreakageInvoice = async () => {
    if (!draft) return;
    setActionLoading("generate-breakage-invoice");
    try {
      const inst = await createReservationDraftDocumentInstance(draft.id, {
        template_key: "titan.breakage_repair_invoice.v1",
        notes: "Facture de casse et dégradation matériel",
      });
      await generateReservationDraftDocumentInstance(draft.id, inst.id);
      const docs = await getReservationDraftDocumentInstances(draft.id);
      setDocumentInstances(docs);
      showToast("Facture de casse émise avec succès.", "success");
    } catch (err: any) {
      showToast(err?.message || "Erreur lors de l'émission de la facture de casse.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleGenerateRefundReceipt = async () => {
    if (!draft) return;
    setActionLoading("generate-refund-receipt");
    try {
      const inst = await createReservationDraftDocumentInstance(draft.id, {
        template_key: "shared.payment_refund_receipt.v1",
        notes: "Reçu de remboursement de caution",
      });
      await generateReservationDraftDocumentInstance(draft.id, inst.id);
      const docs = await getReservationDraftDocumentInstances(draft.id);
      setDocumentInstances(docs);
      showToast("Reçu de remboursement émis avec succès.", "success");
    } catch (err: any) {
      showToast(err?.message || "Erreur lors de l'émission du reçu de remboursement.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const previewArtifact = previewDoc
    ? documentInstances.find((documentInstance) => {
        if (!['prepared', 'generated', 'issued'].includes(documentInstance.status)) return false;
        if (previewDoc === "annexes") {
          return documentInstance.template_key === "titan.material_contract.v1";
        }
        return (
          documentInstance.document_type.toLowerCase() === previewDoc ||
          documentInstance.template_key.toLowerCase().includes(previewDoc)
        );
      })
    : undefined;

  const handleGenerateProforma = async () => {
    if (!draftId) return;
    setActionLoading("generate-proforma");
    try {
      // Determine template key based on scope
      const templateKey =
        domain?.toLowerCase() === "titan" || Boolean(draft?.start_at)
          ? "titan.proforma.v1"
          : "hahitantsoa.proforma.v1";
      const instance = await createReservationDraftDocumentInstance(draftId, {
        template_key: templateKey,
      });
      await generateReservationDraftDocumentInstance(draftId, instance.id);
      // Refresh document list
      const docs = await getReservationDraftDocumentInstances(draftId);
      setDocumentInstances(docs);
      showToast("Proforma généré avec succès.", "success");
    } catch (err: any) {
      showToast(err?.message || "Erreur lors de la génération du proforma.", "error");
    } finally {
      setActionLoading(null);
    }
  };

  const handleConvertToContract = async () => {
    if (!proformaInstance || !draft) return;
    setActionLoading("convert-contract");
    try {
      const outcome = await generateInitialContractRespectingWorkflow({
        scope: "titan",
        dossierId: draft.id,
        documents: documentInstances,
        preferredProformaId: proformaInstance.id,
        legacyGenerate: () => convertProformaToContract(proformaInstance.id),
      });
      if (outcome.mode === "versioned") {
        const updatedDocs = await getReservationDraftDocumentInstances(draft.id);
        setDocumentInstances(updatedDocs);
        setSignatureRefreshKey((value) => value + 1);
        await refreshLifecycle(draft.id);
        showToast("Contrat officiel Titan généré et prêt pour signature (TitanSign ou scan papier).", "success");
      } else {
        const result = outcome.document;
        setDocumentInstances((prev) => [
          ...prev.filter((di) => di.id !== result.id),
          result,
        ]);
        showToast("Proforma converti en contrat avec succès.", "success");
      }
    } catch (err: any) {
      showToast(
        err?.message || "Erreur lors de la conversion en contrat.",
        "error",
      );
    } finally {
      setActionLoading(null);
    }
  };

  const handleVoidProforma = async () => {
    if (!proformaInstance) return;
    const reason = window.prompt("Raison de l'annulation du proforma (optionnel) :");
    if (reason === null) return; // User cancelled the prompt
    setActionLoading("void-proforma");
    try {
      const result = await voidProforma(proformaInstance.id, reason);
      setDocumentInstances((prev) =>
        prev.map((di) => (di.id === result.id ? result : di)),
      );
      showToast("Proforma annulé avec succès.", "success");
    } catch (err: any) {
      showToast(
        err?.message || "Erreur lors de l'annulation du proforma.",
        "error",
      );
    } finally {
      setActionLoading(null);
    }
  };

  /* ── derived data ─────────────────────────────────────────────── */
  const displayName =
    draft?.customer_display_name || customer?.display_name || "Client";

  const docClient = {
    name: displayName,
    type: customer?.party_type === "company" ? "Entreprise" : "Particulier",
    party_type: customer?.party_type || "individual",
    address: customer?.address || "",
    email: customer?.email || "",
    phone: customer?.phone || "",
    civilite: customer?.civilite || "",
    birthDate: customer?.birth_date || "",
    birthPlace: customer?.birth_place || "",
    idType: customer?.id_type || "Carte d’Identité Nationale",
    idNumber: customer?.id_number || "",
    idIssueDate: customer?.id_issue_date || "",
    idIssuePlace: customer?.id_issue_place || "",
    idDuplicataDate: customer?.id_duplicata_date || "",
    idDuplicataPlace: customer?.id_duplicata_place || "",
    nif: customer?.nif || "",
    stat: customer?.stat || "",
    rcs: customer?.rcs || "",
    repFirstName: customer?.representative_name || "",
    repRole: customer?.representative_role || "Gérant(e)",
  };

  const subtotalAmount = safeNumber(draft?.subtotal_amount);
  const deliveryFeeAmount = safeNumber(draft?.delivery_fee);
  const discountAmount = safeNumber(draft?.discount_amount);
  const commercialSubTotal = subtotalAmount + deliveryFeeAmount;
  const materialsTotal = (draft?.lines || []).reduce(
    (sum, l) => sum + safeNumber(l.unit_rental_price) * safeNumber(l.quantity, 1),
    0,
  );
  const calculatedTotal = subtotalAmount + deliveryFeeAmount - discountAmount;
  const safeAmount =
    safeNumber(draft?.total_amount) ||
    (calculatedTotal > 0 ? calculatedTotal : 0) ||
    (materialsTotal > 0 ? materialsTotal : 0);

  // Exact Article 5 deposit calculation: 25% of total amount
  const requiredDepositAmount =
    safeNumber(draft?.required_deposit_amount) || Math.round(safeAmount * 0.25);

  // Exact Article 7 caution (escrow): 100 000 Ar for < 200 000 Ar, else 50%
  const cautionAmount = calculateTitanCautionAmount(
    safeAmount,
    safeNumber((draft as any)?.caution_amount) || null
  );

  const cautionPaidAmount = payments
    .filter((p) => p.payment_kind === "caution")
    .reduce((sum, p) => sum + p.amount, 0);

  const cautionReceiptPayment = payments.find((p) => p.payment_kind === "caution");

  const refundableCautionBalance = useMemo(() => {
    if (currentSettlement) {
      return Number(currentSettlement.refund_due || 0);
    }
    const baseCaution = cautionPaidAmount > 0 ? cautionPaidAmount : cautionAmount;
    return Math.max(baseCaution - totalDamageCost, 0);
  }, [currentSettlement, cautionPaidAmount, cautionAmount, totalDamageCost]);

  // Total paid for rent only (excluding caution!)
  const paidAmount = payments
    .filter((p) => ["deposit", "date_reservation", "balance", "night_security"].includes(p.payment_kind ?? ""))
    .reduce((total, payment) => total + payment.amount, 0);

  const confirmedDepositAmount =
    payments
      .filter((p) => p.payment_kind === "deposit")
      .reduce((sum, p) => sum + p.amount, 0) || Math.min(paidAmount, requiredDepositAmount);

  const depositShortfall = Math.max(0, requiredDepositAmount - confirmedDepositAmount);
  const remainingAmount = Math.max(0, safeAmount - paidAmount);
  const invoiceBlockReason = remainingAmount > 0
    ? "Paiement intégral requis"
    : (draft?.commercial_status ?? draft?.status) !== "confirmed" ? "Réservation confirmée requise" : null;
  const deliveryBlockReason = invoiceBlockReason ?? (hasIssuedTitanInvoice ? null : "Facture émise requise");
  const hasIssuedTitanDeliveryNote = Boolean(titanDeliveryNoteInstance && (
    titanDeliveryNoteInstance.status === "issued" ||
    (titanDeliveryNoteInstance.status === "generated" && titanDeliveryNoteInstance.pdf_generated_at && titanDeliveryNoteInstance.pdf_storage_path)
  ));


  const materials =
    draft?.lines
      ?.filter(
        (l) =>
          l.inventory_item_kind === "article" ||
          l.inventory_item_kind === "material" ||
          l.inventory_item_kind === "material_pack",
      )
      .map((l) => ({
        id: `${draft.id}-${l.inventory_item_name}`,
        name: l.inventory_item_name,
        designation: l.inventory_item_name,
        quantity: safeNumber(l.quantity, 1),
        price: safeNumber(l.unit_rental_price),
      })) || [];

  const services: never[] = [];

  const isProspectProforma = customer?.lifecycle_status === "prospect";

  const reservationDate = draft?.start_at || "";
  const eventDate = draft?.end_at || "";
  const publicRef = draft?.public_reference || draftId;
  const draftStatus = draft?.status || "draft";

  const [depositAmount, setDepositAmount] = useState("");

  const isUnpaidInvoicePreview =
    (Boolean(previewModal) || Boolean(previewDoc)) &&
    (previewModal?.type === "facture" || previewDoc === "facture" || previewModal?.templateKey === "titan.invoice.v1" || previewModal?.templateKey === "hahitantsoa.invoice.v1") &&
    remainingAmount > 0;

  /* ── loading / error states ───────────────────────────────────── */
  if (loading) {
    return (
      <div className="page active space-y-6 max-w-5xl mx-auto flex items-center justify-center min-h-[60vh]">
        <div className="text-center">
          <i className="fa-solid fa-spinner fa-spin-pulse text-3xl text-indigo-500 mb-4 block"></i>
          <p className="text-slate-500 font-medium">
            Chargement de la réservation…
          </p>
        </div>
      </div>
    );
  }

  if (error || !draft) {
    return (
      <div className="page active space-y-6 max-w-5xl mx-auto flex items-center justify-center min-h-[60vh]">
        <div className="text-center bg-white rounded-2xl border border-slate-100 p-10 shadow-sm">
          <i className="fa-solid fa-circle-exclamation text-4xl text-red-400 mb-4 block"></i>
          <h2 className="text-xl font-bold text-slate-800 mb-2">
            Erreur de chargement
          </h2>
          <p className="text-slate-500 mb-6">
            {error || "Réservation introuvable."}
          </p>
          <button
            onClick={() => (onBack ? onBack() : onNavigate("dashboard"))}
            className="px-4 py-2 bg-indigo-600 text-white rounded-lg text-sm font-medium hover:bg-indigo-700"
          >
            Retour
          </button>
        </div>
      </div>
    );
  }

  /* ── prospect proforma view ───────────────────────────────────── */
  if (isProspectProforma) {
    return (
      <div className="page active space-y-6 max-w-5xl mx-auto">
        <div className="mb-6 flex items-center justify-between">
          <div>
            <button
              onClick={() =>
                onBack ? onBack() : onNavigate("dashboard")
              }
              className="text-slate-500 hover:text-indigo-600 mb-2 flex items-center gap-2 text-sm font-medium"
              aria-label="Retour"
            >
              <i className="fa-solid fa-arrow-left"></i>
              {returnContext?.from === "customer"
                ? `Retour à la fiche ${displayName}`
                : "Retour"}
            </button>
            <h2 className="text-2xl font-bold text-slate-800">
              Proforma prospect — {publicRef}
            </h2>
            <div className="flex items-center gap-3 mt-2">
              <span className="bg-amber-100 text-amber-700 px-3 py-1 rounded-full text-xs font-bold uppercase tracking-wide">
                Prospect non confirmé
              </span>
            </div>
          </div>
        </div>

        <div className="bg-white rounded-2xl border border-slate-100 p-8 shadow-sm">
          <div className="mb-8">
            <h3 className="text-lg font-bold text-slate-800 mb-2">
              Résumé de la demande
            </h3>
            <p className="text-slate-600 mb-1">
              <span className="font-medium text-slate-700">
                Client / Prospect :
              </span>{" "}
              {displayName}
            </p>
            <p className="text-slate-600 mb-1">
              <span className="font-medium text-slate-700">
                Référence :
              </span>{" "}
              {publicRef}
            </p>
            <p className="text-slate-600 mb-4">
              <span className="font-medium text-slate-700">
                Date prévue :
              </span>{" "}
              {formatDateFr(reservationDate)}
            </p>
            <p className="text-slate-500 italic text-sm">
              Cette proforma ne crée aucun paiement, contrat, facture ou
              réservation confirmée.
            <button
              onClick={handleGenerateProforma}
              disabled={actionLoading === "generate-proforma"}
              className="mt-4 px-6 py-3 bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white rounded-lg text-sm font-bold shadow-sm transition-colors"
            >
              {actionLoading === "generate-proforma" ? (
                <><i className="fa-solid fa-spinner fa-spin mr-2"></i>Génération...</>
              ) : (
                <><i className="fa-solid fa-file-invoice mr-2"></i>Générer le proforma</>
              )}
            </button>
            </p>
          </div>

          <div className="bg-blue-50 border border-blue-200 rounded-xl p-6 mt-8 flex flex-col md:flex-row items-center justify-between gap-6">
            <div>
              <h3 className="text-md font-bold text-blue-800 mb-1">
                Prochaine étape commerciale
              </h3>
              <p className="text-sm text-blue-700">
                Disponible après paiement/acompte et complétion des
                informations légales (CIN, NIF/STAT, etc.).
              </p>
            </div>
            <div className="flex gap-4">
              {customer && (
                <button
                  onClick={() => onNavigate("customer", customer.id)}
                  className="px-4 py-2 bg-white text-slate-700 border border-slate-300 rounded-lg text-sm font-medium hover:bg-slate-50 shadow-sm transition-colors whitespace-nowrap"
                >
                  Retour à la fiche prospect
                </button>
              )}
              <button
                onClick={() => setShowConversionAssistant(true)}
                className="px-4 py-2 bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg text-sm font-medium whitespace-nowrap shadow-sm transition-colors"
              >
                <i className="fa-solid fa-check-circle mr-2"></i>{" "}
                Confirmer avec acompte
              </button>
            </div>
          </div>
        </div>

        {showConversionAssistant && customer && (
          <ProspectConversionAssistant
            client={customer as any}
            proformaAmount={0}
            onCancel={() => setShowConversionAssistant(false)}
            onSuccess={handleConversionSuccess}
          />
        )}
      </div>
    );
  }

  /* ── main reservation detail view ─────────────────────────────── */
  return (
    <div className="page active space-y-6 max-w-7xl mx-auto">
      <div className="mb-6 flex items-center justify-between">
        <div>
          <button
            onClick={() => (onBack ? onBack() : onNavigate("dashboard"))}
            className="text-slate-500 hover:text-indigo-600 mb-2 flex items-center gap-2 text-sm font-medium"
            aria-label="Retour"
          >
            <i className="fa-solid fa-arrow-left"></i>
            {returnContext?.from === "customer"
              ? `Retour à la fiche ${displayName}`
              : returnContext?.from === "reservations"
                ? "Retour à toutes les réservations"
                : returnContext?.from === "titan"
                  ? "Retour aux réservations Titan"
                  : returnContext?.from === "hahitantsoa"
                    ? "Retour aux réservations Hahitantsoa"
                    : "Retour au tableau de bord"}
          </button>
          <div className="flex items-center gap-3">
            <h2 className="text-2xl font-bold text-slate-800">
              Réservation {publicRef}
            </h2>
            <button
              type="button"
              onClick={() => {
                setEditRefInput(draft?.public_reference || "");
                setEditRefError(null);
                setShowEditRefModal(true);
              }}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 bg-slate-100 dark:bg-slate-800 hover:bg-indigo-50 hover:text-indigo-600 transition border border-slate-200 dark:border-slate-700"
              title="Modifier le numéro de dossier / proforma"
            >
              <i className="fa-solid fa-pen-to-square"></i>
              Modifier la référence
            </button>
          </div>
          <p className="text-sm text-slate-500">
            État d'avancement, ressources, documents, paiements et actions
            sensibles.
          </p>
        </div>
      </div>

      {draft && <ProformaRequestButton key={draft.id} domain="titan" draftId={draft.id} requestedAt={draft.proforma_requested_at} eligible={(draft.commercial_status ?? draft.status) === "draft"} onRegistered={(updated) => setDraft((current) => current?.id === updated.id ? { ...current, proforma_requested_at: updated.proforma_requested_at, commercial_status: updated.commercial_status } : current)} />}

      {/* ── status badge & author metadata ────────────────────────── */}
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <div className="flex items-center gap-3">
          <span
            className={`px-3 py-1 rounded-full text-xs font-bold uppercase tracking-wide ${
              draftStatus === "confirmed"
                ? "bg-emerald-100 text-emerald-700"
                : draftStatus === "cancelled"
                  ? "bg-red-100 text-red-700"
                  : "bg-amber-100 text-amber-700"
            }`}
          >
            {draftStatus === "confirmed"
              ? "Confirmée"
              : draftStatus === "cancelled"
                ? "Annulée"
                : "Brouillon"}
          </span>
          {draft.contract_signed_at && (
            <span className="text-xs text-emerald-600 font-medium">
              <i className="fa-solid fa-check-circle mr-1"></i> Contrat signé
            </span>
          )}
          {draft.required_deposit_received_at && (
            <span className="text-xs text-emerald-600 font-medium">
              <i className="fa-solid fa-check-circle mr-1"></i> Acompte reçu
            </span>
          )}
        </div>

        {(draft.created_at || draft.created_by_display_name || draft.created_by_username) && (
          <div
            data-testid="reservation-author-metadata"
            className="flex flex-wrap items-center gap-3 text-xs text-slate-500 bg-slate-50 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 rounded-xl px-3.5 py-1.5"
          >
            <span className="inline-flex items-center gap-1.5 font-medium text-slate-700 dark:text-slate-200">
              <i className="fa-regular fa-calendar-plus text-indigo-500"></i>
              Créée le {formatDateTimeFr(draft.created_at)}
            </span>
            {(draft.created_by_display_name || draft.created_by_username) && (
              <span className="inline-flex items-center gap-1.5 font-medium text-slate-700 dark:text-slate-200">
                <i className="fa-solid fa-user-pen text-indigo-500"></i>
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

      {/* ── Unconfirmed Reservation Highlight & Confirmation Studio Banner ── */}
      {draftStatus !== "confirmed" && (
        <div
          data-testid="titan-unconfirmed-highlight-banner"
          className="rounded-3xl border-2 border-amber-300 dark:border-amber-700 bg-gradient-to-r from-amber-50 via-orange-50/70 to-amber-50 dark:from-amber-950/40 dark:via-orange-950/30 dark:to-amber-950/40 p-6 shadow-md space-y-4 mb-6 animate-in fade-in duration-200"
        >
          <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
            <div className="flex items-start gap-4">
              <div className="w-12 h-12 rounded-2xl bg-gradient-to-br from-amber-500 to-amber-600 text-white flex items-center justify-center text-xl shadow-md shrink-0">
                <i className="fa-solid fa-clock-rotate-left"></i>
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <span className="px-3 py-0.5 rounded-full text-[10px] font-black uppercase tracking-wider bg-amber-200 dark:bg-amber-900 text-amber-900 dark:text-amber-100 border border-amber-300 dark:border-amber-700 shadow-2xs">
                    Réservation Matériel non confirmée · Devis
                  </span>
                </div>
                <h2 className="text-lg font-black text-amber-950 dark:text-amber-100 mt-1">
                  En attente de l'acompte de confirmation (25%)
                </h2>
                <p className="text-xs text-amber-800 dark:text-amber-200 mt-0.5 leading-relaxed max-w-3xl">
                  Ce dossier reste un devis. La réservation Titan devient <strong>définitivement confirmée</strong> dès l'encaissement de l'acompte de <strong>25% du total</strong> ({formatMoney(requiredDepositAmount)}) conformément à l'Article 5 du Contrat Titan.
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {canWriteFinancials && (
                <button
                  id="titan-action-record-deposit"
                  type="button"
                  disabled={!draft.contract_signed_at || isTitanContractExpired}
                  title={
                    !draft.contract_signed_at
                      ? "Le contrat officiel doit être signé avant d'enregistrer un acompte."
                      : isTitanContractExpired
                      ? "Le contrat a expiré. Générez une nouvelle révision avant paiement."
                      : undefined
                  }
                  onClick={() => {
                    setPaymentModalInitialKind("deposit");
                    setShowPaymentModal(true);
                  }}
                  className="flex items-center gap-2 rounded-xl bg-amber-600 px-4 py-2.5 font-bold text-white shadow-sm hover:bg-amber-700 text-xs transition-all cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <i className="fa-solid fa-money-bill-transfer" aria-hidden="true"></i>
                  {requiredDepositAmount > 0 && confirmedDepositAmount >= requiredDepositAmount
                    ? "Encaisser un versement"
                    : requiredDepositAmount > 0
                    ? `Encaisser l'acompte (25% = ${formatMoney(depositShortfall > 0 ? depositShortfall : requiredDepositAmount)})`
                    : "Encaisser l'acompte"}
                </button>
              )}
            </div>
          </div>

          {/* Metrics */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 pt-3 border-t border-amber-200/70 dark:border-amber-800/70">
            <div className="rounded-2xl bg-white/90 dark:bg-slate-900/70 p-3.5 border border-amber-200 dark:border-amber-800 shadow-2xs">
              <span className="text-[10px] font-bold text-slate-500 uppercase block">Acompte Requis (25% TTC)</span>
              <span className="text-base font-black text-amber-950 dark:text-amber-100">{formatMoney(requiredDepositAmount)}</span>
              <span className="text-[10px] text-slate-400 block mt-0.5">Article 5 du Contrat Titan</span>
            </div>
            <div className="rounded-2xl bg-white/90 dark:bg-slate-900/70 p-3.5 border border-amber-200 dark:border-amber-800 shadow-2xs">
              <span className="text-[10px] font-bold text-slate-500 uppercase block">Acompte Réglé à ce jour</span>
              <span className="text-base font-black text-emerald-700 dark:text-emerald-300">{formatMoney(confirmedDepositAmount)}</span>
              <span className="text-[10px] text-emerald-600 block mt-0.5">
                {requiredDepositAmount > 0 ? `${Math.min(100, Math.round((confirmedDepositAmount / requiredDepositAmount) * 100))}% de l'acompte couvert` : "Montant requis non déterminé"}
              </span>
            </div>
            <div className="rounded-2xl bg-white/90 dark:bg-slate-900/70 p-3.5 border border-amber-200 dark:border-amber-800 shadow-2xs">
              <span className="text-[10px] font-bold text-slate-500 uppercase block">Manquant pour Confirmer</span>
              <span className={`text-base font-black ${requiredDepositAmount <= 0 ? "text-slate-600 dark:text-slate-300" : depositShortfall > 0 ? "text-rose-600 dark:text-rose-400" : "text-emerald-600 dark:text-emerald-400"}`}>
                {requiredDepositAmount <= 0 ? "Montant non déterminé" : depositShortfall > 0 ? formatMoney(depositShortfall) : "Seuil atteint (100%)"}
              </span>
              <span className="text-[10px] text-slate-400 block mt-0.5">{requiredDepositAmount <= 0 ? "Ajoutez des articles chiffrés" : depositShortfall > 0 ? "Reste à encaisser" : "Prêt pour confirmation"}</span>
            </div>
            <div className="rounded-2xl bg-white/90 dark:bg-slate-900/70 p-3.5 border border-amber-200 dark:border-amber-800 shadow-2xs">
              <span className="text-[10px] font-bold text-slate-500 uppercase block">Caution Séquestre (Article 7)</span>
              <span className="text-base font-black text-slate-800 dark:text-slate-100">{formatMoney(cautionAmount)}</span>
              <span className="text-[10px] text-amber-700 dark:text-amber-300 block mt-0.5">
                {cautionAmount <= 0 ? "Non déterminée" : cautionPaidAmount >= cautionAmount ? "✓ Séquestrée" : "Exigible à J-5 (hors devis)"}
              </span>
            </div>
          </div>

          {/* Pre-requisites & Actions */}
          <div className="flex flex-wrap items-center justify-between gap-3 pt-3 border-t border-amber-200/70 dark:border-amber-800/70 text-xs">
            <div className="flex flex-wrap items-center gap-4">
              <span className={`flex items-center gap-1.5 font-bold ${hasGeneratedTitanContract ? (isTitanContractExpired ? "text-rose-700 dark:text-rose-300" : "text-emerald-800 dark:text-emerald-200") : "text-slate-600"}`}>
                <i className={`fa-solid ${hasGeneratedTitanContract ? (isTitanContractExpired ? "fa-circle-xmark text-rose-500" : "fa-circle-check text-emerald-600") : "fa-circle-xmark text-slate-500"}`} aria-hidden="true"></i>
                1. Contrat officiel ({hasGeneratedTitanContract ? (isTitanContractExpired ? "Expiré" : "Généré") : "Non généré"})
              </span>
              <span className={`flex items-center gap-1.5 font-bold ${draft.contract_signed_at ? "text-emerald-800 dark:text-emerald-200" : "text-slate-600"}`}>
                <i className={`fa-solid ${draft.contract_signed_at ? "fa-circle-check text-emerald-600" : "fa-circle-xmark text-slate-500"}`} aria-hidden="true"></i>
                2. Contrat signé ({draft.contract_signed_at ? "Signé" : "En attente"})
              </span>
              <span className={`flex items-center gap-1.5 font-bold ${requiredDepositAmount > 0 && confirmedDepositAmount >= requiredDepositAmount ? "text-emerald-800 dark:text-emerald-200" : "text-amber-900 dark:text-amber-100"}`}>
                <i className={`fa-solid ${requiredDepositAmount > 0 && confirmedDepositAmount >= requiredDepositAmount ? "fa-circle-check text-emerald-600" : "fa-circle-xmark text-amber-500"}`} aria-hidden="true"></i>
                3. Acompte de 25% ({requiredDepositAmount <= 0 ? "Non déterminé" : confirmedDepositAmount >= requiredDepositAmount ? "Reçu" : "En attente"})
              </span>
            </div>

            <div className="flex items-center gap-2">
              {(!hasGeneratedTitanContract || isTitanContractExpired) && !draft.contract_signed_at && canSensitiveWrite && (
                <button
                  id="titan-action-generate-contract"
                  type="button"
                  disabled={actionLoading === "generate-contract"}
                  onClick={() => void handleGenerateTitanContract()}
                  className={`px-3 py-1.5 rounded-xl text-white font-bold disabled:opacity-50 transition shadow-2xs cursor-pointer ${
                    isTitanContractExpired ? "bg-rose-600 hover:bg-rose-700" : "bg-indigo-600 hover:bg-indigo-700"
                  }`}
                >
                  <i className={`fa-solid ${isTitanContractExpired ? "fa-rotate" : "fa-file-contract"} mr-1.5`} aria-hidden="true"></i>
                  {isTitanContractExpired ? "Renouveler le contrat" : "Générer le contrat"}
                </button>
              )}
              {hasGeneratedTitanContract && !isTitanContractExpired && !draft.contract_signed_at && canSensitiveWrite && !isVersionedSignatureRequired && (
                <button
                  id="titan-action-sign-contract"
                  type="button"
                  disabled={actionLoading === "contract"}
                  onClick={handleContractSigned}
                  className="px-3 py-1.5 rounded-xl bg-teal-600 text-white font-bold hover:bg-teal-700 disabled:opacity-50 transition shadow-2xs cursor-pointer"
                >
                  <i className="fa-solid fa-signature mr-1.5" aria-hidden="true"></i> Marquer contrat signé
                </button>
              )}
              {hasGeneratedTitanContract && !isTitanContractExpired && !draft.contract_signed_at && canSensitiveWrite && isVersionedSignatureRequired && (
                <button
                  id="titan-action-sign-contract"
                  type="button"
                  onClick={() => setActiveTab("contrat")}
                  className="px-3 py-1.5 rounded-xl bg-teal-50 border border-teal-200 text-teal-800 font-bold hover:bg-teal-100 transition shadow-2xs cursor-pointer"
                >
                  <i className="fa-solid fa-signature mr-1.5" aria-hidden="true"></i> Signer via TitanSign / scan papier
                </button>
              )}
              {draft.contract_signed_at && draft.required_deposit_received_at && canSensitiveWrite && (
                <button
                  id="titan-action-confirm"
                  type="button"
                  disabled={actionLoading === "confirm"}
                  onClick={handleConfirm}
                  className="px-3.5 py-1.5 rounded-xl bg-emerald-600 text-white font-bold hover:bg-emerald-700 disabled:opacity-50 transition shadow-xs cursor-pointer"
                >
                  <i className="fa-solid fa-check-double mr-1.5" aria-hidden="true"></i> Confirmer la réservation
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ── Waitlist / Conflict Notice Banner ─────────────────────────── */}
      {draft.notes?.includes("[LISTE D'ATTENTE]") && (
        <div className="rounded-2xl border-2 border-amber-300 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/40 p-5 shadow-sm mb-6">
          <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
            <div className="flex items-start gap-3.5">
              <div className="w-10 h-10 rounded-2xl bg-amber-500 text-white flex items-center justify-center text-lg shadow-md shrink-0">
                <i className="fa-regular fa-clock"></i>
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <span className="px-2.5 py-0.5 rounded-full text-[10px] font-black uppercase tracking-wider bg-amber-200 dark:bg-amber-900 text-amber-900 dark:text-amber-100">
                    Dossier en liste d'attente
                  </span>
                </div>
                <h3 className="text-sm font-black text-amber-950 dark:text-amber-100 mt-1">
                  Réservation mise en attente d'arbitrage de date ou de matériel
                </h3>
                <p className="text-xs text-amber-800 dark:text-amber-200 mt-0.5">
                  {draft.notes}
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => {
                  setConflictModalTarget(toConflictTarget(draft));
                  setConflictModalTab("reschedule");
                  setShowConflictModal(true);
                }}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-bold bg-amber-600 hover:bg-amber-700 text-white shadow-sm transition cursor-pointer"
              >
                <i className="fa-solid fa-arrows-rotate"></i>
                Reprogrammer / Relocaliser
              </button>
              <button
                type="button"
                onClick={() => {
                  setConflictModalTarget(toConflictTarget(draft));
                  setConflictModalTab("cancel");
                  setShowConflictModal(true);
                }}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-bold bg-white dark:bg-slate-800 hover:bg-rose-50 border border-rose-200 dark:border-rose-900 text-rose-700 dark:text-rose-300 shadow-2xs transition cursor-pointer"
              >
                <i className="fa-solid fa-trash-can text-rose-500"></i>
                Annuler le devis
              </button>
            </div>
          </div>
        </div>
      )}

      {(lifecycleSummary || (!canSensitiveWrite && draft)) && (
        <LifecycleTimeline
          summary={lifecycleSummary}
          guidance={(() => {
            const summaryBusinessBlockers = (lifecycleSummary?.blockers ?? []).filter(
              (b) =>
                b !== "confirmation_required" &&
                b !== "contract_signature_required" &&
                b !== "deposit_required" &&
                b !== "permission_denied",
            );
            const isWaitlisted = Boolean(draft.notes?.includes("[LISTE D'ATTENTE]"));
            const hasNoLines = (draft.lines?.length ?? 0) === 0;
            const titanConfirmationBlockers: string[] = [
              ...(hasNoLines ? ["draft_without_lines"] : []),
              ...(isWaitlisted ? ["waitlist_hold"] : []),
              ...summaryBusinessBlockers,
            ];
            const confirmationState =
              titanConfirmationBlockers.length > 0 ? ("blocked" as const) : ("unknown" as const);
            const confirmationBlockerDetail = hasNoLines
              ? "Aucun article n’est rattaché à cette réservation."
              : isWaitlisted
                ? "Ce dossier est placé en liste d’attente d’arbitrage de date ou de matériel."
                : null;
            return {
              hasGeneratedContract: hasGeneratedTitanContract,
              isContractExpired: isTitanContractExpired,
              contractSigned: Boolean(draft.contract_signed_at),
              depositReceived: Boolean(draft.required_deposit_received_at),
              confirmationState,
              confirmationBlockers: titanConfirmationBlockers,
              confirmationBlockerDetail,
              draftStatus: draft.status,
              canSensitiveWrite,
              canWriteFinancials,
              domainLabel: "Titan",
              onActionClick: handleLifecycleGuideAction,
            };
          })()}
        />
      )}
      {lifecycleError && !lifecycleSummary && canSensitiveWrite && (
        <div role="status" className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
          Parcours opérationnel indisponible. Actualisez le dossier après avoir vérifié votre accès.
        </div>
      )}

      {/* ── stepper ───────────────────────────────────────────────── */}
      <div className="flex items-center justify-between mb-8 overflow-x-auto pb-4">
        {[
          "Proforma",
          "Contrat",
          "Acompte",
          "Confirmée",
          "Sortie",
          "Retour",
        ].map((step, idx) => {
          const isDone =
            (step === "Contrat" && !!draft.contract_signed_at) ||
            (step === "Acompte" && !!draft.required_deposit_received_at) ||
            (step === "Confirmée" && draftStatus === "confirmed") ||
            (idx === 0); // proforma always done
          const isActive =
            (step === "Contrat" && !draft.contract_signed_at) ||
            (step === "Acompte" &&
              !!draft.contract_signed_at &&
              !draft.required_deposit_received_at) ||
            (step === "Confirmée" &&
              draftStatus === "draft" &&
              !!draft.required_deposit_received_at);
          return (
            <React.Fragment key={step}>
              <div className="flex items-center space-x-2">
                <div
                  className={`flex items-center justify-center w-8 h-8 rounded-full text-sm font-bold flex-shrink-0 ${
                    isDone && !isActive
                      ? "bg-indigo-600 text-white"
                      : isActive
                        ? "bg-indigo-100 text-indigo-700 border border-indigo-600"
                        : "border-2 border-slate-300 text-slate-500"
                  }`}
                >
                  {isDone && !isActive ? (
                    <i className="fa-solid fa-check"></i>
                  ) : (
                    idx + 1
                  )}
                </div>
                <span
                  className={`font-semibold ${isDone ? "text-slate-900" : "text-slate-400"}`}
                >
                  {step}
                </span>
              </div>
              {idx < 5 && (
                <div
                  className={`h-0.5 min-w-[20px] flex-1 mx-4 ${isDone && !isActive ? "bg-indigo-600" : "bg-slate-200"}`}
                ></div>
              )}
            </React.Fragment>
          );
        })}
      </div>

      {/* ── Section 1 : Fiche Client & Synthèse Financière Harmonisée ──────── */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Customer Card */}
        <div className="lg:col-span-5 bg-white rounded-2xl border border-slate-100 p-6 flex flex-col justify-between shadow-xs">
          <div>
            <div className="flex items-center justify-between border-b border-slate-100 pb-3 mb-4">
              <h3 className="font-bold text-slate-800 text-base flex items-center gap-2">
                <i className="fa-solid fa-user-tie text-indigo-600"></i> Fiche Client
              </h3>
              <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-700">
                {docClient.type}
              </span>
            </div>
            <div className="space-y-3 text-sm">
              <div>
                <span className="text-xs text-slate-400 block">Nom complet / Raison sociale</span>
                <span
                  className="font-bold text-slate-800 hover:text-indigo-600 hover:underline cursor-pointer"
                  onClick={() => onNavigate("customer", draft.customer_id)}
                >
                  {displayName}
                </span>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <span className="text-xs text-slate-400 block">Téléphone</span>
                  <span className="font-medium text-slate-700">{customer?.phone || "—"}</span>
                </div>
                <div>
                  <span className="text-xs text-slate-400 block">Email</span>
                  <span className="font-medium text-slate-700 truncate block">{customer?.email || "—"}</span>
                </div>
              </div>
              {customer?.address && (
                <div>
                  <span className="text-xs text-slate-400 block">Adresse</span>
                  <span className="text-slate-600">{customer.address}</span>
                </div>
              )}
              <div className="grid grid-cols-2 gap-2 pt-2 border-t border-slate-50">
                <div>
                  <span className="text-xs text-slate-400 block">Début location</span>
                  <span className="font-semibold text-slate-700">{formatDateFr(reservationDate)}</span>
                </div>
                <div>
                  <span className="text-xs text-slate-400 block">Fin location</span>
                  <span className="font-semibold text-slate-700">{formatDateFr(eventDate)}</span>
                </div>
              </div>
            </div>
          </div>
          <div className="mt-4 pt-3 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
            <span>
              Créé le {formatDateTimeFr(draft.created_at)}
              {(draft.created_by_display_name || draft.created_by_username) && (
                <> par <strong className="text-slate-700">{draft.created_by_display_name || `@${draft.created_by_username}`}</strong></>
              )}
            </span>
            <span>Réf : {publicRef}</span>
          </div>
        </div>

        {/* Financial & Milestone Schedule Card */}
        <div className="lg:col-span-7 rounded-2xl border border-indigo-100 bg-gradient-to-br from-indigo-50/40 via-white to-white p-6 shadow-xs flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between border-b border-indigo-100/60 pb-3 mb-4">
              <h3 className="text-base font-bold text-indigo-950 flex items-center gap-2">
                <i className="fa-solid fa-coins text-amber-500"></i> Synthèse Financière & Échéancier
              </h3>
              <span className="text-xs font-extrabold uppercase px-2.5 py-0.5 rounded bg-indigo-100 text-indigo-800">
                Échéancier Titan (25% + Solde + Caution)
              </span>
            </div>

            <div className="grid grid-cols-4 gap-2.5 mb-4">
              <div className="rounded-xl bg-white p-3 border border-slate-200/80 shadow-2xs">
                <span className="text-[10px] font-bold text-slate-400 uppercase block">Total Devis (CA)</span>
                <span className="text-sm font-black text-slate-900">{formatMoney(safeAmount)}</span>
              </div>
              <div className="rounded-xl bg-white p-3 border border-slate-200/80 shadow-2xs">
                <span className="text-[10px] font-bold text-slate-400 uppercase block">Acompte (25%)</span>
                <span className="text-sm font-black text-amber-600">{formatMoney(requiredDepositAmount)}</span>
              </div>
              <div className="rounded-xl bg-white p-3 border border-slate-200/80 shadow-2xs">
                <span className="text-[10px] font-bold text-slate-400 uppercase block">Total Perçu Loyers</span>
                <span className="text-sm font-black text-emerald-600">{formatMoney(paidAmount)}</span>
              </div>
              <div className="rounded-xl bg-white p-3 border border-slate-200/80 shadow-2xs">
                <span className="text-[10px] font-bold text-slate-400 uppercase block">Reste Dû Loyers</span>
                <span className={`text-sm font-black ${remainingAmount > 0 ? "text-rose-600" : "text-emerald-600"}`}>
                  {formatMoney(remainingAmount)}
                </span>
              </div>
            </div>

            {/* ── Encart Dédié : Séquestre & Caution de Garantie Titan (Article 7) ──────── */}
            <div data-testid="titan-caution-escrow-card" className="rounded-2xl border border-amber-200/90 bg-gradient-to-br from-amber-50/60 via-white to-amber-50/30 p-4 mb-4 shadow-2xs space-y-3">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-amber-100 pb-2.5">
                <div>
                  <h4 className="text-xs font-black text-amber-950 uppercase tracking-wide flex items-center gap-1.5">
                    <i className="fa-solid fa-shield-halved text-amber-600"></i> Dépôt de Garantie (Caution) · Article 7
                  </h4>
                  <p className="text-[11px] text-slate-500 mt-0.5">
                    Somme séquestrée (hors devis matériel), exigible au plus tard à J-5 avant l'enlèvement.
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
                      ? formatDateFr(new Date(new Date(draft.start_at).getTime() - 5 * 24 * 3600 * 1000).toISOString())
                      : "J-5"}
                  </span>
                </div>
              </div>

              <div className="flex items-center justify-between gap-2 pt-1">
                <span className="text-[10px] text-slate-500 italic">
                  Restituable lors de la remise des matériels loués après inventaire et contrôle sans casse.
                </span>
                <div className="flex items-center gap-2">
                  {cautionReceiptPayment && (
                    <button
                      type="button"
                      onClick={() => {
                        setPreviewModal({
                          title: "Reçu de Dépôt de Caution",
                          documentInstanceId: cautionReceiptPayment.receipt_document?.id || null,
                          templateKey: "titan.payment_receipt.v1",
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
                        setPaymentModalInitialKind("caution");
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

            {/* Commercial breakdown details */}
            <div className="rounded-xl border border-slate-100 bg-white p-3 mb-4 space-y-1.5 text-xs">
              <div className="flex justify-between items-center">
                <span className="text-slate-500">Sous-total location</span>
                <span className="font-medium text-slate-700">{formatMoney(subtotalAmount)}</span>
              </div>
              {deliveryFeeAmount > 0 && (
                <div className="flex justify-between items-center">
                  <span className="text-slate-500">Livraison</span>
                  <span className="font-medium text-slate-700">{formatMoney(deliveryFeeAmount)}</span>
                </div>
              )}
              {discountAmount > 0 && (
                <div className="flex justify-between items-center">
                  <span className="text-slate-500">
                    Remise{draft?.discount_reason ? ` — ${draft.discount_reason}` : ""}
                  </span>
                  <span className="font-medium text-emerald-700">− {formatMoney(discountAmount)}</span>
                </div>
              )}
              <div className="flex justify-between items-center pt-1.5 border-t border-slate-100">
                <span className="font-bold text-slate-700">Total TTC</span>
                <span className="font-bold text-slate-900">{formatMoney(safeAmount)}</span>
              </div>
            </div>

            {/* 3-tier milestone schedule boxes with progress bars */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              {/* 1. Deposit 25% */}
              <div className="rounded-xl border border-indigo-100 bg-white/90 p-3 text-xs flex flex-col justify-between">
                <div>
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-indigo-700">1. Acompte (25%)</span>
                    {paidAmount >= requiredDepositAmount ? (
                      <span className="text-[10px] font-bold text-emerald-700 bg-emerald-50 px-1.5 py-0.5 rounded">Réglé</span>
                    ) : (
                      <span className="text-[10px] font-bold text-amber-700 bg-amber-50 px-1.5 py-0.5 rounded">En cours</span>
                    )}
                  </div>
                  <p className="text-sm font-black text-slate-900 mt-0.5">{formatMoney(requiredDepositAmount)}</p>
                  <span className="text-[10px] text-slate-500 block mt-0.5">À la confirmation</span>
                </div>
                <div className="mt-2">
                  <div className="w-full bg-slate-100 h-1.5 rounded-full overflow-hidden">
                    <div
                      className="bg-indigo-600 h-full rounded-full transition-all"
                      style={{ width: `${Math.min((paidAmount / (requiredDepositAmount || 1)) * 100, 100)}%` }}
                    ></div>
                  </div>
                  <span className="text-[10px] text-slate-400 mt-1 block">
                    Payé : {formatMoney(Math.min(paidAmount, requiredDepositAmount))}
                  </span>
                </div>
              </div>

              {/* 2. Balance before delivery (J-5) */}
              <div className="rounded-xl border border-indigo-100 bg-white/90 p-3 text-xs flex flex-col justify-between">
                <div>
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-indigo-700">2. Solde (75%)</span>
                    {remainingAmount <= 0 ? (
                      <span className="text-[10px] font-bold text-emerald-700 bg-emerald-50 px-1.5 py-0.5 rounded">Soldé</span>
                    ) : (
                      <span className="text-[10px] font-bold text-slate-600 bg-slate-100 px-1.5 py-0.5 rounded">Avant départ</span>
                    )}
                  </div>
                  <p className="text-sm font-black text-slate-900 mt-0.5">{formatMoney(Math.max(0, safeAmount - requiredDepositAmount))}</p>
                  <span className="text-[10px] text-slate-500 block mt-0.5">Échéance : J-5 avant livraison</span>
                </div>
                <div className="mt-2">
                  <div className="w-full bg-slate-100 h-1.5 rounded-full overflow-hidden">
                    <div
                      className="bg-teal-600 h-full rounded-full transition-all"
                      style={{
                        width: `${Math.min(
                          (Math.max(0, paidAmount - requiredDepositAmount) /
                            (Math.max(1, safeAmount - requiredDepositAmount))) *
                            100,
                          100,
                        )}%`,
                      }}
                    ></div>
                  </div>
                  <span className="text-[10px] text-slate-400 mt-1 block">
                    Payé : {formatMoney(Math.max(0, paidAmount - requiredDepositAmount))}
                  </span>
                </div>
              </div>

              {/* 3. Caution / Dépôt de garantie */}
              <div className="rounded-xl border border-indigo-100 bg-white/90 p-3 text-xs flex flex-col justify-between">
                <div>
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-indigo-700">3. Caution Dépôt</span>
                    <span className="text-[10px] font-bold text-slate-600 bg-slate-100 px-1.5 py-0.5 rounded">Restituable</span>
                  </div>
                  <p className="text-sm font-black text-slate-900 mt-0.5">Chèque / Espèces</p>
                  <span className="text-[10px] text-slate-500 block mt-0.5">Exigée à la prise en charge</span>
                </div>
                <div className="mt-2 pt-1 border-t border-slate-100">
                  <span className="text-[10px] text-slate-500 block">Restitution après retour & contrôle</span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* ── Bloc Dépliable : Détail des compositions sous la synthèse financière (R10) ── */}
      <details data-testid="titan-financial-summary-breakdown" data-tutorial="reservation-detail-items-section" className="group rounded-2xl border border-indigo-100 bg-white mt-6 p-4 shadow-sm">
        <summary className="cursor-pointer font-bold text-xs uppercase text-indigo-950 flex items-center justify-between select-none">
          <span className="flex items-center gap-2">
            <i className="fa-solid fa-list-check text-indigo-600"></i>
            Détail des compositions & matériels loués
          </span>
          <span className="text-[11px] text-indigo-600 lowercase group-open:hidden">afficher le détail ▼</span>
          <span className="text-[11px] text-indigo-600 lowercase hidden group-open:inline">masquer le détail ▲</span>
        </summary>
        <div className="mt-4 pt-3 border-t border-slate-100 space-y-4 text-xs">
          {/* Matériels loués */}
          <div className="space-y-1.5">
            <span className="font-bold text-slate-800 uppercase block">Lignes de location</span>
            {draft.lines.length === 0 ? (
              <p className="text-slate-400 italic">Aucun matériel sélectionné.</p>
            ) : (
              <div className="space-y-1">
                {draft.lines.map((line) => (
                  <div key={line.id} className="flex justify-between items-center text-slate-700">
                    <span>{line.inventory_item_name} <span className="text-slate-400">x{line.quantity}</span></span>
                    <span className="font-semibold text-slate-900">
                      {line.unit_rental_price == null ? "Prix non archivé" : formatMoney(Number(line.unit_rental_price) * line.quantity)}
                      {line.inventory_item_kind === "material_pack" && <span className="block text-slate-400 italic text-[11px]">Détail non archivé pour ce dossier</span>}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          {deliveryFeeAmount > 0 && (
            <div className="pt-3 border-t border-slate-100 flex justify-between items-center text-slate-700">
              <span className="font-bold uppercase">Livraison par Titan</span>
              <span className="font-semibold">{formatMoney(deliveryFeeAmount)}</span>
            </div>
          )}

          {discountAmount > 0 && (
            <div className="pt-3 border-t border-slate-100 flex justify-between items-center text-emerald-700">
              <span className="font-bold uppercase">Remise commerciale</span>
              <span className="font-semibold">-{formatMoney(discountAmount)}</span>
            </div>
          )}

          {/* Caution hors CA */}
          <div className="pt-3 border-t border-slate-200 bg-amber-50/40 -mx-4 -mb-4 p-3 rounded-b-xl space-y-1 text-slate-600">
            <span className="text-[10px] font-bold text-amber-900 uppercase block">Séquestres & Caution hors CA :</span>
            <div className="flex justify-between items-center text-slate-700">
              <span>Dépôt de garantie (Caution Article 7)</span>
              <span className="font-bold text-amber-800">{formatMoney(cautionAmount)}</span>
            </div>
          </div>
        </div>
      </details>

      {/* ── Payments table ────────────────────────────────────────── */}
      {payments.length > 0 && (
        <div className="bg-white rounded-2xl border border-slate-100 p-6 mt-6 shadow-xs">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-lg font-bold text-slate-800 flex items-center gap-2">
              <i className="fa-solid fa-receipt text-indigo-600"></i> Paiements & Règlements enregistrés
            </h3>
            <div className="flex items-center gap-2">
              {canWriteFinancials && (
                <button
                  type="button"
                  onClick={() => {
                    setPaymentModalInitialKind(remainingAmount > 0 ? "balance" : "deposit");
                    setShowPaymentModal(true);
                  }}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-indigo-50 border border-indigo-200 text-indigo-700 hover:bg-indigo-100 text-xs font-bold transition-colors cursor-pointer"
                >
                  <i className="fa-solid fa-plus"></i>
                  <span>Enregistrer un versement</span>
                </button>
              )}
              <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200">
                {payments.length} versement{payments.length > 1 ? "s" : ""}
              </span>
            </div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-xs text-slate-500 uppercase bg-slate-50">
                <tr>
                  <th className="text-left px-4 py-3 rounded-l-lg">Date</th>
                  <th className="text-left px-4 py-3">Mode</th>
                  <th className="text-left px-4 py-3">Référence</th>
                  <th className="text-left px-4 py-3">Note</th>
                  <th className="text-center px-4 py-3">Reçu officiel</th>
                  <th className="text-right px-4 py-3 rounded-r-lg">Montant</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {payments.map((p, idx) => (
                  <tr
                    key={p.id || `payment-${idx}`}
                    className={
                      idx === payments.length - 1 && remainingAmount <= 0
                        ? "bg-emerald-50/50"
                        : ""
                    }
                  >
                    <td className="px-4 py-3 text-slate-600">{formatDateFr(p.date)}</td>
                    <td className="px-4 py-3">
                      <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-600 text-xs font-semibold">
                        {p.method}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-slate-600 font-mono text-xs">
                      {p.reference || "-"}
                    </td>
                    <td className="px-4 py-3 text-slate-600">{p.note}</td>
                    <td className="px-4 py-3 text-center">
                      <button
                        type="button"
                        disabled={!p.receipt_document?.id}
                        title={!p.receipt_document?.id ? "Reçu officiel indisponible : actualisez le dossier" : "Ouvrir le reçu officiel"}
                        onClick={() =>
                          setPreviewModal({
                            title: `Reçu de versement - ${formatMoney(p.amount)}`,
                            documentInstanceId: p.receipt_document?.id || null,
                            templateKey: "titan.payment_receipt.v1",
                            type: "recu_paiement",
                          })
                        }
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-indigo-50 text-indigo-700 hover:bg-indigo-100 text-xs font-bold transition-colors cursor-pointer"
                      >
                        <i className="fa-solid fa-file-invoice text-indigo-600"></i>
                        <span>{p.receipt_document?.id ? "Reçu" : "Reçu indisponible"}</span>
                      </button>
                    </td>
                    <td className="px-4 py-3 text-right font-medium text-emerald-600">
                      + {formatMoney(p.amount)}
                    </td>
                  </tr>
                ))}
                <tr className="bg-slate-50 font-bold">
                  <td colSpan={5} className="px-4 py-3 text-right text-slate-700">
                    Reste dû
                  </td>
                  <td className="px-4 py-3 text-right text-rose-600">
                    {formatMoney(remainingAmount)}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      )}

      <PaymentWhatsAppReminderButton draftId={draftId} businessScope="titan" />

      {/* ── action buttons row ────────────────────────────────────── */}
      <div data-tutorial="reservation-detail-payments-section" className="bg-white rounded-2xl border border-slate-100 p-6 mt-6">
        <h3 className="text-lg font-bold text-slate-800 mb-4">
          Actions sur la réservation
        </h3>
        <div className="flex flex-wrap gap-4">
          {!draft.contract_signed_at && canSensitiveWrite && !isVersionedSignatureRequired && (
            <button
              onClick={handleContractSigned}
              disabled={actionLoading === "contract"}
              className="px-5 py-2.5 bg-amber-600 text-white rounded-lg text-sm font-bold shadow-sm hover:bg-amber-700 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
            >
              {actionLoading === "contract" ? (
                <i className="fa-solid fa-spinner fa-spin mr-2"></i>
              ) : (
                <i className="fa-solid fa-file-signature mr-2"></i>
              )}
              Marquer contrat signé
            </button>
          )}
          {!draft.contract_signed_at && canSensitiveWrite && isVersionedSignatureRequired && hasGeneratedTitanContract && (
            <button
              type="button"
              onClick={() => setActiveTab("contrat")}
              className="px-5 py-2.5 bg-teal-50 border border-teal-200 text-teal-800 rounded-lg text-sm font-bold hover:bg-teal-100 transition-colors"
            >
              <i className="fa-solid fa-signature mr-2"></i>
              Signer via TitanSign / scan papier
            </button>
          )}

          {draft.contract_signed_at && !draft.required_deposit_received_at && canWriteFinancials && (
            <div className="flex flex-wrap items-end gap-3">
              <label className="text-xs font-semibold text-slate-600">
                Montant de l'acompte
                <input
                  type="number"
                  min="1"
                  step="0.01"
                  value={depositAmount}
                  onChange={(event) => setDepositAmount(event.target.value)}
                  placeholder="Montant"
                  className="mt-1 block w-40 rounded-lg border border-slate-300 px-3 py-2 text-sm font-normal"
                />
              </label>
              <button
                onClick={handleDepositReceived}
                disabled={actionLoading === "deposit"}
                className="px-5 py-2.5 bg-blue-600 text-white rounded-lg text-sm font-bold shadow-sm hover:bg-blue-700 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                {actionLoading === "deposit" ? (
                  <i className="fa-solid fa-spinner fa-spin mr-2"></i>
                ) : (
                  <i className="fa-solid fa-money-bill-transfer mr-2"></i>
                )}
                Enregistrer et confirmer l'acompte
              </button>
              <button
                type="button"
                onClick={() => {
                  setPaymentModalInitialKind("deposit");
                  setShowPaymentModal(true);
                }}
                className="px-4 py-2.5 bg-indigo-50 text-indigo-700 border border-indigo-200 rounded-lg text-sm font-bold shadow-2xs hover:bg-indigo-100 transition-colors flex items-center gap-1.5 cursor-pointer"
              >
                <i className="fa-solid fa-calculator"></i>
                <span>Comptabilité & Reçu en direct</span>
              </button>
            </div>
          )}

          {draftStatus === "draft" && (
            <button
              type="button"
              onClick={() => {
                setConflictModalTarget(toConflictTarget(draft));
                setConflictModalTab("reschedule");
                setShowConflictModal(true);
              }}
              className="px-4 py-2.5 bg-slate-100 text-slate-700 hover:bg-slate-200 border border-slate-200 rounded-lg text-sm font-bold shadow-2xs transition-colors flex items-center gap-2 cursor-pointer"
            >
              <i className="fa-solid fa-arrows-rotate text-indigo-600"></i>
              Arbitrer / Déplacer la période
            </button>
          )}

          {draftStatus === "draft" &&
            draft.contract_signed_at &&
            draft.required_deposit_received_at &&
            canSensitiveWrite && (
              <button
                onClick={handleConfirm}
                disabled={actionLoading === "confirm"}
                className="px-5 py-2.5 bg-emerald-600 text-white rounded-lg text-sm font-bold shadow-sm hover:bg-emerald-700 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                {actionLoading === "confirm" ? (
                  <i className="fa-solid fa-spinner fa-spin mr-2"></i>
                ) : (
                  <i className="fa-solid fa-check-circle mr-2"></i>
                )}
                Confirmer la réservation
              </button>
            )}

          {draft.status === "confirmed" && closeoutSummary && (
            <div className="mt-4 w-full rounded-xl border border-slate-200 bg-slate-50 p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="font-bold text-slate-800">Clôture opérationnelle</p>
                  <p className="mt-1 text-xs text-slate-500">
                    Logistique terminée : {closeoutSummary.logistics.completed_count}/{closeoutSummary.logistics.event_count} · Retours réglés : {closeoutSummary.returns.settlement_validated_count}/{closeoutSummary.returns.settlement_count} · Factures ouvertes : {formatMoney(closeoutSummary.billing.open_amount)}
                  </p>
                </div>
                {closeoutSummary.closeout_status === "closed" ? (
                  <span className="rounded-full bg-emerald-100 px-3 py-1.5 text-sm font-bold text-emerald-700">Dossier clôturé</span>
                ) : (
                  <button
                    type="button"
                    onClick={() => void handleCloseout()}
                    disabled={actionLoading === "closeout"}
                    className="rounded-lg bg-slate-800 px-4 py-2 text-sm font-bold text-white hover:bg-slate-700 disabled:opacity-50"
                  >
                    <i className={`fas ${actionLoading === "closeout" ? "fa-spinner fa-spin" : "fa-lock"} mr-2`} />Clôturer le dossier
                  </button>
                )}
              </div>
              <p className="mt-3 text-xs text-slate-500">La clôture est vérifiée et enregistrée par le backend. Si une étape manque, le bouton affichera le blocage exact sans modifier le dossier.</p>
            </div>
          )}
        </div>
      </div>

      {/* ── tabbed section (Titan domain) ─────────────────────────── */}
      {domain === "Titan" && (
        <div className="bg-white rounded-2xl border border-slate-100 shadow-sm mt-6 overflow-hidden">
          <div className="flex border-b border-slate-200 overflow-x-auto bg-slate-50">
            {[
              {
                id: "contrat",
                label: "Documents & Devis",
                icon: "fa-file-signature",
              },
              { id: "prep", label: "Préparation", icon: "fa-box-open" },
              {
                id: "sortie",
                label: "Sortie / Livraison",
                icon: "fa-truck-fast",
              },
              {
                id: "retour",
                label: "Retour / Restitution",
                icon: "fa-rotate-left",
              },
              { id: "casse", label: "Casse & Pertes", icon: "fa-heart-crack" },
              {
                id: "caution",
                label: "Caution & Solde",
                icon: "fa-money-bill-transfer",
              },
              {
                id: "avenants",
                label: "Avenants",
                icon: "fa-pen-to-square",
              },
            ].map((tab) => (
              <button
                key={tab.id}
                data-tutorial={tab.id === "avenants" ? "reservation-detail-amend-btn" : undefined}
                className={`px-4 py-3 text-sm font-medium whitespace-nowrap border-b-2 flex items-center gap-2 transition-colors cursor-pointer ${
                  activeTab === tab.id
                    ? "border-indigo-600 text-indigo-700 bg-white"
                    : "border-transparent text-slate-600 hover:text-slate-900 hover:bg-slate-100"
                }`}
                onClick={() => setActiveTab(tab.id)}
              >
                <i className={`fa-solid ${tab.icon}`}></i> {tab.label}
              </button>
            ))}
          </div>

          <div className="p-6">
            {activeTab === "contrat" && (
              <div data-tutorial="reservation-detail-contract-section">
                <h4 className="font-bold text-slate-800 mb-4 flex items-center justify-between">
                  <span>Documents & Pièces contractuelles</span>
                  <span className="text-xs text-slate-500 font-normal">Aperçus et documents générés</span>
                </h4>
                <DossierAttachmentsPanel key={draft.id} domain="titan" dossierId={draft.id} customerId={draft.customer_id} documents={documentInstances} canWrite={canSensitiveWrite} canReplaceInitial={draft.status === "draft" && !draft.contract_signed_at && payments.length === 0} onReplaced={(signal) => refreshDossierFacts(signal)} onApplied={(signal, expected) => refreshDossierFacts(signal, true, expected)} />
                {caps?.canSensitiveWrite && canWriteFinancials && (
                  <CurrentContractFinancePanel key={`titan:${draft.id}:${draft.updated_at}`} scope="titan" dossierId={draft.id} />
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
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                  {/* 1. Proforma */}
                  <div className="border border-slate-200 rounded-xl p-4 bg-slate-50/60 flex flex-col justify-between">
                    <div>
                      <div className="flex items-center justify-between mb-3">
                        <div className="flex items-center gap-3">
                          <div className="w-10 h-10 rounded-lg bg-indigo-100 text-indigo-600 flex items-center justify-center text-lg">
                            <i className="fa-solid fa-file-invoice"></i>
                          </div>
                          <div>
                            <p className="font-bold text-slate-800 text-sm flex items-center gap-1.5">
                              <span>Devis / Proforma</span>
                              {proformaHistory.totalVersionsCount > 0 && (
                                <span className="text-[11px] font-mono font-bold px-1.5 py-0.5 rounded bg-slate-200 dark:bg-slate-700 text-slate-700 dark:text-slate-300">
                                  {proformaHistory.currentOfficialVersion
                                    ? `${proformaHistory.currentOfficialVersion.versionLabel} (Officiel)`
                                    : proformaHistory.latestUsableVersion?.versionLabel || "v1"}
                                </span>
                              )}
                            </p>
                            <p className="text-xs text-slate-500">
                              {proformaInstance
                                ? `Réf. ${proformaHistory.reference} • ${formatDateFr(proformaInstance.prepared_at || proformaInstance.created_at)}`
                                : "Aperçu disponible"}
                            </p>
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setPreviewModal({
                              title: `Devis / Facture Proforma Titan — ${proformaHistory.currentOfficialVersion?.versionLabel || proformaHistory.latestUsableVersion?.versionLabel || "v1"}`,
                              documentInstanceId: proformaInstance?.id || null,
                              templateKey: "titan.proforma.v1",
                              type: "proforma",
                            })
                          }
                          className="p-2 text-slate-400 hover:text-indigo-600 hover:bg-indigo-50 rounded-lg transition-colors cursor-pointer"
                          title="Aperçu de la version officielle du proforma"
                        >
                          <i className="fa-solid fa-eye text-base"></i>
                        </button>
                      </div>

                      {/* Version history button & quick info */}
                      {proformaHistory.totalVersionsCount > 0 && (
                        <div className="flex items-center justify-between mb-3 pb-2 border-b border-slate-200/80">
                          <button
                            type="button"
                            onClick={() => setShowProformaHistoryModal(true)}
                            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/40 dark:hover:bg-indigo-900/50 text-indigo-700 dark:text-indigo-300 text-xs font-semibold transition-colors cursor-pointer"
                            title="Consulter l'historique complet des versions du proforma"
                          >
                            <i className="fa-solid fa-clock-rotate-left"></i>
                            Historique ({proformaHistory.totalVersionsCount} version{proformaHistory.totalVersionsCount > 1 ? "s" : ""})
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleCreateProformaRevision()}
                            disabled={actionLoading === "create-proforma-revision"}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-indigo-600 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs font-semibold transition-colors cursor-pointer"
                            title="Générer une nouvelle révision du proforma sous le même numéro"
                          >
                            {actionLoading === "create-proforma-revision" ? (
                              <i className="fa-solid fa-spinner fa-spin"></i>
                            ) : (
                              <i className="fa-solid fa-plus"></i>
                            )}
                            Nouvelle révision
                          </button>
                        </div>
                      )}

                      {/* Validity status badge */}
                      {proformaInstance && (
                        <div className="mb-3">
                          {proformaInstance.status === "voided" ? (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-bold bg-slate-200 text-slate-600">
                              <i className="fa-solid fa-ban"></i> Annulé
                            </span>
                          ) : proformaInstance.valid_until ? (
                            (() => {
                              const isExpired = new Date(proformaInstance.valid_until!) < new Date();
                              return (
                                <div className="flex items-center gap-2">
                                  <span
                                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-bold ${
                                      isExpired ? "bg-red-100 text-red-700" : "bg-emerald-100 text-emerald-700"
                                    }`}
                                  >
                                    <i className={`fa-solid ${isExpired ? "fa-clock" : "fa-check-circle"}`}></i>
                                    {isExpired ? "Expiré" : "Valide"}
                                  </span>
                                  <span className="text-[11px] text-slate-500">
                                    Jusqu'au {formatDateFr(proformaInstance.valid_until)}
                                  </span>
                                </div>
                              );
                            })()
                          ) : (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-bold bg-blue-100 text-blue-700">
                              <i className="fa-solid fa-info-circle"></i> Permanent
                            </span>
                          )}
                        </div>
                      )}
                    </div>

                    {/* Status & actions on Proforma */}
                    {proformaInstance && (
                      <div className="pt-2 border-t border-slate-200 mt-2">
                        {hasAppliedContract && proformaHistory.currentOfficialVersion ? (
                          <div className="space-y-1.5">
                            <div className="flex items-center justify-between">
                              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-bold bg-emerald-100 text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300">
                                <i className="fa-solid fa-circle-check text-emerald-600"></i>
                                <span>Converti en contrat officiel</span>
                                {proformaHistory.currentOfficialVersion && (
                                  <span className="ml-0.5 opacity-90">({proformaHistory.currentOfficialVersion.versionLabel})</span>
                                )}
                              </span>
                              {draft.contract_signed_at && (
                                <span className="text-[11px] text-slate-500 font-medium">
                                  Signé le {formatDateFr(draft.contract_signed_at)}
                                </span>
                              )}
                            </div>
                            {proformaHistory.hasPendingAmendment && (
                              <div className="text-[11px] font-semibold text-amber-700 dark:text-amber-400 flex items-center gap-1">
                                <i className="fa-solid fa-hourglass-half"></i>
                                <span>Révision {proformaHistory.latestVersion?.versionLabel} en attente d'avenant</span>
                              </div>
                            )}
                          </div>
                        ) : hasAppliedContract ? (
                          <p role="status" className="text-xs text-amber-700">Contrat appliqué — version officielle du proforma non identifiable.</p>
                        ) : proformaInstance.status !== "voided" ? (
                          <div className="flex flex-wrap gap-2">
                            <button
                              type="button"
                              onClick={() => onNavigate("reservation-new", `edit-titan/${draft.id}`)}
                              className="px-2.5 py-1.5 bg-indigo-50 text-indigo-700 hover:bg-indigo-100 border border-indigo-200 rounded-lg text-xs font-bold shadow-xs transition-colors flex items-center gap-1 cursor-pointer"
                              title="Modifier le contenu du devis (articles, dates, remises) dans l'assistant"
                            >
                              <i className="fa-solid fa-pen-to-square"></i>
                              Modifier le devis
                            </button>
                            <button
                              type="button"
                              onClick={handleConvertToContract}
                              disabled={
                                actionLoading === "convert-contract" ||
                                (proformaInstance.valid_until
                                  ? new Date(proformaInstance.valid_until) < new Date()
                                  : false)
                              }
                              className="px-2.5 py-1.5 bg-emerald-600 text-white rounded-lg text-xs font-bold shadow-xs hover:bg-emerald-700 disabled:opacity-50 transition-colors flex items-center gap-1 cursor-pointer"
                            >
                              {actionLoading === "convert-contract" ? (
                                <i className="fa-solid fa-spinner fa-spin"></i>
                              ) : (
                                <i className="fa-solid fa-file-contract"></i>
                              )}
                              Générer contrat
                            </button>
                            <button
                              type="button"
                              onClick={handleVoidProforma}
                              disabled={actionLoading === "void-proforma"}
                              className="px-2.5 py-1.5 bg-white text-red-600 border border-red-200 rounded-lg text-xs font-bold shadow-xs hover:bg-red-50 disabled:opacity-50 transition-colors flex items-center gap-1 cursor-pointer"
                            >
                              {actionLoading === "void-proforma" ? (
                                <i className="fa-solid fa-spinner fa-spin"></i>
                              ) : (
                                <i className="fa-solid fa-ban"></i>
                              )}
                              Annuler le proforma
                            </button>
                          </div>
                        ) : (
                          <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-bold bg-slate-100 text-slate-600">
                            <i className="fa-solid fa-ban"></i> Proforma annulé
                          </span>
                        )}
                      </div>
                    )}
                    {!proformaInstance && !draft.contract_signed_at && !titanContractInstance && draftStatus !== "confirmed" && (
                      <div className="pt-2 border-t border-slate-200 mt-2">
                        <button
                          type="button"
                          onClick={() => onNavigate("reservation-new", `edit-titan/${draft.id}`)}
                          className="px-2.5 py-1.5 bg-indigo-50 text-indigo-700 hover:bg-indigo-100 border border-indigo-200 rounded-lg text-xs font-bold shadow-xs transition-colors flex items-center gap-1 cursor-pointer"
                          title="Modifier le contenu du devis (articles, dates, remises) dans l'assistant"
                        >
                          <i className="fa-solid fa-pen-to-square"></i>
                          Modifier le devis
                        </button>
                      </div>
                    )}
                  </div>

                  {/* 2. Contrat Titan */}
                  <div className="border border-slate-200 rounded-xl p-4 bg-slate-50/60 flex flex-col justify-between">
                    <div>
                      <div className="flex items-center justify-between mb-3">
                        <div className="flex items-center gap-3">
                          <div className="w-10 h-10 rounded-lg bg-amber-100 text-amber-700 flex items-center justify-center text-lg">
                            <i className="fa-solid fa-file-contract"></i>
                          </div>
                          <div>
                            <p className="font-bold text-slate-800 text-sm">Contrat de location</p>
                            <p className="text-xs text-slate-500">
                              {draft.contract_signed_at ? "Contrat signé" : "En attente de signature"}
                            </p>
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setPreviewModal({
                              title: "Contrat de location Titan",
                              documentInstanceId: titanContractInstance?.id || null,
                              templateKey: "titan.material_contract.v1",
                              type: "contrat",
                            })
                          }
                          className="p-2 text-slate-400 hover:text-amber-600 hover:bg-amber-50 rounded-lg transition-colors cursor-pointer"
                          title="Aperçu du contrat"
                        >
                          <i className="fa-solid fa-eye text-base"></i>
                        </button>
                      </div>
                      <p className="text-xs text-slate-600">
                        {draft.contract_signed_at
                          ? `Signé le ${formatDateFr(draft.contract_signed_at)}`
                          : "Contrat officiel avec conditions générales de location"}
                      </p>
                    </div>
                    {(!hasGeneratedTitanContract || isTitanContractExpired) && !draft.contract_signed_at && canSensitiveWrite && (
                      <div className="pt-2 border-t border-slate-200 mt-3">
                        <button
                          type="button"
                          disabled={actionLoading === "generate-contract"}
                          onClick={() => void handleGenerateTitanContract()}
                          className={`w-full py-1.5 px-3 rounded-lg text-xs font-bold text-white shadow-xs disabled:opacity-50 transition-colors flex items-center justify-center gap-1.5 cursor-pointer ${
                            isTitanContractExpired ? "bg-rose-600 hover:bg-rose-700" : "bg-indigo-600 hover:bg-indigo-700"
                          }`}
                        >
                          <i className={`fa-solid ${isTitanContractExpired ? "fa-rotate" : "fa-file-contract"}`}></i>
                          {isTitanContractExpired ? "Renouveler le contrat" : "Générer le contrat"}
                        </button>
                      </div>
                    )}
                  </div>

                  {/* 3. Facture */}
                  <div className={`border border-slate-200 rounded-xl p-4 bg-slate-50/60 flex flex-col justify-between ${invoiceBlockReason && !hasIssuedTitanInvoice ? "grayscale" : ""}`}>
                    <div>
                      <div className="flex items-center justify-between mb-3">
                        <div className="flex items-center gap-3">
                          <div className="w-10 h-10 rounded-lg bg-emerald-100 text-emerald-700 flex items-center justify-center text-lg">
                            <i className="fa-solid fa-file-invoice-dollar"></i>
                          </div>
                          <div>
                            <p className="font-bold text-slate-800 text-sm">Facture définitive</p>
                            <p className="text-xs text-slate-500">
                              {titanInvoiceInstance
                                ? (titanInvoiceInstance.document_reference
                                  ? `Réf. ${titanInvoiceInstance.document_reference} • Émise le ${formatDateFr(titanInvoiceInstance.prepared_at || titanInvoiceInstance.created_at)}`
                                  : `Émise le ${formatDateFr(titanInvoiceInstance.prepared_at || titanInvoiceInstance.created_at)}`)
                                : "Règlement & facturation"}
                            </p>
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setPreviewModal({
                              title: `Facture de location Titan${titanInvoiceInstance?.document_reference ? ` — ${titanInvoiceInstance.document_reference}` : ""}`,
                              documentInstanceId: titanInvoiceInstance?.id || null,
                              templateKey: "titan.invoice.v1",
                              type: "facture",
                            })
                          }
                          className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed p-2 text-slate-400 hover:text-emerald-600 hover:bg-emerald-50 rounded-lg transition-colors cursor-pointer"
                          disabled={Boolean(invoiceBlockReason) && !hasIssuedTitanInvoice}
                          title={(!hasIssuedTitanInvoice && invoiceBlockReason) || "Aperçu de la facture"}
                          aria-label="Aperçu de la facture"
                        >
                          <i className="fa-solid fa-eye text-base"></i>
                        </button>
                      </div>
                      <p className="text-xs text-slate-600">
                        {titanInvoiceInstance
                          ? "Facturation officielle enregistrée avec numéro séquentiel certifié."
                          : "Facturation officielle avec détail de la TVA et des règlements perçus."}
                      </p>
                    </div>

                    {invoiceBlockReason && !hasIssuedTitanInvoice && <p className="mt-2 text-xs text-slate-700">{invoiceBlockReason}</p>}
                    <div className="mt-4 pt-3 border-t border-slate-200/80 flex items-center justify-between">
                      {titanInvoiceInstance ? (
                        <div className="flex items-center gap-2">
                          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
                            <i className="fa-solid fa-check text-[10px]"></i>
                            Émise
                          </span>
                          <button
                            type="button"
                            onClick={() =>
                              setPreviewModal({
                                title: `Facture de location Titan — ${titanInvoiceInstance.document_reference || titanInvoiceInstance.id.slice(0, 8)}`,
                                documentInstanceId: titanInvoiceInstance.id,
                                templateKey: "titan.invoice.v1",
                                type: "facture",
                              })
                            }
                            disabled={Boolean(invoiceBlockReason) && !hasIssuedTitanInvoice}
                            className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed text-xs font-bold text-emerald-700 hover:text-emerald-800 hover:underline cursor-pointer"
                          >
                            Consulter
                          </button>
                        </div>
                      ) : (
                        <div className="flex items-center justify-between w-full">
                          <span className="text-xs text-slate-500">Non émise</span>
                          {canGenerateInvoice && (
                            <div className="flex items-center gap-2">
                              {remainingAmount > 0 && (
                                <span className="text-[10px] text-amber-700 bg-amber-50 border border-amber-200 px-2 py-0.5 rounded font-medium">
                                  Solde requis pour émission
                                </span>
                              )}
                              <button
                                type="button"
                                onClick={() => void handleGenerateInvoice()}
                                disabled={actionLoading === "generate-invoice" || Boolean(invoiceBlockReason)}
                                title={invoiceBlockReason ?? "Émettre la facture définitive"}
                                className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg text-xs font-bold transition flex items-center gap-1.5 shadow-xs cursor-pointer"
                              >
                                <i className={`fa-solid ${actionLoading === "generate-invoice" ? "fa-spinner fa-spin" : "fa-file-invoice-dollar"}`}></i>
                                <span>Émettre la facture</span>
                              </button>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  </div>

                  {/* 4. Bon de préparation */}
                  <div className="border border-slate-200 rounded-xl p-4 bg-slate-50/60 flex flex-col justify-between">
                    <div>
                      <div className="flex items-center justify-between mb-3">
                        <div className="flex items-center gap-3">
                          <div className="w-10 h-10 rounded-lg bg-blue-100 text-blue-700 flex items-center justify-center text-lg">
                            <i className="fa-solid fa-box-open"></i>
                          </div>
                          <div>
                            <p className="font-bold text-slate-800 text-sm">Bon de préparation</p>
                            <p className="text-xs text-slate-500">Magasin & préparation stock</p>
                          </div>
                        </div>
                        <div className="flex items-center gap-1">
                          <button
                            type="button"
                            onClick={() => void handleOpenLiveEditor("shared.preparation_sheet.v1", "Bon de préparation matériel")}
                            className="p-2 text-indigo-600 hover:bg-indigo-50 rounded-lg transition-colors cursor-pointer"
                            title="Modifier en direct (Google Docs style)"
                          >
                            <i className="fa-solid fa-file-pen text-base"></i>
                          </button>
                          <button
                            type="button"
                            onClick={() =>
                              setPreviewModal({
                                title: "Bon de préparation matériel",
                                templateKey: "shared.preparation_sheet.v1",
                                type: "fiche_preparation",
                              })
                            }
                            className="p-2 text-slate-400 hover:text-blue-600 hover:bg-blue-50 rounded-lg transition-colors cursor-pointer"
                            title="Aperçu du bon de préparation"
                          >
                            <i className="fa-solid fa-eye text-base"></i>
                          </button>
                        </div>
                      </div>
                      <p className="text-xs text-slate-600">
                        Fiche de préparation magasinier avec quantités à rassembler et vérifier.
                      </p>
                    </div>
                  </div>

                  {/* 5. Bon de livraison / Sortie */}
                  <div className={`border border-slate-200 rounded-xl p-4 bg-slate-50/60 flex flex-col justify-between ${deliveryBlockReason && !hasIssuedTitanDeliveryNote ? "grayscale" : ""}`}>
                    <div>
                      <div className="flex items-center justify-between mb-3">
                        <div className="flex items-center gap-3">
                          <div className="w-10 h-10 rounded-lg bg-cyan-100 text-cyan-700 flex items-center justify-center text-lg">
                            <i className="fa-solid fa-truck-fast"></i>
                          </div>
                          <div>
                            <p className="font-bold text-slate-800 text-sm">Bon de livraison / Sortie</p>
                            <p className="text-xs text-slate-500">
                              {titanDeliveryNoteInstance
                                ? (titanDeliveryNoteInstance.document_reference
                                  ? `Réf. ${titanDeliveryNoteInstance.document_reference} • Généré le ${formatDateFr(titanDeliveryNoteInstance.prepared_at || titanDeliveryNoteInstance.created_at)}`
                                  : `Généré le ${formatDateFr(titanDeliveryNoteInstance.prepared_at || titanDeliveryNoteInstance.created_at)}`)
                                : "Remise matériel & transport"}
                            </p>
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setPreviewModal({
                              title: `Bon de livraison / Sortie Titan${titanDeliveryNoteInstance?.document_reference ? ` — ${titanDeliveryNoteInstance.document_reference}` : ""}`,
                              documentInstanceId: titanDeliveryNoteInstance?.id || null,
                              templateKey: "titan.delivery_note.v1",
                              type: "bon_livraison",
                            })
                          }
                          className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed p-2 text-slate-400 hover:text-cyan-600 hover:bg-cyan-50 rounded-lg transition-colors cursor-pointer"
                          disabled={Boolean(deliveryBlockReason) && !hasIssuedTitanDeliveryNote}
                          title={(!hasIssuedTitanDeliveryNote && deliveryBlockReason) || "Aperçu du bon de livraison"}
                          aria-label="Aperçu du bon de livraison"
                        >
                          <i className="fa-solid fa-eye text-base"></i>
                        </button>
                      </div>
                      <p className="text-xs text-slate-600">
                        {titanDeliveryNoteInstance
                          ? "Bon de livraison officiel généré avec numéro séquentiel certifié."
                          : "Document de passation et prise en charge signé à la sortie des articles."}
                      </p>
                    </div>

                    {deliveryBlockReason && !hasIssuedTitanDeliveryNote && <p className="mt-2 text-xs text-slate-700">{deliveryBlockReason}</p>}
                    <div className="mt-4 pt-3 border-t border-slate-200/80 flex items-center justify-between">
                      {titanDeliveryNoteInstance ? (
                        <div className="flex items-center gap-2">
                          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold bg-cyan-50 text-cyan-700 border border-cyan-200">
                            <i className="fa-solid fa-check text-[10px]"></i>
                            Généré
                          </span>
                          <button
                            type="button"
                            onClick={() =>
                              setPreviewModal({
                                title: `Bon de livraison Titan — ${titanDeliveryNoteInstance.document_reference || titanDeliveryNoteInstance.id.slice(0, 8)}`,
                                documentInstanceId: titanDeliveryNoteInstance.id,
                                templateKey: "titan.delivery_note.v1",
                                type: "bon_livraison",
                              })
                            }
                            disabled={Boolean(deliveryBlockReason) && !hasIssuedTitanDeliveryNote}
                            className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed text-xs font-bold text-cyan-700 hover:text-cyan-800 hover:underline cursor-pointer"
                          >
                            Consulter
                          </button>
                        </div>
                      ) : (
                        <div className="flex items-center justify-between w-full">
                          <span className="text-xs text-slate-500">Non généré</span>
                          {canGenerateDeliveryNote && (
                            <button
                              type="button"
                              onClick={() => void handleGenerateDeliveryNote()}
                              disabled={actionLoading === "generate-delivery-note" || Boolean(deliveryBlockReason)}
                              className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed px-3 py-1.5 bg-cyan-600 hover:bg-cyan-700 text-white rounded-lg text-xs font-bold transition flex items-center gap-1.5 shadow-xs cursor-pointer"
                            >
                              <i className={`fa-solid ${actionLoading === "generate-delivery-note" ? "fa-spinner fa-spin" : "fa-file-lines"}`}></i>
                              <span>Générer le bon</span>
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  </div>

                  {/* 6. Bon de retour */}
                  <div className="border border-slate-200 rounded-xl p-4 bg-slate-50/60 flex flex-col justify-between">
                    <div>
                      <div className="flex items-center justify-between mb-3">
                        <div className="flex items-center gap-3">
                          <div className="w-10 h-10 rounded-lg bg-purple-100 text-purple-700 flex items-center justify-center text-lg">
                            <i className="fa-solid fa-rotate-left"></i>
                          </div>
                          <div>
                            <p className="font-bold text-slate-800 text-sm">Bon de retour</p>
                            <p className="text-xs text-slate-500">Restitution & contrôle</p>
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setPreviewModal({
                              title: "Bon de retour / Restitution",
                              templateKey: "shared.return_note.v1",
                              type: "bon_retour",
                            })
                          }
                          className="p-2 text-slate-400 hover:text-purple-600 hover:bg-purple-50 rounded-lg transition-colors cursor-pointer"
                          title="Aperçu du bon de retour"
                        >
                          <i className="fa-solid fa-eye text-base"></i>
                        </button>
                      </div>
                      <p className="text-xs text-slate-600">
                        Constat contradictoire des quantités retournées et de l'état du matériel.
                      </p>
                    </div>
                  </div>

                  {/* 7. Facture de casse */}
                  <div className="border border-slate-200 rounded-xl p-4 bg-slate-50/60 flex flex-col justify-between">
                    <div>
                      <div className="flex items-center justify-between mb-3">
                        <div className="flex items-center gap-3">
                          <div className="w-10 h-10 rounded-lg bg-rose-100 text-rose-700 flex items-center justify-center text-lg">
                            <i className="fa-solid fa-heart-crack"></i>
                          </div>
                          <div>
                            <p className="font-bold text-slate-800 text-sm">Facture casse & pertes</p>
                            <p className="text-xs text-slate-500">Dégradations constatées</p>
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setPreviewModal({
                              title: "Facture de casse et dégradation",
                              templateKey: "titan.breakage_repair_invoice.v1",
                              type: "facture_casse",
                            })
                          }
                          className="p-2 text-slate-400 hover:text-rose-600 hover:bg-rose-50 rounded-lg transition-colors cursor-pointer"
                          title="Aperçu de la facture de casse"
                        >
                          <i className="fa-solid fa-eye text-base"></i>
                        </button>
                      </div>
                      <p className="text-xs text-slate-600">
                        Facture de dédommagement calculée sur la grille officielle des casses.
                      </p>
                    </div>
                  </div>

                  {/* 8. Récépissé remboursement caution */}
                  <div className="border border-slate-200 rounded-xl p-4 bg-slate-50/60 flex flex-col justify-between">
                    <div>
                      <div className="flex items-center justify-between mb-3">
                        <div className="flex items-center gap-3">
                          <div className="w-10 h-10 rounded-lg bg-teal-100 text-teal-700 flex items-center justify-center text-lg">
                            <i className="fa-solid fa-money-bill-transfer"></i>
                          </div>
                          <div>
                            <p className="font-bold text-slate-800 text-sm">Récépissé de caution</p>
                            <p className="text-xs text-slate-500">Remboursement / Solde</p>
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setPreviewModal({
                              title: "Récépissé de remboursement de caution",
                              templateKey: "shared.payment_refund_receipt.v1",
                              type: "recu_remboursement",
                            })
                          }
                          className="p-2 text-slate-400 hover:text-teal-600 hover:bg-teal-50 rounded-lg transition-colors cursor-pointer"
                          title="Aperçu du récépissé de caution"
                        >
                          <i className="fa-solid fa-eye text-base"></i>
                        </button>
                      </div>
                      <p className="text-xs text-slate-600">
                        Attestation officielle de restitution de la caution après clôture sans litige.
                      </p>
                    </div>
                  </div>

                  {/* 9. Avenant */}
                  <div className="border border-slate-200 rounded-xl p-4 bg-slate-50/60 flex flex-col justify-between">
                    <div>
                      <div className="flex items-center justify-between mb-3">
                        <div className="flex items-center gap-3">
                          <div className="w-10 h-10 rounded-lg bg-indigo-100 text-indigo-700 flex items-center justify-center text-lg">
                            <i className="fa-solid fa-pen-to-square"></i>
                          </div>
                          <div>
                            <p className="font-bold text-slate-800 text-sm">Avenant de location</p>
                            <p className="text-xs text-slate-500">Modification contractuelle</p>
                          </div>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setPreviewModal({
                              title: "Avenant au contrat de location",
                              templateKey: "titan.material_amendment.v1",
                              type: "avenant",
                            })
                          }
                          className="p-2 text-slate-400 hover:text-indigo-600 hover:bg-indigo-50 rounded-lg transition-colors cursor-pointer"
                          title="Aperçu de l'avenant"
                        >
                          <i className="fa-solid fa-eye text-base"></i>
                        </button>
                      </div>
                      <p className="text-xs text-slate-600">
                        Modification des dates ou quantités d'articles jusqu'au jour du départ.
                      </p>
                    </div>
                    <div className="pt-2 border-t border-slate-200 mt-2">
                      <button
                        type="button"
                        onClick={openAmendmentWizard}
                        className="w-full py-1.5 px-3 bg-white text-indigo-600 border border-indigo-200 rounded-lg text-xs font-bold shadow-xs hover:bg-indigo-50 transition-colors flex items-center justify-center gap-1.5 cursor-pointer"
                      >
                        <i className="fa-solid fa-plus"></i> Créer un avenant
                      </button>
                    </div>
                  </div>
                </div>

                <DossierCommercialSignatureSection
                  activity="titan"
                  dossierId={draft.id}
                  refreshKey={signatureRefreshKey}
                  onStateMutated={() => setRevisionRefreshKey((value) => value + 1)}
                />
                {canSensitiveWrite && draft.contract_signed_at && (
                  <PreconfirmationRevisionPanel
                    key={`preconfirmation-${draft.id}`}
                    scope="titan"
                    dossierId={draft.id}
                    refreshKey={revisionRefreshKey}
                    onSignatureTargetChanged={() => setSignatureRefreshKey((value) => value + 1)}
                    onRevisionApplied={() => void load()}
                  />
                )}

                {contractWarnings.length > 0 && (
                  <div
                    className="mt-6 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900"
                    role="status"
                  >
                    <p className="font-bold flex items-center gap-2">
                      <i className="fa-solid fa-triangle-exclamation text-amber-600"></i>
                      Informations contractuelles à compléter
                    </p>
                    <p className="mt-1 text-xs">
                      Le contrat reste générable. Complétez ces informations dès que possible.
                    </p>
                    <ul className="mt-2 list-disc space-y-1 pl-5 text-xs">
                      {contractWarnings.map((warning, index) => (
                        <li key={warning.field || warning.code || `warning-${index}`}>
                          {warning.label || warning.message || warning.field || warning.code}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}

            {activeTab === "prep" && (
              <div>
                <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
                  <div>
                    <h4 className="font-bold text-slate-800">Préparation matériel & Magasin</h4>
                    <p className="text-xs text-slate-500">Rassemblement et contrôle avant expédition</p>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => void handleOpenLiveEditor("shared.preparation_sheet.v1", "Bon de préparation matériel (Magasin)")}
                      className="px-3 py-1.5 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 border border-indigo-200 rounded-lg text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-xs"
                      title="Modifier en direct (Google Docs style)"
                    >
                      <i className="fa-solid fa-file-pen"></i>
                      <span>Modifier en direct</span>
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        setPreviewModal({
                          title: "Bon de préparation matériel (Magasin)",
                          templateKey: "shared.preparation_sheet.v1",
                          type: "fiche_preparation",
                        })
                      }
                      className="px-3 py-1.5 bg-white hover:bg-slate-50 text-slate-700 border border-slate-300 rounded-lg text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-xs"
                    >
                      <i className="fa-solid fa-file-lines text-indigo-600"></i>
                      <span>Aperçu Bon de préparation</span>
                    </button>
                    <button
                      type="button"
                      className="px-3 py-1.5 bg-emerald-50 hover:bg-emerald-100 text-emerald-700 border border-emerald-200 rounded-lg text-xs font-bold transition flex items-center gap-1.5 cursor-pointer"
                      onClick={() => onNavigate("stock-preparation")}
                    >
                      <i className="fa-solid fa-check-double"></i>
                      <span>Ouvrir la préparation réelle</span>
                    </button>
                  </div>
                </div>

                <div className="bg-blue-50/70 border border-blue-200 rounded-xl p-4 mb-4 flex justify-between items-center">
                  <div>
                    <span className="text-xs font-bold text-blue-900 block mb-1">Statut actuel</span>
                    <span
                      className={`px-2.5 py-1 rounded-full text-xs font-bold uppercase ${
                        preparationReady ? "bg-emerald-100 text-emerald-700" : "bg-amber-100 text-amber-700"
                      }`}
                    >
                      {preparationReady ? "Prêt à être expédié" : "À préparer en magasin"}
                    </span>
                  </div>
                </div>

                <table className="w-full text-sm text-left border-collapse bg-white rounded-xl overflow-hidden border border-slate-200">
                  <thead>
                    <tr className="bg-slate-100 text-slate-600 text-xs uppercase">
                      <th className="p-3 font-semibold">Article</th>
                      <th className="p-3 font-semibold text-center">Qté demandée</th>
                      <th className="p-3 font-semibold text-center">Qté préparée</th>
                      <th className="p-3 font-semibold text-right">Disponibilité</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {materials.map((m) => (
                      <tr key={m.id} className="hover:bg-slate-50/50">
                        <td className="p-3 font-medium text-slate-800">{m.name}</td>
                        <td className="p-3 text-center font-bold text-slate-900">{m.quantity}</td>
                        <td className="p-3 text-center">
                          <span className="text-slate-500 text-xs">À renseigner dans la préparation réelle</span>
                        </td>
                        <td className="p-3 text-right text-emerald-600 font-semibold text-xs">
                          <i className="fa-solid fa-circle-check mr-1"></i> En stock
                        </td>
                      </tr>
                    ))}
                    {materials.length === 0 && (
                      <tr>
                        <td colSpan={4} className="p-4 text-center text-slate-400 italic">
                          Aucun matériel dans cette réservation.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            )}

            {activeTab === "sortie" && (
              <div>
                <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
                  <div>
                    <h4 className="font-bold text-slate-800">Sortie / Livraison du matériel</h4>
                    <p className="text-xs text-slate-500">
                      {titanDeliveryNoteInstance?.document_reference
                        ? `Bon de livraison réf. ${titanDeliveryNoteInstance.document_reference} • Expédition et décharge`
                        : "Expédition, transport et décharge de livraison"}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {deliveryBlockReason && !hasIssuedTitanDeliveryNote && <p className="text-xs text-slate-700">{deliveryBlockReason}</p>}
                    {titanDeliveryNoteInstance ? (
                      <button
                        type="button"
                        disabled={Boolean(deliveryBlockReason) && !hasIssuedTitanDeliveryNote}
                        title={(!hasIssuedTitanDeliveryNote && deliveryBlockReason) || undefined}
                        onClick={() =>
                          setPreviewModal({
                            title: `Bon de livraison Titan — ${titanDeliveryNoteInstance.document_reference || titanDeliveryNoteInstance.id.slice(0, 8)}`,
                            documentInstanceId: titanDeliveryNoteInstance.id,
                            templateKey: "titan.delivery_note.v1",
                            type: "bon_livraison",
                          })
                        }
                        className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed px-3 py-1.5 bg-cyan-50 hover:bg-cyan-100 text-cyan-800 border border-cyan-300 rounded-lg text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-xs"
                      >
                        <i className="fa-solid fa-file-lines text-cyan-600"></i>
                        <span>BL {titanDeliveryNoteInstance.document_reference ? `(${titanDeliveryNoteInstance.document_reference})` : "prêt"}</span>
                      </button>
                    ) : (
                      <>
                        <button
                          type="button"
                          disabled={Boolean(deliveryBlockReason)}
                          title={deliveryBlockReason ?? undefined}
                          onClick={() =>
                            setPreviewModal({
                              title: "Bon de livraison / Sortie Titan",
                              templateKey: "titan.delivery_note.v1",
                              type: "bon_livraison",
                            })
                          }
                          className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed px-3 py-1.5 bg-white hover:bg-slate-50 text-slate-700 border border-slate-300 rounded-lg text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-xs"
                        >
                          <i className="fa-solid fa-file-lines text-indigo-600"></i>
                          <span>Aperçu Bon de livraison</span>
                        </button>
                        {canGenerateDeliveryNote && (
                          <button
                            type="button"
                            onClick={() => void handleGenerateDeliveryNote()}
                            disabled={actionLoading === "generate-delivery-note" || Boolean(deliveryBlockReason)}
                            className="disabled:grayscale disabled:opacity-50 disabled:cursor-not-allowed px-3 py-1.5 bg-cyan-600 hover:bg-cyan-700 text-white rounded-lg text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-xs"
                          >
                            <i className={`fa-solid ${actionLoading === "generate-delivery-note" ? "fa-spinner fa-spin" : "fa-file-lines"}`}></i>
                            <span>Générer le BL</span>
                          </button>
                        )}
                      </>
                    )}
                    <button
                      type="button"
                      className="px-3 py-1.5 bg-indigo-600 hover:bg-indigo-700 text-white rounded-lg text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-xs"
                      onClick={() => onNavigate("logistics-dispatch")}
                    >
                      <i className="fa-solid fa-truck"></i>
                      <span>Ouvrir le planning sortie</span>
                    </button>
                  </div>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6">
                  <div className="bg-slate-50 p-3.5 rounded-xl border border-slate-200">
                    <label className="block text-xs font-bold text-slate-500 uppercase mb-1">
                      Date de début de location
                    </label>
                    <p className="text-sm font-semibold text-slate-800">{formatDateFr(reservationDate)}</p>
                  </div>
                  <div className="bg-slate-50 p-3.5 rounded-xl border border-slate-200">
                    <label className="block text-xs font-bold text-slate-500 uppercase mb-1">
                      Responsable remise
                    </label>
                    <p className="text-sm text-slate-500">Enregistré lors de la validation logistique</p>
                  </div>
                </div>

                <table className="w-full text-sm text-left mb-6 border border-slate-200 rounded-xl overflow-hidden bg-white">
                  <thead>
                    <tr className="bg-slate-100 text-slate-600 text-xs uppercase">
                      <th className="p-3">Article</th>
                      <th className="p-3 text-center">Qté</th>
                      <th className="p-3">État au départ</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {materials.map((m) => (
                      <tr key={m.id} className="hover:bg-slate-50/50">
                        <td className="p-3 font-medium text-slate-800">{m.name}</td>
                        <td className="p-3 text-center font-bold text-slate-900">{m.quantity}</td>
                        <td className="p-3 text-slate-500 text-xs">Constaté au départ réel</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {activeTab === "retour" && (
              <div className="space-y-6">
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
                  <div>
                    <h4 className="font-bold text-slate-800 text-base flex items-center gap-2">
                      <i className="fa-solid fa-rotate-left text-indigo-600"></i> Retour & Restitution du Matériel Titan
                    </h4>
                    <p className="text-xs text-slate-500 mt-0.5">
                      Contrôle quantitatif et qualitatif au retour avec détection des anomalies
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onNavigate("logistics-returns", `titan:${draft.id}`)}
                      className="px-3.5 py-2 bg-white hover:bg-slate-50 text-slate-700 border border-slate-300 rounded-xl text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-2xs"
                    >
                      <i className="fa-solid fa-truck-ramp-box text-slate-600"></i>
                      <span>Ouvrir dans Retours logistiques</span>
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        setPreviewModal({
                          title: "Bon de retour / Restitution Titan",
                          documentInstanceId: titanReturnNoteInstance?.id,
                          templateKey: "shared.return_note.v1",
                          type: "bon_retour",
                        })
                      }
                      className="px-3.5 py-2 bg-white hover:bg-blue-50 text-blue-700 border border-blue-200 rounded-xl text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-2xs"
                    >
                      <i className="fa-solid fa-eye text-blue-600"></i>
                      <span>Aperçu Bon de retour</span>
                    </button>
                    {!titanReturnNoteInstance && (
                      <button
                        type="button"
                        disabled={actionLoading !== null}
                        onClick={handleGenerateReturnNote}
                        className="flex items-center gap-1.5 rounded-xl bg-blue-600 px-3.5 py-2 font-bold text-white hover:bg-blue-700 disabled:opacity-50 text-xs shadow-sm transition-colors cursor-pointer"
                      >
                        <i className="fa-solid fa-rotate-left"></i> Émettre le Bon
                      </button>
                    )}
                  </div>
                </div>

                {/* Status banner */}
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
                          ? `Validée le ${formatDateFr(currentReturnOp.validated_at || currentReturnOp.created_at || undefined)} — Matériel réintégré en stock.`
                          : `Créée le ${formatDateFr(currentReturnOp.created_at)} — En attente de validation définitive.`}
                      </p>
                    </div>
                    {currentReturnOp.status === "draft" && (
                      <button
                        type="button"
                        disabled={busyOp !== null}
                        onClick={handleValidateReturn}
                        className="flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 font-bold text-white hover:bg-emerald-700 disabled:opacity-50 text-xs shadow-sm transition-colors cursor-pointer"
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
                        Renseignez l'état des matériels ci-dessous et enregistrez pour déverser automatiquement les anomalies vers la casse.
                      </p>
                    </div>
                    <button
                      type="button"
                      disabled={busyOp !== null}
                      onClick={handleCreateReturn}
                      className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 font-bold text-white hover:bg-indigo-700 disabled:opacity-50 text-xs shadow-sm transition-colors cursor-pointer"
                    >
                      <i className="fa-solid fa-floppy-disk"></i> Enregistrer l'opération de retour
                    </button>
                  </div>
                )}

                {/* Return inspection table */}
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
                      {(draft.lines || []).map((line) => {
                        const returnState = returnCheckedItems[line.id] || { returned: line.quantity, status: "conforme" };
                        const opLine = currentReturnOp?.lines?.find((ol) => ol.inventory_item === line.inventory_item_id);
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

            {activeTab === "casse" && (
              <div className="space-y-6">
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
                  <div>
                    <h4 className="font-bold text-slate-800 text-base flex items-center gap-2">
                      <i className="fa-solid fa-heart-crack text-rose-500"></i> Casse & Pertes de Matériel Titan (Grille Tarifaire)
                    </h4>
                    <p className="text-xs text-slate-500 mt-0.5">
                      Règlement et facturation des articles dégradés ou non restitués selon la grille catalogue officielle
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onNavigate("breakage-loss", `titan:${draft.id}`)}
                      className="px-3.5 py-2 bg-white hover:bg-rose-50 text-rose-700 border border-rose-200 rounded-xl text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-2xs"
                    >
                      <i className="fa-solid fa-scale-balanced text-rose-600"></i>
                      <span>Ouvrir le règlement casse réel</span>
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        setPreviewModal({
                          title: "Facture casse & dégradation Titan",
                          documentInstanceId: titanBreakageInvoiceInstance?.id,
                          templateKey: "titan.breakage_repair_invoice.v1",
                          type: "facture_casse",
                        })
                      }
                      className="px-3.5 py-2 bg-white hover:bg-slate-50 text-slate-700 border border-slate-200 rounded-xl text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-2xs"
                    >
                      <i className="fa-solid fa-eye text-slate-600"></i>
                      <span>Aperçu Facture casse</span>
                    </button>
                    {!titanBreakageInvoiceInstance && (
                      <button
                        type="button"
                        disabled={actionLoading !== null}
                        onClick={handleGenerateBreakageInvoice}
                        className="flex items-center gap-1.5 rounded-xl bg-rose-600 px-4 py-2 font-bold text-white hover:bg-rose-700 disabled:opacity-50 text-xs shadow-sm transition-colors cursor-pointer"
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
                            ? `Validé le ${formatDateFr(currentSettlement.validated_at || currentSettlement.created_at || undefined)}.`
                            : `Créé le ${formatDateFr(currentSettlement.created_at)} — En attente de validation.`}
                        </p>
                      </div>
                      <div className="flex items-center gap-2">
                        {currentSettlement.settlement_status === "draft" && (
                          <button
                            type="button"
                            disabled={busyOp !== null}
                            onClick={handleValidateSettlement}
                            className="rounded-xl bg-emerald-600 px-4 py-2 font-bold text-white hover:bg-emerald-700 disabled:opacity-50 text-xs shadow-sm transition-colors cursor-pointer"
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
                    <button
                      type="button"
                      disabled={busyOp !== null}
                      onClick={handleCreateSettlement}
                      className="rounded-xl bg-rose-600 px-4 py-2 font-bold text-white hover:bg-rose-700 disabled:opacity-50 text-xs shadow-sm transition-colors cursor-pointer"
                    >
                      <i className="fa-solid fa-scale-balanced mr-1.5"></i> Créer le règlement
                    </button>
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

                {/* Damage items table with automatic feed from return */}
                {currentSettlement && currentSettlement.lines && currentSettlement.lines.length > 0 ? (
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
                ) : (
                  <div className="rounded-xl border border-slate-200 bg-white p-5 space-y-4">
                    <div className="flex items-center justify-between">
                      <span className="font-bold text-slate-800 text-sm">
                        Articles nécessitant un dédommagement (Alimentation automatique depuis le Retour)
                      </span>
                      <span className="text-sm font-black text-rose-600">Total Casse estimé : {formatMoney(totalDamageCost)}</span>
                    </div>

                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-xs text-slate-700">
                        <thead className="bg-slate-50 font-bold uppercase text-slate-500 border-b border-slate-200">
                          <tr>
                            <th className="py-2.5 px-3">Article</th>
                            <th className="py-2.5 px-3 text-center">Quantité cassée/perdue</th>
                            <th className="py-2.5 px-3 text-right">Tarif catalogue casse (Ar)</th>
                            <th className="py-2.5 px-3 text-right">Total (Ar)</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {(draft.lines || []).map((line) => {
                            const deduction = breakageDeductions[line.id] || {
                              qty: 0,
                              unitCost: getItemBreakagePrice(line.inventory_item_id),
                              notes: "",
                            };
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

            {activeTab === "caution" && (
              <div className="space-y-6">
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
                  <div>
                    <h4 className="font-bold text-slate-800 text-base flex items-center gap-2">
                      <i className="fa-solid fa-money-bill-transfer text-indigo-600"></i> Suivi de la Caution & Restitution
                    </h4>
                    <p className="text-xs text-slate-500 mt-0.5">
                      Imputation automatique des casses sur le dépôt de garantie et restitution du solde
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    {refundReceiptDocId ? (
                      <button
                        type="button"
                        data-testid="preview-refund-receipt-btn"
                        onClick={() =>
                          setPreviewModal({
                            title: "Reçu de Remboursement de Caution",
                            documentInstanceId: refundReceiptDocId,
                            templateKey: "shared.payment_refund_receipt.v1",
                            type: "recu_remboursement",
                          })
                        }
                        className="px-3.5 py-2 bg-white hover:bg-indigo-50 text-indigo-700 border border-indigo-200 rounded-xl text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-2xs"
                      >
                        <i className="fa-solid fa-eye text-indigo-600"></i>
                        <span>Aperçu Reçu de Remboursement</span>
                      </button>
                    ) : refundableCautionBalance > 0 ? (
                      <button
                        type="button"
                        data-testid="generate-refund-receipt-btn"
                        disabled={actionLoading !== null}
                        onClick={handleGenerateRefundReceipt}
                        className="flex items-center gap-1.5 rounded-xl bg-emerald-600 px-3.5 py-2 font-bold text-white hover:bg-emerald-700 disabled:opacity-50 text-xs shadow-sm transition-colors cursor-pointer"
                      >
                        <i className="fa-solid fa-file-invoice-dollar"></i> Émettre Reçu de Remboursement
                      </button>
                    ) : null}
                  </div>
                </div>

                {/* Real-time Financial Reconciliation */}
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                  <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
                    <span className="text-xs font-bold text-slate-500 block uppercase">Caution Déposée (Dépôt)</span>
                    <span className="text-lg font-black text-slate-900 mt-1 block">
                      {formatMoney(cautionPaidAmount > 0 ? cautionPaidAmount : cautionAmount)}
                    </span>
                    <span className="text-[11px] text-slate-500 mt-1 block">
                      {cautionPaidAmount > 0 ? "Caution encaissée en caisse" : `Caution exigible (${formatMoney(cautionAmount)})`}
                    </span>
                  </div>
                  <div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
                    <span className="text-xs font-bold text-slate-500 block uppercase">Déduction Casses & Pertes</span>
                    <span className="text-lg font-black text-rose-600 mt-1 block">− {formatMoney(totalDamageCost)}</span>
                    <span className="text-[11px] text-slate-400 mt-1 block">
                      {currentSettlement ? "Constat validé" : "Estimation automatique selon retour"}
                    </span>
                  </div>
                  <div className={`rounded-xl border p-4 ${
                    totalDamageCost > (cautionPaidAmount > 0 ? cautionPaidAmount : cautionAmount)
                      ? "border-rose-200 bg-rose-50/60"
                      : "border-emerald-200 bg-emerald-50/60"
                  }`}>
                    <span className={`text-xs font-bold block uppercase ${
                      totalDamageCost > (cautionPaidAmount > 0 ? cautionPaidAmount : cautionAmount)
                        ? "text-rose-800"
                        : "text-emerald-800"
                    }`}>
                      {totalDamageCost > (cautionPaidAmount > 0 ? cautionPaidAmount : cautionAmount)
                        ? "Excédent Dû par le Client"
                        : "Solde Caution Restituable"}
                    </span>
                    <span className={`text-lg font-black mt-1 block ${
                      totalDamageCost > (cautionPaidAmount > 0 ? cautionPaidAmount : cautionAmount)
                        ? "text-rose-700"
                        : "text-emerald-700"
                    }`}>
                      {totalDamageCost > (cautionPaidAmount > 0 ? cautionPaidAmount : cautionAmount)
                        ? formatMoney(totalDamageCost - (cautionPaidAmount > 0 ? cautionPaidAmount : cautionAmount))
                        : formatMoney(refundableCautionBalance)}
                    </span>
                    <span className={`text-[11px] mt-1 block ${
                      totalDamageCost > (cautionPaidAmount > 0 ? cautionPaidAmount : cautionAmount)
                        ? "text-rose-600"
                        : "text-emerald-600"
                    }`}>
                      {totalDamageCost > (cautionPaidAmount > 0 ? cautionPaidAmount : cautionAmount)
                        ? "Dégâts supérieurs à la caution déposée"
                        : currentExecution?.refund_obligation?.status === "settled"
                        ? "Restitution soldée"
                        : currentExecution?.refund_obligation?.status === "pending"
                        ? "En attente de paiement"
                        : "À rembourser au client"}
                    </span>
                  </div>
                </div>
              </div>
            )}

            {activeTab === "avenants" && (
              <div data-tutorial="reservation-detail-amend-section" className="rounded-xl border border-indigo-200 bg-indigo-50/50 p-6 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h4 className="font-bold text-indigo-950 text-base">Avenants au contrat de location</h4>
                    <p className="mt-1 text-xs text-indigo-800">
                      Modifications contractuelles des articles, des dates ou des conditions de location.
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() =>
                        setPreviewModal({
                          title: "Avenant au contrat de location Titan",
                          templateKey: "titan.material_amendment.v1",
                          type: "avenant",
                        })
                      }
                      className="px-3 py-1.5 bg-white hover:bg-indigo-50 text-indigo-700 border border-indigo-200 rounded-lg text-xs font-bold transition flex items-center gap-1.5 cursor-pointer shadow-xs"
                    >
                      <i className="fa-solid fa-file-lines text-indigo-600"></i>
                      <span>Aperçu Avenant</span>
                    </button>
                    <button
                      type="button"
                      onClick={openAmendmentWizard}
                      className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-700 transition cursor-pointer shadow-xs flex items-center gap-1.5"
                    >
                      <i className="fa-solid fa-plus"></i>
                      Nouvel avenant Titan
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* ── Hahitantsoa docs view ─────────────────────────────────── */}
      {domain !== "Titan" && (
        <>
          <div className="bg-white rounded-2xl border border-slate-100 p-6 mt-6">
            <h3 className="text-lg font-bold text-slate-800 mb-4">
              Documents du dossier
            </h3>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <button
                onClick={() => setPreviewDoc("proforma")}
                className="border border-slate-200 rounded-lg p-4 flex items-center justify-between hover:border-indigo-300 transition-colors bg-slate-50 text-left"
              >
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded bg-indigo-100 text-indigo-600 flex items-center justify-center text-lg">
                    <i className="fa-solid fa-file-invoice"></i>
                  </div>
                  <div>
                    <p className="font-bold text-slate-800 text-sm">
                      Proforma
                    </p>
                    <p className="text-xs text-slate-500">
                      Généré le {formatDateFr(reservationDate)}
                    </p>
                  </div>
                </div>
                <i className="fa-solid fa-eye text-slate-400 hover:text-indigo-600"></i>
              </button>
              <button
                onClick={() => setPreviewDoc("contrat")}
                className="border border-slate-200 rounded-lg p-4 flex items-center justify-between hover:border-indigo-300 transition-colors bg-slate-50 text-left"
              >
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded bg-amber-100 text-amber-600 flex items-center justify-center text-lg">
                    <i className="fa-solid fa-file-contract"></i>
                  </div>
                  <div>
                    <p className="font-bold text-slate-800 text-sm">
                      Contrat Hahitantsoa
                    </p>
                    <p className="text-xs text-slate-500">
                      Signé par le client
                    </p>
                  </div>
                </div>
                <i className="fa-solid fa-eye text-slate-400 hover:text-amber-600"></i>
              </button>
              <button
                onClick={() => setPreviewDoc("facture")}
                className="border border-slate-200 rounded-lg p-4 flex items-center justify-between hover:border-indigo-300 transition-colors bg-slate-50 text-left"
              >
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded bg-emerald-100 text-emerald-600 flex items-center justify-center text-lg">
                    <i className="fa-solid fa-file-invoice-dollar"></i>
                  </div>
                  <div>
                    <p className="font-bold text-slate-800 text-sm">
                      Facture
                    </p>
                    <p className="text-xs text-slate-500">
                      Règlement final
                    </p>
                  </div>
                </div>
                <i className="fa-solid fa-eye text-slate-400 hover:text-emerald-600"></i>
              </button>
              <button
                className="border border-slate-200 rounded-lg p-4 flex items-center justify-between hover:border-indigo-300 transition-colors bg-slate-50 text-left"
                type="button"
                disabled
              >
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded bg-slate-200 text-slate-500 flex items-center justify-center text-lg">
                    <i className="fa-solid fa-file-signature"></i>
                  </div>
                  <div>
                    <p className="font-bold text-slate-800 text-sm">
                      Avenant
                    </p>
                    <p className="text-xs text-slate-500">Non généré</p>
                  </div>
                </div>
              </button>
              <button
                className="border border-slate-200 rounded-lg p-4 flex items-center justify-between hover:border-indigo-300 transition-colors bg-slate-50 text-left"
                type="button"
                disabled
              >
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded bg-slate-200 text-slate-500 flex items-center justify-center text-lg">
                    <i className="fa-solid fa-truck"></i>
                  </div>
                  <div>
                    <p className="font-bold text-slate-800 text-sm">
                      Bon de livraison / Sortie
                    </p>
                    <p className="text-xs text-slate-500">
                      Généré à la sortie
                    </p>
                  </div>
                </div>
              </button>
              <button
                className="border border-slate-200 rounded-lg p-4 flex items-center justify-between hover:border-indigo-300 transition-colors bg-slate-50 text-left"
                type="button"
                disabled
              >
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded bg-slate-200 text-slate-500 flex items-center justify-center text-lg">
                    <i className="fa-solid fa-rotate-left"></i>
                  </div>
                  <div>
                    <p className="font-bold text-slate-800 text-sm">
                      Bon de retour
                    </p>
                    <p className="text-xs text-slate-500">
                      Généré au retour
                    </p>
                  </div>
                </div>
              </button>
            </div>

            <h4 className="text-sm font-bold text-slate-800 mt-6 mb-4">
              Pièces contractuelles / Annexes du contrat
            </h4>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <button
                onClick={() => setPreviewDoc("annexes")}
                className="border border-slate-200 rounded-lg p-4 flex items-center justify-between hover:border-indigo-300 transition-colors bg-purple-50 text-left border-l-4 border-l-purple-500"
              >
                <div className="flex items-center gap-3">
                  <div className="w-10 h-10 rounded bg-white text-purple-600 flex items-center justify-center text-lg shadow-sm">
                    <i className="fa-solid fa-paperclip"></i>
                  </div>
                  <div>
                    <p className="font-bold text-slate-800 text-sm">
                      Annexes Hahitantsoa
                    </p>
                    <p className="text-xs text-slate-500">
                      Plan, règlement, prix de casse
                    </p>
                  </div>
                </div>
                <i className="fa-solid fa-eye text-slate-400 hover:text-purple-600"></i>
              </button>
              <div className="p-4 flex flex-col justify-center text-sm text-slate-500">
                <span className="font-medium text-slate-600 mb-1">
                  <i className="fa-solid fa-info-circle text-blue-500 mr-1"></i>{" "}
                  Annexes intégrées au contrat Hahitantsoa
                </span>
                Les annexes font partie intégrante des conditions
                générales de location signées.
              </div>
            </div>
          </div>

          {/* ── reservation lines ──────────────────────────────────── */}
          {draft.lines && draft.lines.length > 0 && (
            <div className="bg-white rounded-2xl border border-slate-100 p-6 mt-6">
              <h3 className="text-lg font-bold text-slate-800 mb-4">
                Lignes de réservation
              </h3>
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-xs text-slate-500 uppercase bg-slate-50">
                    <th className="text-left px-4 py-3 rounded-l-lg">
                      Type
                    </th>
                    <th className="text-left px-4 py-3">
                      Désignation
                    </th>
                    <th className="text-center px-4 py-3">Qté</th>
                    <th className="text-right px-4 py-3 rounded-r-lg">
                      Notes
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {draft.lines.map((line) => (
                    <tr
                      key={line.id}
                      className="hover:bg-slate-50"
                    >
                      <td className="px-4 py-3">
                        <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-600 text-xs font-semibold">
                          {line.inventory_item_kind}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-slate-700 font-medium">
                        {line.inventory_item_name}
                      </td>
                      <td className="px-4 py-3 text-center text-slate-600">
                        {line.quantity}
                      </td>
                      <td className="px-4 py-3 text-right text-slate-500 text-xs">
                        {line.notes || "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {/* ── info banner ───────────────────────────────────────────── */}
      <div className="bg-blue-50 border border-blue-200 rounded-xl p-4 flex items-center gap-3 text-sm text-blue-800 mt-6">
        <i className="fa-solid fa-info-circle text-blue-600"></i>
        <strong>Information :</strong> Toute modification après contrat
        passe par avenant.
      </div>

      {/* ── document preview modal ────────────────────────────────── */}
      {showAmendmentForm && domain === "Titan" && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/50"
          onClick={() => setShowAmendmentForm(false)}
        >
          <form
            className="bg-white rounded-2xl shadow-2xl max-w-2xl w-full max-h-[92vh] overflow-y-auto p-6"
            onClick={(event) => event.stopPropagation()}
            onSubmit={handleCreateTitanAmendment}
          >
            <div className="flex items-center justify-between mb-5">
              <div>
                <p className="text-xs font-semibold uppercase tracking-wide text-indigo-600">Titan Rental</p>
                <h3 className="text-xl font-bold text-slate-800">Nouvel avenant Titan</h3>
              </div>
              <button
                type="button"
                className="text-slate-400 hover:text-slate-600"
                onClick={() => setShowAmendmentForm(false)}
                aria-label="Fermer"
              >
                <i className="fa-solid fa-xmark text-xl"></i>
              </button>
            </div>
            {amendmentError && (
              <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800 flex items-center justify-between gap-2 mb-4">
                <div className="flex items-center gap-2">
                  <i className="fa-solid fa-triangle-exclamation text-rose-600 text-sm"></i>
                  <span>{amendmentError}</span>
                </div>
                <button type="button" onClick={() => setAmendmentError(null)} className="text-rose-500 hover:text-rose-700">
                  <i className="fa-solid fa-xmark"></i>
                </button>
              </div>
            )}

            <div className="flex items-center gap-2 mb-6" aria-label="Étapes de l’avenant">
              {amendmentStepTitles.map((title, index) => {
                const stepNumber = index + 1;
                const active = amendmentStep === stepNumber;
                const complete = amendmentStep > stepNumber;
                return (
                  <React.Fragment key={title}>
                    <button
                      type="button"
                      onClick={() => stepNumber <= amendmentStep && setAmendmentStep(stepNumber)}
                      className={`flex items-center gap-2 text-xs font-semibold ${active ? "text-indigo-700" : complete ? "text-emerald-600" : "text-slate-400"}`}
                    >
                      <span className={`flex h-7 w-7 items-center justify-center rounded-full ${active ? "bg-indigo-600 text-white" : complete ? "bg-emerald-100 text-emerald-700" : "bg-slate-100 text-slate-500"}`}>
                        {complete ? <i className="fa-solid fa-check" aria-hidden="true"></i> : stepNumber}
                      </span>
                      <span className="hidden sm:inline">{title}</span>
                    </button>
                    {stepNumber < amendmentStepTitles.length && <div className={`h-px flex-1 ${amendmentStep > stepNumber ? "bg-emerald-300" : "bg-slate-200"}`}></div>}
                  </React.Fragment>
                );
              })}
            </div>

            {amendmentStep === 1 && (
              <div className="space-y-5">
                <div>
                  <h4 className="text-lg font-bold text-slate-800">Pourquoi modifier le contrat ?</h4>
                  <p className="mt-1 text-sm text-slate-500">Décrivez la demande du client avant de choisir les éléments à modifier.</p>
                </div>
                <label className="block text-sm font-medium text-slate-700" htmlFor="amendment-reason">
                  Motif de l’avenant <span className="text-rose-600">*</span>
                  <input
                    id="amendment-reason"
                    required
                    value={amendmentReason}
                    onChange={(event) => setAmendmentReason(event.target.value)}
                    className="mt-1 w-full border border-slate-300 rounded-lg p-2.5 text-sm"
                    placeholder="Ex. modification des articles loués"
                  />
                </label>
                <label className="block text-sm font-medium text-slate-700" htmlFor="amendment-notes">
                  Détails complémentaires
                  <textarea
                    id="amendment-notes"
                    value={amendmentNotes}
                    onChange={(event) => setAmendmentNotes(event.target.value)}
                    className="mt-1 w-full border border-slate-300 rounded-lg p-2.5 text-sm min-h-24"
                    placeholder="Précisions à faire apparaître dans l’avenant"
                  />
                </label>
              </div>
            )}

            {amendmentStep === 2 && (
              <div className="space-y-5">
                <div>
                  <h4 className="text-lg font-bold text-slate-800">Période de location</h4>
                  <p className="mt-1 rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm text-slate-600">
                    Les dates du dossier sont conservées par l’avenant. Les articles et les conditions commerciales peuvent être ajustés à l’étape suivante.
                  </p>
                </div>
              </div>
            )}

            {amendmentStep === 3 && (
              <div className="space-y-5">
                <div>
                  <h4 className="text-lg font-bold text-slate-800">Modifier les articles loués</h4>
                  <p className="mt-1 text-sm text-slate-500">Ajustez les quantités ou ajoutez des articles du catalogue. La disponibilité sera revalidée lors de l’enregistrement.</p>
                </div>

                {/* Existing lines */}
                <div>
                  <span className="text-xs font-bold uppercase text-slate-600 block mb-2">Articles actuels de la réservation :</span>
                  {draft?.lines && draft.lines.length > 0 ? (
                    <div className="space-y-2 border border-slate-200 rounded-xl p-3 max-h-56 overflow-y-auto bg-white">
                      {draft.lines.map((line) => {
                        const qty = amendmentQuantities[line.id] !== undefined ? amendmentQuantities[line.id] : line.quantity;
                        return (
                          <div key={line.id} className="flex items-center justify-between gap-3 rounded-lg border-b border-slate-100 py-2.5 text-sm text-slate-700 last:border-0">
                            <div className="flex-1 min-w-0">
                              <span className="font-medium text-slate-900 block truncate">{line.inventory_item_name}</span>
                              <span className="text-xs text-slate-400">Actuel : {line.quantity} | Tarif : {formatMoney(line.unit_rental_price)}</span>
                            </div>
                            <div className="flex items-center gap-2">
                              <button
                                type="button"
                                onClick={() => setAmendmentQuantities(prev => ({ ...prev, [line.id]: Math.max(0, qty - 1) }))}
                                className="h-7 w-7 rounded border border-slate-300 bg-slate-50 font-bold hover:bg-slate-100 flex items-center justify-center text-slate-700"
                              >
                                -
                              </button>
                              <input
                                aria-label={`Quantité ${line.inventory_item_name}`}
                                type="number"
                                min="0"
                                value={qty}
                                onChange={(event) => setAmendmentQuantities((current) => ({
                                  ...current,
                                  [line.id]: Math.max(0, Number(event.target.value) || 0),
                                }))}
                                className="w-16 border border-slate-300 rounded-lg p-1 text-center font-bold text-slate-900"
                              />
                              <button
                                type="button"
                                onClick={() => setAmendmentQuantities(prev => ({ ...prev, [line.id]: qty + 1 }))}
                                className="h-7 w-7 rounded border border-slate-300 bg-slate-50 font-bold hover:bg-slate-100 flex items-center justify-center text-slate-700"
                              >
                                +
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  ) : <p className="rounded-lg bg-amber-50 p-4 text-sm text-amber-800">Aucun article actif dans cette réservation.</p>}
                </div>

                {/* Added lines */}
                {amendmentAddedLines.length > 0 && (
                  <div>
                    <span className="text-xs font-bold uppercase text-slate-600 block mb-2">Nouveaux articles ajoutés :</span>
                    <div className="space-y-2 border border-emerald-200 bg-emerald-50/40 rounded-xl p-3 max-h-48 overflow-y-auto">
                      {amendmentAddedLines.map((added, idx) => (
                        <div key={added.inventory_item_id} className="flex items-center justify-between gap-3 rounded-lg border-b border-emerald-100 py-2 text-sm text-slate-700 last:border-0">
                          <div className="flex-1 min-w-0">
                            <span className="font-semibold text-slate-900 block truncate">{added.inventory_item_name}</span>
                            <span className="text-xs text-slate-400">{formatMoney(added.unit_rental_price)} / unité</span>
                          </div>
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              onClick={() => setAmendmentAddedLines(lines => lines.map((l, i) => i === idx ? { ...l, quantity: Math.max(1, l.quantity - 1) } : l))}
                              className="h-7 w-7 rounded border border-slate-300 bg-white font-bold hover:bg-slate-50 flex items-center justify-center text-slate-700"
                            >
                              -
                            </button>
                            <span className="w-8 text-center font-bold text-slate-900">{added.quantity}</span>
                            <button
                              type="button"
                              onClick={() => setAmendmentAddedLines(lines => lines.map((l, i) => i === idx ? { ...l, quantity: l.quantity + 1 } : l))}
                              className="h-7 w-7 rounded border border-slate-300 bg-white font-bold hover:bg-slate-50 flex items-center justify-center text-slate-700"
                            >
                              +
                            </button>
                            <button
                              type="button"
                              onClick={() => setAmendmentAddedLines(lines => lines.filter((_, i) => i !== idx))}
                              className="ml-2 text-rose-600 hover:text-rose-800 text-xs font-bold"
                            >
                              <i className="fa-solid fa-trash"></i>
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Catalog Search & Addition */}
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-2.5">
                  <span className="text-xs font-bold text-slate-700 uppercase block">Ajouter des articles du catalogue d'inventaire :</span>

                  {/* Category Pills */}
                  <div className="flex flex-wrap gap-1.5">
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
                        onClick={() => setTitanCatalogCategory(c.key)}
                        className={`px-2.5 py-1 rounded-lg text-xs font-bold transition-colors ${
                          titanCatalogCategory === c.key
                            ? "bg-indigo-600 text-white shadow-xs"
                            : "bg-white border border-slate-200 text-slate-600 hover:bg-slate-100"
                        }`}
                      >
                        {c.label}
                      </button>
                    ))}
                  </div>

                  <input
                    type="text"
                    value={catalogSearch}
                    onChange={(e) => setCatalogSearch(e.target.value)}
                    placeholder="Rechercher un article Titan (nom, référence, catégorie)..."
                    className="w-full rounded-lg border border-slate-300 bg-white p-2 text-xs"
                  />

                  {catalogItems.length > 0 && (
                    <div className="rounded-xl border border-slate-200 bg-white max-h-48 overflow-y-auto divide-y divide-slate-100">
                      {catalogItems
                        .filter(item => {
                          const q = catalogSearch.trim().toLowerCase();
                          const matchesSearch = !q || item.name.toLowerCase().includes(q) || (item.description && item.description.toLowerCase().includes(q)) || item.kind?.toLowerCase().includes(q);
                          const itemCat = (item.section || item.kind || "").toLowerCase();
                          const itemName = item.name.toLowerCase();
                          let matchesCat = true;
                          if (titanCatalogCategory === "furniture") {
                            matchesCat = itemCat.includes("furniture") || itemCat.includes("mobilier") || item.kind === "material" || itemName.includes("table") || itemName.includes("chaise") || itemName.includes("fauteuil");
                          } else if (titanCatalogCategory === "tableware") {
                            matchesCat = itemCat.includes("tableware") || itemCat.includes("vaisselle") || item.kind === "article" || itemName.includes("verre") || itemName.includes("assiette") || itemName.includes("couvert");
                          } else if (titanCatalogCategory === "linen") {
                            matchesCat = itemCat.includes("linen") || itemCat.includes("nappe") || itemCat.includes("textile") || itemName.includes("nappe") || itemName.includes("serviette");
                          } else if (titanCatalogCategory === "tent") {
                            matchesCat = itemCat.includes("tent") || itemCat.includes("tente") || itemCat.includes("structure") || itemName.includes("tente") || itemName.includes("chapiteau");
                          } else if (titanCatalogCategory === "pack") {
                            matchesCat = item.kind === "material_pack" || itemName.includes("pack");
                          }
                          return matchesSearch && matchesCat;
                        })
                        .map(item => {
                          const isAlreadyInDraft = (draft?.lines || []).some(l => l.inventory_item_id === item.id);
                          const isAlreadyAdded = amendmentAddedLines.some(l => l.inventory_item_id === item.id);
                          return (
                            <div key={item.id} className="flex items-center justify-between p-2.5 text-xs hover:bg-slate-50 gap-2">
                              <div className="min-w-0">
                                <span className="font-bold text-slate-900 block truncate">{item.name}</span>
                                <div className="flex items-center gap-2 mt-0.5">
                                  <span className="text-indigo-700 font-semibold">{formatMoney(item.rental_price || 0)} / jour</span>
                                  <span className="text-slate-400">Stock: {item.stock_summary?.available_stock ?? item.reported_inventory_quantity ?? "Dispo"}</span>
                                </div>
                              </div>
                              <button
                                type="button"
                                onClick={() => {
                                  if (!isAlreadyAdded) {
                                    setAmendmentAddedLines(prev => [
                                      ...prev,
                                      {
                                        inventory_item_id: item.id,
                                        inventory_item_name: item.name,
                                        inventory_item_kind: (item.kind as any) || "material",
                                        quantity: 1,
                                        unit_rental_price: Number(item.rental_price) || 0,
                                        notes: "",
                                      }
                                    ]);
                                  }
                                }}
                                disabled={isAlreadyInDraft || isAlreadyAdded}
                                className="shrink-0 px-2.5 py-1 bg-indigo-50 text-indigo-700 hover:bg-indigo-100 rounded text-xs font-bold disabled:opacity-40"
                              >
                                {isAlreadyInDraft ? "Déjà dans la liste" : isAlreadyAdded ? "Ajouté" : "+ Ajouter"}
                              </button>
                            </div>
                          );
                        })}
                    </div>
                  )}
                </div>
              </div>
            )}

            {amendmentStep === 4 && (
              <div className="space-y-4">
                <div>
                  <h4 className="text-lg font-bold text-slate-800">Vérifier l’avenant</h4>
                  <p className="mt-1 text-sm text-slate-500">Vérifiez les changements avant de générer le document.</p>
                </div>
                <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 rounded-xl bg-slate-50 p-4 text-sm">
                  <div><dt className="font-semibold text-slate-500">Motif</dt><dd className="text-slate-800">{amendmentReason || "Non renseigné"}</dd></div>
                  <div><dt className="font-semibold text-slate-500">Période</dt><dd className="text-slate-800">Inchangée</dd></div>
                  <div className="sm:col-span-2">
                    <dt className="font-semibold text-slate-500">Articles</dt>
                    <dd className="text-slate-800">
                      {draft?.lines?.filter(l => (amendmentQuantities[l.id] ?? l.quantity) > 0).length ?? 0} ligne(s) existante(s) + {amendmentAddedLines.length} ligne(s) ajoutée(s)
                    </dd>
                  </div>
                  {amendmentNotes && <div className="sm:col-span-2"><dt className="font-semibold text-slate-500">Détails</dt><dd className="whitespace-pre-wrap text-slate-800">{amendmentNotes}</dd></div>}
                </dl>
              </div>
            )}

            <div className="flex justify-between gap-3 mt-7 pt-5 border-t border-slate-200">
              <button
                type="button"
                className="px-4 py-2 border border-slate-300 rounded-lg text-sm"
                onClick={() => setShowAmendmentForm(false)}
              >
                Annuler
              </button>
              <div className="flex gap-3">
                {amendmentStep > 1 && (
                  <button type="button" className="px-4 py-2 text-slate-600 rounded-lg text-sm font-medium hover:bg-slate-100" onClick={() => setAmendmentStep((current) => current - 1)}>
                    <i className="fa-solid fa-arrow-left mr-2" aria-hidden="true"></i>Retour
                  </button>
                )}
                {amendmentStep < 4 ? (
                  <button type="button" className="px-4 py-2 bg-indigo-600 text-white rounded-lg text-sm font-medium disabled:opacity-60" onClick={goToNextAmendmentStep} disabled={amendmentStep === 1 && !amendmentReason.trim()}>
                    Continuer<i className="fa-solid fa-arrow-right ml-2" aria-hidden="true"></i>
                  </button>
                ) : (
                  <>
                  {amendmentStep === 4 && documentInstances.some((doc) => doc.contract_revision?.state === "effective") && (
                    <label className="flex items-center gap-2 text-sm">
                      <input type="checkbox" checked={correctiveAmendment}
                        onChange={(event) => setCorrectiveAmendment(event.target.checked)} />
                      Préparer un avenant correctif après facturation ou sortie
                    </label>
                  )}
                  <button type="submit" disabled={actionLoading === "amendment"} className="px-4 py-2 bg-indigo-600 text-white rounded-lg text-sm font-medium disabled:opacity-60">
                    {actionLoading === "amendment" ? "Génération…" : "Générer l’avenant"}
                  </button>
                  </>
                )}
              </div>
            </div>
          </form>
        </div>
      )}

      {/* ── Document Preview Modal (Artifact or Live Authentic Draft Preview) ── */}
      {(previewModal || previewDoc) && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4 backdrop-blur-xs animate-fade-in">
          <div className="relative flex h-[90vh] w-full max-w-5xl flex-col rounded-2xl bg-white shadow-2xl overflow-hidden">
            <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4 bg-slate-50 shrink-0">
              <h3 className="text-base font-bold text-slate-900 flex items-center gap-2">
                <i className="fa-solid fa-file-lines text-indigo-600"></i>
                <span>
                  {previewModal?.title ||
                    (previewDoc === "proforma"
                      ? "Devis / Facture Proforma"
                      : previewDoc === "contrat"
                        ? "Contrat de location Titan"
                        : previewDoc === "facture"
                          ? "Facture définitive"
                          : previewDoc === "fiche_preparation"
                            ? "Bon de préparation matériel"
                            : previewDoc === "bon_livraison"
                              ? "Bon de livraison / Sortie"
                              : previewDoc === "bon_retour"
                                ? "Bon de retour / Restitution"
                                : previewDoc === "facture_casse"
                                  ? "Facture de casse et dégradation"
                                  : previewDoc === "recu_remboursement"
                                    ? "Récépissé de remboursement de caution"
                                    : previewDoc === "avenant"
                                      ? "Avenant au contrat de location"
                                      : previewDoc === "recu_paiement"
                                        ? "Reçu de versement"
                                        : "Aperçu du document")}
                </span>
              </h3>
              <div className="flex items-center gap-2">
                {((previewModal?.type === "proforma" || previewDoc === "proforma") &&
                  !draft.contract_signed_at &&
                  !titanContractInstance &&
                  draftStatus !== "confirmed") && (
                  <button
                    type="button"
                    onClick={() => {
                      setPreviewModal(null);
                      setPreviewDoc(null);
                      onNavigate("reservation-new", `edit-titan/${draft.id}`);
                    }}
                    className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-700 transition-colors shadow-xs cursor-pointer"
                  >
                    <i className="fa-solid fa-pen-to-square"></i>
                    <span>Modifier le devis</span>
                  </button>
                )}
                {previewModal?.templateKey === "shared.preparation_sheet.v1" && (
                  <button
                    type="button"
                    onClick={() => {
                      const tKey = previewModal.templateKey!;
                      const tTitle = previewModal.title || "Bon de préparation matériel";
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
                  className="flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-bold text-white hover:bg-slate-800 disabled:opacity-50 disabled:cursor-not-allowed transition-colors shadow-xs cursor-pointer"
                >
                  <i className="fa-solid fa-print"></i> Imprimer
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setPreviewModal(null);
                    setPreviewDoc(null);
                  }}
                  className="rounded-lg p-2 text-slate-400 hover:bg-slate-200 hover:text-slate-700 transition-colors cursor-pointer"
                  title="Fermer"
                >
                  <i className="fa-solid fa-xmark text-lg"></i>
                </button>
              </div>
            </div>
            <div className="flex-1 overflow-auto p-6 bg-slate-100/50">
              {isUnpaidInvoicePreview && (
                <div className="mb-4 rounded-xl bg-amber-50 border border-amber-300 p-3.5 text-xs text-amber-900 font-semibold flex items-center gap-2.5 shadow-2xs">
                  <i className="fa-solid fa-lock text-amber-600 text-sm shrink-0"></i>
                  <span>Aperçu verrouillé : ce dossier présente un solde restant de {formatMoney(remainingAmount)}. La facture définitive et son impression officielle ne seront débloquées qu'après règlement intégral.</span>
                </div>
              )}
              {previewModal?.type === "recu_paiement" ? (
                <DocumentPreview type="recu_paiement" domain="titan" reservationDraftId={draft.id} documentInstanceId={previewModal.documentInstanceId} />
              ) : previewModal?.documentInstanceId ? (
                <DocumentArtifactPreviewPanel documentInstanceId={previewModal.documentInstanceId} />
              ) : previewArtifact ? (
                <DocumentArtifactPreviewPanel documentInstanceId={previewArtifact.id} />
              ) : (
                <DocumentPreview
                  domain="titan"
                  reservationDraftId={draft.id}
                  template={{ templateKey: previewModal?.templateKey }}
                  type={previewModal?.type || (previewDoc === "contrat" ? "contrat" : previewDoc || undefined)}
                />
              )}
            </div>
          </div>
        </div>
      )}

      {/* ── Payment Registration & Real-Time Receipt Modal ───────────── */}
      {showPaymentModal && draft && (
        <PaymentRegistrationModal
          isOpen={showPaymentModal}
          onClose={() => setShowPaymentModal(false)}
          domain="titan"
          draftId={draft.id}
          draftReference={draft.public_reference || `TITAN-${draft.id.slice(0, 8)}`}
          proformaReference={
            documentInstances.find((d) => d.document_type === "proforma")?.document_reference ||
            draft.public_reference
          }
          customerName={draft.customer_display_name || displayName || "Client"}
          customerPhone={customer?.phone}
          customerAddress={customer?.address}
          eventDateLabel={
            draft.start_at && draft.end_at
              ? `${formatDateFr(draft.start_at)} au ${formatDateFr(draft.end_at)}`
              : undefined
          }
          totalAmount={safeAmount}
          paidAmount={paidAmount}
          requiredDepositAmount={requiredDepositAmount}
          cautionAmount={cautionAmount}
          existingPayments={payments}
          onPaymentRecorded={handlePaymentRecorded}
          initialAmount={depositAmount || undefined}
          initialPaymentKind={paymentModalInitialKind}
        />
      )}

      {/* ── toast ─────────────────────────────────────────────────── */}
      {toast && (
        <div
          className={`fixed bottom-6 right-6 px-6 py-3 rounded-xl shadow-lg font-medium animate-fade-in z-50 ${
            toast.type === "success"
              ? "bg-emerald-600 text-white"
              : toast.type === "warning"
                ? "bg-amber-500 text-white"
                : toast.type === "error"
                  ? "bg-red-600 text-white"
                  : "bg-slate-800 text-white"
          }`}
        >
          {toast.message}
        </div>
      )}

      {/* ── Conflict Arbitration & Rescheduling Modal ────────────────── */}
      <DraftConflictResolutionModal
        isOpen={showConflictModal}
        onClose={() => setShowConflictModal(false)}
        event={conflictModalTarget}
        initialTab={conflictModalTab}
        onResolved={load}
      />

      {/* ── Edit Reference Modal ────────────────────────────────────── */}
      {showEditRefModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <div className="w-full max-w-md rounded-2xl bg-white dark:bg-slate-900 p-6 shadow-2xl border border-slate-200 dark:border-slate-800 space-y-4 animate-in fade-in zoom-in-95">
            <div className="flex items-center justify-between">
              <h3 className="text-lg font-bold text-slate-900 dark:text-slate-100 flex items-center gap-2">
                <i className="fa-solid fa-pen-to-square text-indigo-600"></i>
                Modifier le numéro de référence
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
              <strong> proforma, contrat, bons de livraison et de retour, fiches de préparation, factures, reçus de paiement</strong> et <strong>journal d'audit</strong>.
            </p>

            <form onSubmit={handleUpdateReference} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-slate-700 dark:text-slate-300 uppercase mb-1">
                  Nouvelle référence (ex: 050/2026)
                </label>
                <input
                  type="text"
                  value={editRefInput}
                  onChange={(e) => setEditRefInput(e.target.value)}
                  placeholder="ex: 050/2026"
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

      {/* ── Proforma Version History Modal ──────────────────────────── */}
      <ProformaVersionHistoryModal
        isOpen={showProformaHistoryModal}
        onClose={() => setShowProformaHistoryModal(false)}
        summary={proformaHistory}
        onPreviewVersion={(version) => {
          setShowProformaHistoryModal(false);
          setPreviewModal({
            title: `Devis / Facture Proforma Titan — ${version.versionLabel} (${version.reference})`,
            documentInstanceId: version.id,
            templateKey: version.instance.template_key || "titan.proforma.v1",
            type: "proforma",
          });
        }}
        onCreateNewRevision={handleCreateProformaRevision}
        isCreatingRevision={actionLoading === "create-proforma-revision"}
        isConfirmed={hasAppliedContract}
        domain="titan"
      />

      {/* ── Document Live Editor Modal ───────────────────────────────── */}
      {liveEditorState && (
        <DocumentLiveEditorModal
          isOpen={liveEditorState.isOpen}
          onClose={() => setLiveEditorState(null)}
          documentInstanceId={liveEditorState.documentInstanceId}
          title={liveEditorState.title}
          templateKey={liveEditorState.templateKey}
          onSaved={(updated) => {
            setDocumentInstances((prev) =>
              prev.map((d) => (d.id === updated.id ? updated : d)),
            );
            showToast("Document modifié et PDF synchronisé avec succès.", "success");
          }}
        />
      )}
    </div>
  );
}
