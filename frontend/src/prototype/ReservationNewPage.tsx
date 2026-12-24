import { computeMultiPackPricing, expandPackageDemand, findInsufficientPackageComponent, type SelectedPackageRef } from "./reservationPackageCapacity";
import { MultiPackSelector } from "../features/materialPacks/MultiPackSelector";
import { validateWizardSnapshot } from "./wizardSnapshot";
import { WizardServerRecovery } from "./wizardServerRecovery";
import { getWizardSessions, getWizardSession, downloadWizardFile } from "../api";
import type { WizardSessionMetadata, WizardWrite, WizardDraftPayload } from "../api";
import React, { useState, useEffect, useRef, useCallback } from "react";
import { saveDraftFiles, readDraftFiles, clearDraftFiles } from "./wizardDraftFiles";
import { AvailabilityDatePicker, parseAndNormalizeDate } from "../components/AvailabilityDatePicker";
import { DocumentPreviewDispatcher } from "../documents/document-preview-dispatcher";
import OfficialPaymentReceipt from "./OfficialPaymentReceipt";
import BareRentalCompositionEditor from "./BareRentalCompositionEditor";
import { calculateTitanCautionAmount } from "../utils";
import {
  getReservationDraftDocumentInstances,
  getCustomers,
  getHahitantsoaVenues,
  getHahitantsoaServices,
  getHahitantsoaCommercialTerms,
  getTitanClosedDays,
  getInventoryItems,
  getMaterialPackages,
  getReservationAvailableItemPreviews,
  createReservationDraft,
  updateReservationDraft,
  getReservationDraft,
  createReservationDraftDocumentInstance,
  generateReservationDraftDocumentInstance,
  generateReservationDraftDocumentInstancePdf,
  createHahitantsoaEventDraft,
  updateHahitantsoaEventDraft,
  getHahitantsoaEventDraft,
  createHahitantsoaEventDraftDocumentInstance,
  getHahitantsoaEventDraftDocumentInstances,
  generateHahitantsoaEventDraftDocumentInstance,
  generateHahitantsoaEventDraftDocumentInstancePdf,
  convertProformaToContract,
  getContractWorkflow,
  prepareInitialContractProposal,
  createCustomer,
  updateCustomer,
  convertProspectToClient,
  uploadAttachment,
  getPayments,
  getHahitantsoaEventDraftPayments,
  previewNextPublicReference,
} from "../api";
import type {
  BareRentalCompositionItem,
  CustomerCreatePayload,
  Customer,
  HahitantsoaVenue,
  HahitantsoaService,
  ReservationAvailableItemPreview,
  InventoryItem,
  InventoryItemKind,
  MaterialPackage,
  TitanClosedDay,
  HahitantsoaCommercialTerms,
  HahitantsoaDurationOption,
  HahitantsoaEventType,
} from "../types";

export const HAHITANTSOA_EVENT_TYPE_TO_CHOICE: Record<string, HahitantsoaEventType> = {
  "Mariage": "wedding",
  "Fiançailles": "engagement",
  "Mariage civil": "civil_wedding",
  "Baptême": "baptism",
  "Anniversaire": "birthday",
  "Réception privée": "reception",
  "Séminaire": "seminar",
  "Corporate": "corporate",
  "Conférence": "conference",
  "Atelier / Formation": "workshop",
  "Fête familiale": "family",
  "Autre": "other",
};

export function toHahitantsoaEventType(eventType?: string): HahitantsoaEventType | undefined {
  if (!eventType) return undefined;
  if (eventType in HAHITANTSOA_EVENT_TYPE_TO_CHOICE) {
    return HAHITANTSOA_EVENT_TYPE_TO_CHOICE[eventType];
  }
  const validChoices: HahitantsoaEventType[] = [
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
  ];
  if (validChoices.includes(eventType as HahitantsoaEventType)) {
    return eventType as HahitantsoaEventType;
  }
  return "other";
}

// Business labels used by the reservation form. All selectable data comes from the API.
const HAHITANTSOA_EVENT_TYPES = [
  "Fiançailles", "Mariage civil", "Mariage", "Baptême", "Anniversaire", "Réception privée", "Séminaire",
  "Corporate", "Conférence", "Atelier / Formation", "Fête familiale", "Autre"
];
const HAHITANTSOA_RENTAL_TYPES = [
  "Location nue",
  "Location + logistique",
];
const HAHITANTSOA_DURATION_OPTIONS = [
  { key: "day", label: "Fête de jour : Sortie J-J à 20:00", endTime: "20:00" },
  { key: "night_1", label: "Utilisation de nuit Option 1 : Arrêt de fête 21:00 / Sortie J-J à 22:30", endTime: "22:30" },
  { key: "night_2", label: "Utilisation de nuit Option 2 : Arrêt de fête 00:00 / Sortie J+1 à 03:30", endTime: "03:30" },
] as const;
const HAHITANTSOA_DEFAULT_DEPOSIT = 1000000;
const HAHITANTSOA_LOGISTICS_DEPOSIT = 1500000;
const HAHITANTSOA_DEFAULT_CAUTION = 500000;
const HAHITANTSOA_BASE_SPACE_RENTAL = 6500000;
const HAHITANTSOA_EXCESS_GUEST_RATE = 5000;
const TITAN_DEPOSIT_THRESHOLD = 200000;
const TITAN_SMALL_RENTAL_DEPOSIT = 100000;
const TITAN_LARGE_RENTAL_DEPOSIT_RATE = 0.5;
const TITAN_DEFAULT_ADVANCE_RATE = 0.25;
const TITAN_BALANCE_DUE_DAYS_BEFORE_PICKUP = 5;
const TITAN_TRANSPORT_REQUIREMENT = "Un véhicule fourgon est exigé pour le transport des matériels.";
const TITAN_MOVEMENT_MODES = ["Livraison par Titan", "Prélèvement par le client"];

function formatDateFr(dateStr: string | undefined): string {
  if (!dateStr || parseAndNormalizeDate(dateStr) !== dateStr) return "Date non renseignée";
  try {
    const [year, month, day] = dateStr.split("-").map(Number);
    const months = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."];
    return `${day} ${months[month - 1]} ${year}`;
  } catch {
    return dateStr;
  }
}

function formatMoney(amount: number | string | undefined | null): string {
  return `${(Number(amount) || 0).toLocaleString("fr-FR")} Ar`;
}

export function calculateHahitantsoaPaymentSchedule(totalAmount: number, depositAmount: number, eventDate: string) {
  const remaining = Math.max(0, totalAmount - depositAmount);
  const firstInstallment = Math.round((remaining / 2) * 100) / 100;
  const secondInstallment = Math.round((remaining - firstInstallment) * 100) / 100;
  const date = parseAndNormalizeDate(eventDate) === eventDate ? new Date(`${eventDate}T12:00:00Z`) : null;
  const firstDue = date ? new Date(date) : null;
  const secondDue = date ? new Date(date) : null;
  if (firstDue) firstDue.setUTCMonth(firstDue.getUTCMonth() - 1);
  if (secondDue) secondDue.setUTCDate(secondDue.getUTCDate() - 10);
  return {
    depositAmount,
    remaining,
    firstInstallment,
    secondInstallment,
    firstDue: firstDue ? formatIsoDate(firstDue) : "",
    secondDue: secondDue ? formatIsoDate(secondDue) : "",
  };
}

function toTimezoneAwareIso(date: string, time: string): string {
  // The backend requires an aware datetime. The form stores the entered wall-clock
  // value, and the application contract treats it as UTC until a timezone selector
  // is introduced.
  return `${date}T${time}:00Z`;
}

function reservationPeriodError(startDate: string, startTime: string, endDate: string, endTime: string): string | null {
  const validDate = (value: string) => Boolean(value) && parseAndNormalizeDate(value) === value;
  if (!validDate(startDate) || !validDate(endDate) || !/^\d{2}:\d{2}$/.test(startTime) || !/^\d{2}:\d{2}$/.test(endTime)) return "Renseignez des dates et heures valides pour la réservation.";
  const start = Date.parse(toTimezoneAwareIso(startDate, startTime));
  const end = Date.parse(toTimezoneAwareIso(endDate, endTime));
  return !Number.isFinite(start) || !Number.isFinite(end) || end <= start ? "La fin de la réservation doit être postérieure à son début." : null;
}

function calendarDate(date: Date): string {
  if (!Number.isFinite(date.getTime())) return "";
  return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, "0"), String(date.getDate()).padStart(2, "0")].join("-");
}

function formatIsoDate(date: Date): string {
  return calendarDate(date);
}

function titanOpenDay(date: Date, direction: -1 | 1, closedDates: Set<string>): Date {
  const result = new Date(date);
  while (result.getDay() === 0 || closedDates.has(formatIsoDate(result))) {
    result.setDate(result.getDate() + direction);
  }
  return result;
}

function titanMovementDate(date: string, offset: -1 | 1, closedDates: Set<string>): string {
  const result = new Date(`${date}T12:00:00Z`);
  result.setUTCDate(result.getUTCDate() + offset);
  const openDay = titanOpenDay(result, offset, closedDates);
  return formatIsoDate(openDay);
}

// Local view model for the API-backed customer data.
interface Client {
  id: string;
  initials: string;
  name: string;
  email: string;
  phone: string;
  type: "Particulier" | "Entreprise";
  status: "Prospect" | "Client" | "Inactif";
  colorClass: string;
  address: string;
  civilite?: string;
  birthDate?: string;
  birthPlace?: string;
  idType?: string;
  idNumber?: string;
  idIssueDate?: string;
  idIssuePlace?: string;
  idDuplicataDate?: string;
  idDuplicataPlace?: string;
  nif?: string;
  stat?: string;
  rcs?: string;
  repFirstName?: string;
  repRole?: string;
  notes?: string;
}

function mapCustomerToClient(c: Customer): Client {
  const partyLabel = c.party_type === "company" ? "Entreprise" : "Particulier";
  const statusLabel: "Prospect" | "Client" | "Inactif" =
    c.lifecycle_status === "client" ? "Client" : c.lifecycle_status === "prospect" ? "Prospect" : "Inactif";
  const colorClass = statusLabel === "Client"
    ? "bg-emerald-100 text-emerald-700"
    : statusLabel === "Prospect"
      ? "bg-indigo-100 text-indigo-700"
      : "bg-slate-100 text-slate-500";
  const displayName = c.display_name || "Sans nom";
  return {
    id: c.id,
    initials: displayName.substring(0, 2).toUpperCase(),
    name: displayName,
    phone: c.phone || "",
    email: c.email || "",
    type: partyLabel,
    status: statusLabel,
    colorClass,
    address: c.address || "",
    civilite: c.civilite || "",
    birthDate: c.birth_date || "",
    birthPlace: c.birth_place || "",
    idType: c.id_type || "",
    idNumber: c.id_number || "",
    idIssueDate: c.id_issue_date || "",
    idIssuePlace: c.id_issue_place || "",
    idDuplicataDate: c.id_duplicata_date || "",
    idDuplicataPlace: c.id_duplicata_place || "",
    nif: c.nif || "",
    stat: c.stat || "",
    rcs: c.rcs || "",
    repFirstName: c.representative_name || "",
    repRole: c.representative_role || "",
    notes: c.notes || "",
  };
}

// Map API available item preview to catalog-compatible shape
interface CatalogItem {
  id: string;
  name: string;
  category: string;
  available: number;
  price: number;
  kind: InventoryItemKind;
  quantitative?: boolean;
}
function mapPreviewToCatalogItem(
  p: ReservationAvailableItemPreview,
  inventoryItem?: InventoryItem,
): CatalogItem {
  const stock = inventoryItem?.stock_summary;
  return {
    id: p.inventory_item_id,
    name: inventoryItem?.name || p.inventory_item_name,
    category: inventoryItem?.section || inventoryItem?.kind || p.inventory_item_kind,
    available: p.available_quantity !== undefined
      ? Math.min(p.available_quantity, stock?.available_stock ?? p.available_quantity)
      : stock?.available_stock ?? inventoryItem?.reported_inventory_quantity ?? 0,
    quantitative: p.available_quantity !== undefined || stock?.reservation_basis === "quantity",
    price: Number(inventoryItem?.rental_price ?? 0),
    kind: inventoryItem?.kind || p.inventory_item_kind,
  };
}

interface ReservationNewPageProps {
  currentUserId?: string;
  onNavigate: (scope: any, param?: string) => void;
  param?: string;
}

type PathType = "client_first" | "domain_first" | null;
type DomainType = "hahitantsoa" | "titan" | null;

function isReservationClientParam(param?: string): boolean {
  if (!param || param === "hahitantsoa" || param === "titan") return false;
  return (
    !param.startsWith("quote/") &&
    !param.startsWith("prospect-proforma-") &&
    !param.startsWith("catalog-prep|") &&
    !param.startsWith("edit-titan/") &&
    !param.startsWith("edit-hahitantsoa/")
  );
}

type ProspectProformaEmission = {
  domain: Exclude<DomainType, null>;
  draftId?: string;
  requiredDepositAmount?: number;
  documentId?: string;
  htmlGenerated: boolean;
  documentPdfGenerated?: boolean;
  needsRevision?: boolean;
  revisionKey?: string;
  revisionSourceId?: string;
  previousDocumentId?: string;
};

interface NewClientData {
  name: string;
  phone: string;
  email: string;
  additionalEmails: string[];
  additionalPhones: string[];
  type: "Particulier" | "Entreprise";
  notes: string;
  civilite?: "Monsieur" | "Madame" | "";
  birthDate?: string;
  birthPlace?: string;
  idType?: "CIN" | "Passeport";
  idNumber?: string;
  idIssueDate?: string;
  idIssuePlace?: string;
  idDuplicataDate?: string;
  idDuplicataPlace?: string;
  address?: string;
  nif?: string;
  stat?: string;
  rcs?: string;
  repFirstName?: string;
  repRole?: string;
}

interface HahitantsoaDetails {
  bareRentalComposition?: BareRentalCompositionItem[];
  eventType: string;
  eventTypeOther?: string;
  date: string;
  venue: string;
  guests: string;
  remarks: string;
  startDate: string;
  startTime: string;
  endDate: string;
  endTime: string;
  rentalType: string;
  durationOption: HahitantsoaDurationOption;
  packageId?: string;
  
  mariageGroomName?: string;
  mariageBrideName?: string;
  mariageReferentName?: string;
  
  fiancaillesPerson1?: string;
  fiancaillesPerson2?: string;
  
  baptemeChildName?: string;
  baptemeParentName?: string;
  baptemeDate?: string;
  
  otherReferentName?: string;
  
  venuePrice: number;
  logisticsPrice: number;
  packageMode?: 'package' | 'free';
}

interface TitanDetails {
  period: string;
  startDate: string;
  startTime: string;
  endDate: string;
  endTime: string;
  pickupDate: string;
  returnDate: string;
  remarks: string;
  usageType: string;
  usageTypeOther: string;
  
  destinationName: string;
  destinationAddress: string;
  destinationCity: string;
  destinationLandmark: string;
  destinationAccessNote: string;
  destinationContactName: string;
  destinationContactPhone: string;
  destinationLat: string;
  destinationLng: string;

  movementMode: string;
  deliveryTime: string;
  returnTime: string;
  deliveryAddress: string;
  pickupTime: string;
  clientReturnTime: string;
  vehicleType: string;
  transportPerson: string;
  advanceRate: number;
}

export function resolveHahitantsoaEventName(
  details: HahitantsoaDetails,
  fallbackCustomerName?: string,
  company = false,
): string {
  if (details.eventType === "Mariage" && !company) {
    const groom = details.mariageGroomName?.trim();
    const bride = details.mariageBrideName?.trim();
    if (groom && bride) return `${groom} & ${bride}`;
    if (groom) return groom;
    if (bride) return bride;
  } else if (details.eventType === "Fiançailles") {
    const p1 = details.fiancaillesPerson1?.trim();
    const p2 = details.fiancaillesPerson2?.trim();
    if (p1 && p2) return `${p1} & ${p2}`;
    if (p1) return p1;
    if (p2) return p2;
  } else if (details.eventType === "Baptême") {
    const child = details.baptemeChildName?.trim();
    if (child) return child;
  }
  const otherRef = details.otherReferentName?.trim();
  if (otherRef) return otherRef;
  const eventTypeOther = details.eventTypeOther?.trim();
  if (eventTypeOther) return eventTypeOther;
  if (fallbackCustomerName?.trim()) return fallbackCustomerName.trim();
  return details.eventType?.trim() || "Événement Hahitantsoa";
}

const formatHahitantsoaNotes = (details: HahitantsoaDetails) => {
  const parts: string[] = [];
  if (details.eventType === "Autre" && details.eventTypeOther?.trim()) {
    parts.push(`[Type d'événement: ${details.eventTypeOther.trim()}]`);
  }
  if (details.remarks?.trim()) {
    parts.push(details.remarks.trim());
  }
  if (details.guests?.trim()) {
    parts.push(`(${details.guests.trim()} pax)`);
  }
  return parts.length > 0 ? parts.join(" ") : undefined;
};

interface PaymentData {
  method: string;
  amount: string;
  percent: string;
}

interface RecordedPayment {
  id: string;
  amount: number;
  method: string;
  receiptDocumentId?: string | null;
}

interface Attachment {
  id: string;
  name: string;
  category: string;
  label?: string;
  file?: File;
  uploadedId?: string;
}

type DedicatedAttachmentCategory = "CIN" | "Passeport" | "NIF" | "STAT" | "RCS";

function AttachmentMiniPreview({ attachment }: { attachment: Attachment }) {
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    if (!attachment.file || !attachment.file.type.startsWith("image/")) {
      setUrl(null);
      return;
    }
    const nextUrl = URL.createObjectURL(attachment.file);
    setUrl(nextUrl);
    return () => URL.revokeObjectURL(nextUrl);
  }, [attachment.file]);

  return (
    <span className="flex h-12 w-12 shrink-0 items-center justify-center overflow-hidden rounded-md border border-slate-200 bg-white text-[10px] font-bold uppercase text-slate-500" aria-label={`Aperçu de ${attachment.name}`}>
      {url ? <img src={url} alt="" className="h-full w-full object-cover" /> : attachment.file?.type === "application/pdf" ? "PDF" : "Fichier"}
    </span>
  );
}

interface SelectedMaterial {
  id: string;
  name: string;
  price: number;
  quantity: number;
}

export interface SelectedService {
  id: string;
  name: string;
  price: number;
  quantity?: number;
  unit_label?: string;
  category?: string;
  pricing_type?: string;
  image_url?: string;
}

export function formatHahitantsoaServiceNotes(services: SelectedService[]): string | undefined {
  if (!services || services.length === 0) return undefined;
  return services
    .map((service) => {
      const name = (service.name || "").trim();
      const qty = service.quantity && service.quantity > 1 ? ` (x${service.quantity})` : "";
      const price = typeof service.price === "number" && !isNaN(service.price) ? ` - ${service.price} Ar` : "";
      return `${name}${qty}${price}`;
    })
    .join("\n");
}

export function parseHahitantsoaServiceNotes(notes: string | undefined): SelectedService[] {
  if (!notes || !notes.trim()) return [];
  return notes
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean)
    .map((line, idx) => {
      let name = line;
      let qty = 1;
      let price = 0;
      const priceMatch = name.match(/-\s*([0-9\s.,]+)\s*Ar$/i);
      if (priceMatch) {
        price = Number(priceMatch[1].replace(/\s/g, "").replace(",", ".")) || 0;
        name = name.slice(0, priceMatch.index).trim();
      }
      const qtyMatch = name.match(/\(x(\d+)\)$/i);
      if (qtyMatch) {
        qty = parseInt(qtyMatch[1], 10) || 1;
        name = name.slice(0, qtyMatch.index).trim();
      }
      return {
        id: `parsed-service-${idx}`,
        name,
        price,
        quantity: qty,
      };
    });
}

export interface EditingDraftContext {
  isEditing: boolean;
  draftId: string;
  domain: DomainType;
  publicReference: string;
  loading: boolean;
  error: string | null;
}


export interface ReservationTotals {
  venueAndLogisticsTotal: number;
  packageTotal: number;
  packageAdjustedTotal: number;
  complementaryMaterialsTotal: number;
  materialsTotal: number;
  servicesTotal: number;
  deliveryTotal: number;
  durationTotal: number;
  subTotalAmount: number;
  discountAmount: number;
  totalAmount: number;
}

export function calculateReservationTotals({
  domain,
  hDetails,
  selectedMaterials,
  selectedPackages = [],
  selectedServices,
  packages,
  catalog,
  deliveryFee,
  discountValue,
  discountIsPercentage,
}: {
  domain: DomainType;
  hDetails: Pick<HahitantsoaDetails, "rentalType" | "venuePrice" | "logisticsPrice" | "packageMode" | "packageId">;
  selectedMaterials: SelectedMaterial[];
  selectedPackages?: SelectedPackageRef[];
  selectedServices: SelectedService[];
  packages: MaterialPackage[];
  catalog: CatalogItem[];
  deliveryFee: string;
  discountValue: number;
  discountIsPercentage: boolean;
}): ReservationTotals {
  const servicesTotal = selectedServices.reduce((sum, service) => sum + service.price, 0);
  const parsedDeliveryFee = Number(deliveryFee);
  const deliveryTotal = domain === "titan" && Number.isFinite(parsedDeliveryFee) ? parsedDeliveryFee : 0;
  const durationTotal = 0;
  const venueAndLogisticsTotal = domain === "hahitantsoa"
    ? (hDetails.venuePrice || 0) + (hDetails.rentalType === "Location + logistique" ? (hDetails.logisticsPrice || 0) : 0)
    : 0;

  const selectedById = new Map(selectedMaterials.map((material) => [material.id, material]));
  const selectedPackage = domain === "hahitantsoa" && hDetails.packageMode === "package" && hDetails.packageId
    ? packages.find((pkg) => pkg.id === hDetails.packageId)
    : undefined;

  let packageTotal = 0;
  let packageDeltaTotal = 0;
  let complementaryMaterialsTotal = 0;
  if (selectedPackages.length > 0) {
    const multi = computeMultiPackPricing({
      selectedPackages,
      packages,
      individualMaterials: selectedMaterials,
    });
    packageTotal = multi.packageSubtotal;
    complementaryMaterialsTotal = multi.complementarySubtotal;
  } else if (selectedPackage) {
    packageTotal = selectedPackage.price;
    packageDeltaTotal = selectedPackage.lines.reduce((sum, packageLine) => {
      const selected = selectedById.get(packageLine.inventory_item);
      const itemPrice = selected?.price ?? catalog.find((item) => item.id === packageLine.inventory_item)?.price ?? 0;
      return sum + ((selected?.quantity ?? 0) - packageLine.quantity) * itemPrice;
    }, 0);
    complementaryMaterialsTotal = selectedMaterials
      .filter((material) => !selectedPackage.lines.some((line) => line.inventory_item === material.id))
      .reduce((sum, material) => sum + material.price * material.quantity, 0);
  } else {
    complementaryMaterialsTotal = selectedMaterials.reduce((sum, material) => sum + material.price * material.quantity, 0);
  }

  const materialsTotal = packageDeltaTotal + complementaryMaterialsTotal;
  const packageAdjustedTotal = packageTotal + packageDeltaTotal;
  const subTotalAmount = venueAndLogisticsTotal + packageTotal + materialsTotal + servicesTotal + deliveryTotal + durationTotal;
  const rawDiscount = discountIsPercentage ? subTotalAmount * (discountValue / 100) : discountValue;
  const discountAmount = Math.min(subTotalAmount, Math.max(0, rawDiscount));

  return {
    venueAndLogisticsTotal,
    packageTotal,
    packageAdjustedTotal,
    complementaryMaterialsTotal,
    materialsTotal,
    servicesTotal,
    deliveryTotal,
    durationTotal,
    subTotalAmount,
    discountAmount,
    totalAmount: Math.max(0, subTotalAmount - discountAmount),
  };
}



export default function ReservationNewPage({ onNavigate, param, currentUserId }: ReservationNewPageProps) {
  // State
  const draftKey = (currentUserId ? `prototypeReservationDraft:${currentUserId}` : "prototypeReservationDraft") + (param?.startsWith("edit-") ? `:${param}` : "");
  const recoveryRef = useRef<WizardServerRecovery | null>(null);
  const wizardRootRef = useRef<HTMLDivElement>(null);
  const [serverSessions, setServerSessions] = useState<WizardSessionMetadata[]>([]);
  const [recoveryStatus, setRecoveryStatus] = useState("Secours local : sauvegarde serveur en attente.");
  const [recoveryConflict, setRecoveryConflict] = useState(false);
  const [checkingRecovery, setCheckingRecovery] = useState(true);
  const snapshotRef = useRef<Record<string, unknown>>({});
  const draftClosedRef = useRef(false);
  const draftInitializingRef = useRef(false);
  const routeRequestRef = useRef(0);
  const restoredRouteRef = useRef(false);
  const [draftWarning, setDraftWarning] = useState("");
  const [restoringDraft, setRestoringDraft] = useState(false);
  const [path, setPath] = useState<PathType>(null);
  const [step, setStep] = useState<number>(0);
  const [maxReachedStep, setMaxReachedStep] = useState<number>(0);
  const [isEditingClient, setIsEditingClient] = useState(false);
  const createdClientIdRef = useRef<string | null>(null);
  const customerCreationKeyRef = useRef<string | null>(null);
  const lastOfferRef = useRef<string | null>(null);
  const [showDraftPrompt, setShowDraftPrompt] = useState(false);
  const [toast, setToast] = useState<{ message: string; type: 'success' | 'info' | 'error' | 'warning' } | null>(null);
  
  const showToastMsg = (message: string, type: 'success' | 'info' | 'error' | 'warning' = 'info') => {
    setToast({ message, type });
    setTimeout(() => setToast(null), 3000);
  };

  const [showVenueSelector, setShowVenueSelector] = useState(false);

  // ---- API-backed data ----
  const [apiCustomers, setApiCustomers] = useState<Customer[]>([]);
  const [apiVenues, setApiVenues] = useState<HahitantsoaVenue[]>([]);
  const [apiServices, setApiServices] = useState<HahitantsoaService[]>([]);
  const [apiPackages, setApiPackages] = useState<MaterialPackage[]>([]);
  const [availableCatalogItems, setAvailableCatalogItems] = useState<CatalogItem[]>([]);
  const [loadingClients, setLoadingClients] = useState(true);
  const [loadingVenues, setLoadingVenues] = useState(true);
  const [loadingServices, setLoadingServices] = useState(true);
  const [loadingPackages, setLoadingPackages] = useState(true);
  const [hahitantsoaTerms, setHahitantsoaTerms] = useState<HahitantsoaCommercialTerms | null>(null);
  const [errorHahitantsoaTerms, setErrorHahitantsoaTerms] = useState<string | null>(null);
  const [loadingCatalog, setLoadingCatalog] = useState(false);
  const [errorClients, setErrorClients] = useState<string | null>(null);
  const [errorVenues, setErrorVenues] = useState<string | null>(null);
  const [errorServices, setErrorServices] = useState<string | null>(null);
  const [errorPackages, setErrorPackages] = useState<string | null>(null);
  const [errorCatalog, setErrorCatalog] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [issuedProspectProformaId, setIssuedProspectProformaId] = useState<string | null>(null);
  const [prospectProformaEmission, setProspectProformaEmission] = useState<ProspectProformaEmission | null>(null);
  const [documentReference, setDocumentReference] = useState("");
  const [serverDraftSaving, setServerDraftSaving] = useState(false);
  const navigationSavingRef = useRef(false);
  const [discountValue, setDiscountValue] = useState<number>(0);
  const [discountIsPercentage, setDiscountIsPercentage] = useState<boolean>(true);
  const [discountReason, setDiscountReason] = useState<string>("");
  const [editingDraftContext, setEditingDraftContext] = useState<EditingDraftContext>({
    isEditing: false,
    draftId: "",
    domain: null,
    publicReference: "",
    loading: false,
    error: null,
  });
  const [showSummaryBreakdown, setShowSummaryBreakdown] = useState(false);

  const [hDetails, setHDetails] = useState<HahitantsoaDetails>({ eventType: "", eventTypeOther: "", date: "", venue: "Salle des fêtes + jardin", guests: "", remarks: "", startDate: "", startTime: "08:00", endDate: "", endTime: "20:00", rentalType: "Location nue", durationOption: "day", venuePrice: HAHITANTSOA_BASE_SPACE_RENTAL, logisticsPrice: 0 });

  const fetchVenues = useCallback(() => {
    setLoadingVenues(true);
    return getHahitantsoaVenues()
      .then(data => {
        setApiVenues(data);
        setErrorVenues(null);
        const foundDefault = data.find(v => (v.is_default || v.isDefault) && v.type === 'location_event' && v.active)
          || data.find(v => (v.is_default || v.isDefault) && v.active)
          || data.find(v => v.type === 'location_event' && v.active);
        if (foundDefault) {
          setHDetails((current) => (current.venue === "Salle des fêtes + jardin" || !current.venue)
            ? { ...current, venue: foundDefault.name }
            : current);
        }
      })
      .catch(err => {
        setErrorVenues(err?.message || "Erreur de chargement des locaux");
      })
      .finally(() => {
        setLoadingVenues(false);
      });
  }, []);

  const fetchCommercialTerms = useCallback(() => {
    return getHahitantsoaCommercialTerms()
      .then((terms) => {
        setHahitantsoaTerms(terms);
        setHDetails(current => current.bareRentalComposition === undefined ? { ...current, bareRentalComposition: terms.bare_rental_composition } : current);
        setErrorHahitantsoaTerms(null);
        setHDetails((current) => current.venuePrice === HAHITANTSOA_BASE_SPACE_RENTAL
          ? { ...current, venuePrice: Number(terms.base_space_rental_amount) }
          : current);
      })
      .catch(err => {
        setErrorHahitantsoaTerms(err?.message || "Les tarifs officiels Hahitantsoa sont indisponibles.");
      });
  }, []);

  // Derived: mapped clients (API Customer → local Client format)
  const clients: Client[] = apiCustomers.map(mapCustomerToClient);
  // Derived: mapped venues
  const venues: HahitantsoaVenue[] = apiVenues;
  const defaultVenue = venues.find(v => (v.is_default || v.isDefault) && v.type === "location_event" && v.active)
    || venues.find(v => (v.is_default || v.isDefault) && v.active)
    || venues.find(v => v.type === "location_event" && v.active);
  const defaultVenueName = defaultVenue?.name || "Salle des fêtes + jardin";
  // Derived: mapped catalog items
  const catalog: CatalogItem[] = availableCatalogItems;
  // Derived: mapped services (API → local format)
  const hahitantsoaServices: HahitantsoaService[] = apiServices;
  const packages = apiPackages.filter((pkg) => pkg.is_active);

  // ---- Fetch clients, venues, services on mount ----
  useEffect(() => {
    let cancelled = false;
    setLoadingClients(true);
    getCustomers()
      .then(data => { if (!cancelled) { setApiCustomers(data); setErrorClients(null); } })
      .catch(err => { if (!cancelled) setErrorClients(err?.message || "Erreur de chargement des clients"); })
      .finally(() => { if (!cancelled) setLoadingClients(false); });

    fetchVenues();

    setLoadingServices(true);
    getHahitantsoaServices()
      .then(data => { if (!cancelled) { setApiServices(data); setErrorServices(null); } })
      .catch(err => { if (!cancelled) setErrorServices(err?.message || "Erreur de chargement des services"); })
      .finally(() => { if (!cancelled) setLoadingServices(false); });
    setLoadingPackages(true);
    getMaterialPackages()
      .then(data => { if (!cancelled) { setApiPackages(data); setErrorPackages(null); } })
      .catch(err => { if (!cancelled) setErrorPackages(err?.message || "Erreur de chargement des packages"); })
      .finally(() => { if (!cancelled) setLoadingPackages(false); });

    fetchCommercialTerms();

    return () => { cancelled = true; };
  }, [fetchVenues, fetchCommercialTerms]);

  const [clientMode, setClientMode] = useState<"existing" | "new">("existing");
  const [selectedClientId, setSelectedClientId] = useState<string>("");
  const [clientSearchStr, setClientSearchStr] = useState<string>("");
  const [newClient, setNewClient] = useState<NewClientData>({ name: "", phone: "", email: "", additionalEmails: [], additionalPhones: [], type: "Particulier", notes: "", civilite: "", idType: "CIN" });
  
  const [domain, setDomain] = useState<DomainType>(null);

  // Custom dossier/proforma reference states
  const [customPublicReference, setCustomPublicReference] = useState("");
  const [useCustomReference, setUseCustomReference] = useState(false);
  const [previewReference, setPreviewReference] = useState("");

  useEffect(() => {
    let cancelled = false;
    const targetBrand = domain === "hahitantsoa" ? "hahitantsoa" : "titan";
    previewNextPublicReference(targetBrand)
      .then((res) => {
        if (!cancelled && res?.next_reference) {
          setPreviewReference(res.next_reference);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [domain]);
  const hahitantsoaBaseSpaceRental = Number(hahitantsoaTerms?.base_space_rental_amount ?? HAHITANTSOA_BASE_SPACE_RENTAL);
  const hahitantsoaIncludedGuests = Number(hahitantsoaTerms?.included_guest_count ?? 250);
  const hahitantsoaExcessGuestAmount = Number(hahitantsoaTerms?.excess_guest_amount ?? HAHITANTSOA_EXCESS_GUEST_RATE);
  const hahitantsoaSpaceRentalAmount = (hDetails.venuePrice || hahitantsoaBaseSpaceRental)
    + (hDetails.rentalType === "Location + logistique" ? (hDetails.logisticsPrice || 0) : 0)
    + Math.max(Number(hDetails.guests || 0) - hahitantsoaIncludedGuests, 0) * hahitantsoaExcessGuestAmount;
  const hahitantsoaDepositAmount = hDetails.rentalType === "Location + logistique"
    ? Number(hahitantsoaTerms?.logistics_deposit_amount ?? HAHITANTSOA_LOGISTICS_DEPOSIT)
    : Number(hahitantsoaTerms?.bare_deposit_amount ?? HAHITANTSOA_DEFAULT_DEPOSIT);
  const hahitantsoaCautionAmount = Number(hahitantsoaTerms?.caution_amount ?? HAHITANTSOA_DEFAULT_CAUTION);
  const [tDetails, setTDetails] = useState<TitanDetails>({ 
    period: "", startDate: "", startTime: "08:00", endDate: "", endTime: "22:00", pickupDate: "", returnDate: "", remarks: "",
    usageType: "Mariage", usageTypeOther: "", 
    destinationName: "", destinationAddress: "", destinationCity: "", destinationLandmark: "", destinationAccessNote: "", destinationContactName: "", destinationContactPhone: "", destinationLat: "", destinationLng: "", 
    movementMode: "Livraison par Titan", deliveryTime: "", returnTime: "", deliveryAddress: "",
    pickupTime: "", clientReturnTime: "", vehicleType: "", transportPerson: "", advanceRate: TITAN_DEFAULT_ADVANCE_RATE
  });
  
  const [deliveryModifiedManually, setDeliveryModifiedManually] = useState(false);
  const [returnModifiedManually, setReturnModifiedManually] = useState(false);
  const [showResuggest, setShowResuggest] = useState(false);
  const [lastCalculatedDelivery, setLastCalculatedDelivery] = useState({ date: "", time: "" });
  const [lastCalculatedReturn, setLastCalculatedReturn] = useState({ date: "", time: "" });
  const [titanClosedDays, setTitanClosedDays] = useState<TitanClosedDay[]>([]);

  useEffect(() => {
    const controller = new AbortController();
    getTitanClosedDays(undefined, controller.signal)
      .then(setTitanClosedDays)
      .catch(() => setTitanClosedDays([]));
    return () => controller.abort();
  }, []);
  
  const [selectedMaterials, setSelectedMaterials] = useState<SelectedMaterial[]>([]);
  const [selectedPackages, setSelectedPackages] = useState<SelectedPackageRef[]>([]);
  const [selectedServices, setSelectedServices] = useState<SelectedService[]>([]);
  const [serviceCategoryFilter, setServiceCategoryFilter] = useState<string>("all");
  const [serviceSearch, setServiceSearch] = useState("");
  const [deliveryFee, setDeliveryFee] = useState<string>("");

  const [payment, setPayment] = useState<PaymentData>({ method: "Espèces", amount: "", percent: (TITAN_DEFAULT_ADVANCE_RATE * 100).toString() });
  
  const [proformaValidity, setProformaValidity] = useState<number>(15);
  const [proformaGenerated, setProformaGenerated] = useState(false);
  const [, setPaymentDone] = useState(false);
  const [recordedPayments, setRecordedPayments] = useState<RecordedPayment[]>([]);
  const [contractPreviewTab, setContractPreviewTab] = useState<"contract" | "discharge">("contract");
  const depositRecordingKeyRef = useRef<string | null>(null);
  const [clientAttachments, setClientAttachments] = useState<Attachment[]>([]);
  const [dedicatedAttachments, setDedicatedAttachments] = useState<Partial<Record<DedicatedAttachmentCategory, Attachment[]>>>({});
  const [paymentAttachments, setPaymentAttachments] = useState<Attachment[]>([]);

  const isProspectProforma = param?.startsWith('prospect-proforma-') || false;

  // ---- Fetch available catalog items when date range is set (for catalog step) ----
  useEffect(() => {
    const startAt = domain === 'hahitantsoa'
      ? (hDetails.startDate && hDetails.startTime ? toTimezoneAwareIso(hDetails.startDate, hDetails.startTime) : '')
      : (tDetails.startDate && tDetails.startTime ? toTimezoneAwareIso(tDetails.startDate, tDetails.startTime) : '');
    const endAt = domain === 'hahitantsoa'
      ? (hDetails.endDate && hDetails.endTime ? toTimezoneAwareIso(hDetails.endDate, hDetails.endTime) : '')
      : (tDetails.endDate && tDetails.endTime ? toTimezoneAwareIso(tDetails.endDate, tDetails.endTime) : '');

    const details = domain === "hahitantsoa" ? hDetails : tDetails;
    if (!domain || reservationPeriodError(details.startDate, details.startTime, details.endDate, details.endTime)) {
      setAvailableCatalogItems([]); setLoadingCatalog(false); setErrorCatalog(null); return;
    }

    const controller = new AbortController();
    setLoadingCatalog(true);
    setErrorCatalog(null);
    Promise.all([
      getReservationAvailableItemPreviews(startAt, endAt, controller.signal),
      getInventoryItems(controller.signal, false, { startAt, endAt }),
    ])
      .then(([previews, inventoryItems]) => {
        if (!controller.signal.aborted) {
          const inventoryById = new Map(inventoryItems.map(item => [item.id, item]));
          const items = previews
            .filter(preview => domain !== "hahitantsoa" || preview.inventory_item_kind !== "material_pack")
            .map(preview => mapPreviewToCatalogItem(
              preview,
              inventoryById.get(preview.inventory_item_id),
            ));
          const seen = new Set(items.map(item => item.id));
          // A shared reference without residual capacity remains visible but disabled.
          for (const item of inventoryItems) {
            if (seen.has(item.id) || item.stock_summary?.reservation_basis !== "quantity") continue;
            items.push({
              id: item.id,
              name: item.name,
              category: item.section || item.kind,
              available: 0, // no positive preview for this period: never infer capacity
              price: Number(item.rental_price ?? 0),
              kind: item.kind,
              quantitative: true,
            });
          }
          setAvailableCatalogItems(items);
        }
      })
      .catch(err => {
        if (!controller.signal.aborted) {
          setErrorCatalog(err?.message || "Erreur de chargement du catalogue");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingCatalog(false);
      });
    return () => controller.abort();
  }, [domain, hDetails.startDate, hDetails.startTime, hDetails.endDate, hDetails.endTime, tDetails.startDate, tDetails.startTime, tDetails.endDate, tDetails.endTime]);

  const applyParamRouting = (targetParam: string | undefined) => {
    const requestId = ++routeRequestRef.current;
    if (targetParam && (targetParam.startsWith('edit-titan/') || targetParam.startsWith('edit-hahitantsoa/'))) {
      const isTitan = targetParam.startsWith('edit-titan/');
      const draftId = targetParam.split('/')[1];
      const targetDomain: DomainType = isTitan ? 'titan' : 'hahitantsoa';

      setEditingDraftContext({
        isEditing: true,
        draftId,
        domain: targetDomain,
        publicReference: '',
        loading: true,
        error: null,
      });

      setPath('client_first');
      setDomain(targetDomain);
      setClientMode('existing');

      if (isTitan) {
        getReservationDraft(draftId)
          .then((draft) => {
            if (requestId !== routeRequestRef.current) return;
            draftInitializingRef.current = false;
            if (draft.status !== 'draft' || draft.contract_signed_at !== null) {
              const errMsg = draft.status === 'confirmed'
                ? "Ce dossier Titan est déjà confirmé. Les modifications directes sont interdites : veuillez utiliser un avenant officiel."
                : "Ce dossier Titan est signé, non modifiable ou son état de signature n’a pas pu être vérifié. Consultez le dossier enregistré.";
              setEditingDraftContext(prev => ({ ...prev, loading: false, error: errMsg }));
              showToastMsg(errMsg, 'error');
              return;
            }
            setSelectedClientId(draft.customer_id);
            const sDate = draft.start_at ? draft.start_at.slice(0, 10) : "";
            const sTime = draft.start_at && draft.start_at.includes("T") ? draft.start_at.split("T")[1].slice(0, 5) : "08:00";
            const eDate = draft.end_at ? draft.end_at.slice(0, 10) : "";
            const eTime = draft.end_at && draft.end_at.includes("T") ? draft.end_at.split("T")[1].slice(0, 5) : "22:00";

            setTDetails(prev => ({
              ...prev,
              startDate: sDate,
              startTime: sTime,
              endDate: eDate,
              endTime: eTime,
              period: sDate && eDate ? `${sDate} au ${eDate}` : "",
              remarks: draft.notes || "",
            }));

            if (draft.delivery_fee) {
              setDeliveryFee(String(Math.round(Number(draft.delivery_fee))));
            }

            if (draft.discount_amount && Number(draft.discount_amount) > 0) {
              setDiscountValue(Number(draft.discount_amount));
              setDiscountIsPercentage(false);
              setDiscountReason(draft.discount_reason || "");
            }

            const materials: SelectedMaterial[] = (draft.lines || []).map(line => ({
              id: line.inventory_item_id,
              name: line.inventory_item_name,
              price: Number(line.unit_rental_price || 0),
              quantity: line.quantity,
            }));
            setSelectedMaterials(materials);

            setProspectProformaEmission({
              domain: 'titan',
              draftId: draft.id,
              htmlGenerated: false,
              needsRevision: true,
            });
            setDocumentReference(draft.public_reference);

            setEditingDraftContext({
              isEditing: true,
              draftId: draft.id,
              domain: 'titan',
              publicReference: draft.public_reference,
              loading: false,
              error: null,
            });

            setStep(3);
            setMaxReachedStep(7);
          })
          .catch((err) => {
            if (requestId !== routeRequestRef.current) return;
            draftInitializingRef.current = false;
            const msg = err?.message || "Impossible de charger le dossier Titan.";
            setEditingDraftContext(prev => ({ ...prev, loading: false, error: msg }));
            showToastMsg(msg, 'error');
          });
      } else {
        getHahitantsoaEventDraft(draftId)
          .then((draft) => {
            if (requestId !== routeRequestRef.current) return;
            draftInitializingRef.current = false;
            if (draft.status !== 'draft' || draft.prerequisite_status?.contract?.marker_present !== false || draft.prerequisite_status?.contract?.truth_present !== false) {
              const errMsg = "Ce dossier Hahitantsoa est déjà signé, non modifiable ou son état de signature n’a pas pu être vérifié. Consultez le dossier et utilisez un avenant officiel si nécessaire.";
              setEditingDraftContext(prev => ({ ...prev, loading: false, error: errMsg }));
              showToastMsg(errMsg, 'error');
              return;
            }
            setSelectedClientId(draft.customer_id);
            const sDate = draft.start_at ? draft.start_at.slice(0, 10) : "";
            const sTime = draft.start_at && draft.start_at.includes("T") ? draft.start_at.split("T")[1].slice(0, 5) : "08:00";
            const eDate = draft.end_at ? draft.end_at.slice(0, 10) : "";
            const eTime = draft.end_at && draft.end_at.includes("T") ? draft.end_at.split("T")[1].slice(0, 5) : "20:00";

            setHDetails(prev => ({
              ...prev,
              startDate: sDate,
              startTime: sTime,
              endDate: eDate,
              endTime: eTime,
              date: sDate,
              eventType: draft.event_type || prev.eventType,
              venue: draft.venue_name || prev.venue,
              guests: draft.guest_count ? String(draft.guest_count) : prev.guests,
              remarks: draft.notes || "",
              rentalType: draft.rental_type === "logistics" ? "Location + logistique" : "Location nue",
              bareRentalComposition: draft.bare_rental_composition,
              durationOption: draft.duration_option || prev.durationOption,
              venuePrice: Number(draft.space_rental_amount || prev.venuePrice),
            }));

            const services = parseHahitantsoaServiceNotes(draft.service_notes);
            setSelectedServices(services);

            const materials: SelectedMaterial[] = (draft.lines || []).map(line => ({
              id: line.inventory_item_id,
              name: line.inventory_item_name,
              price: Number(line.unit_rental_price || 0),
              quantity: line.quantity,
            }));
            setSelectedMaterials(materials);

            setProspectProformaEmission({
              domain: 'hahitantsoa',
              draftId: draft.id,
              htmlGenerated: false,
              needsRevision: true,
            });
            setDocumentReference(draft.public_reference);

            setEditingDraftContext({
              isEditing: true,
              draftId: draft.id,
              domain: 'hahitantsoa',
              publicReference: draft.public_reference,
              loading: false,
              error: null,
            });

            setStep(3);
            setMaxReachedStep(7);
          })
          .catch((err) => {
            if (requestId !== routeRequestRef.current) return;
            draftInitializingRef.current = false;
            const msg = err?.message || "Impossible de charger l'événement Hahitantsoa.";
            setEditingDraftContext(prev => ({ ...prev, loading: false, error: msg }));
            showToastMsg(msg, 'error');
          });
      }
    } else if (targetParam === 'hahitantsoa' || targetParam === 'titan') {
      setPath('domain_first');
      setDomain(targetParam as DomainType);
      setStep(2); // Domain is known (step 1 in domain_first is domain, step 2 is client)
      setMaxReachedStep(2);
    } else if (isReservationClientParam(targetParam) || (targetParam && targetParam.startsWith('PROS-'))) {
      setPath('client_first');
      setClientMode('existing');
      setSelectedClientId(targetParam!);
      setStep(2); // skip client selection, go to domain choice
      setMaxReachedStep(2);
    } else if (targetParam && targetParam.startsWith('quote/')) {
      const clientId = targetParam.split('/')[1];
      setTimeout(() => onNavigate('customer', clientId), 0);
    } else if (targetParam && targetParam.startsWith('prospect-proforma-')) {
      const parts = targetParam.split('/');
      const isTitan = parts[0] === 'prospect-proforma-t';
      const clientId = parts[1];
      setPath('client_first');
      setDomain(isTitan ? 'titan' : 'hahitantsoa');
      setClientMode('existing');
      setSelectedClientId(clientId);
      setStep(3); // skip client and domain choice, go directly to details
      setMaxReachedStep(3);
    } else if (targetParam && targetParam.startsWith('catalog-prep|')) {
      const payload = targetParam.split('catalog-prep|')[1];
      try {
        const items = JSON.parse(payload);
        setPath('domain_first');
        setDomain('titan');
        setSelectedMaterials(items);
        setStep(2); // Go to Client step
        setMaxReachedStep(2);
      } catch (e) {
        console.error("Failed to parse catalog-prep param", e);
      }
    } else {
      setStep(0);
      setMaxReachedStep(0);
    }
    queueMicrotask(() => { if (requestId === routeRequestRef.current) draftInitializingRef.current = false; });
  };

  const resetAllWizardState = () => {
    setPath(null); setDomain(null); setClientMode("existing"); setClientSearchStr(""); setSubmitError(null);
    setUseCustomReference(false); setCustomPublicReference("");
    setEditingDraftContext({ isEditing: false, draftId: "", domain: null, publicReference: "", loading: false, error: null });
    setSelectedMaterials([]);
    setSelectedPackages([]);
    setSelectedServices([]);
    setSelectedClientId("");
    setNewClient({ name: "", phone: "", email: "", additionalEmails: [], additionalPhones: [], type: "Particulier", notes: "", civilite: "", idType: "CIN" });
    setHDetails({
      eventType: "", eventTypeOther: "", date: "", venue: defaultVenueName, guests: "", remarks: "",
      startDate: "", startTime: "08:00", endDate: "", endTime: "20:00", rentalType: "Location nue", durationOption: "day",
      venuePrice: Number(hahitantsoaTerms?.base_space_rental_amount ?? HAHITANTSOA_BASE_SPACE_RENTAL), logisticsPrice: 0,
      bareRentalComposition: hahitantsoaTerms?.bare_rental_composition
    });
    setTDetails({
      period: "", startDate: "", startTime: "08:00", endDate: "", endTime: "22:00", pickupDate: "", returnDate: "", remarks: "",
      usageType: "Mariage", usageTypeOther: "",
      destinationName: "", destinationAddress: "", destinationCity: "", destinationLandmark: "", destinationAccessNote: "", destinationContactName: "", destinationContactPhone: "", destinationLat: "", destinationLng: "",
      movementMode: "Livraison par Titan", deliveryTime: "", returnTime: "", deliveryAddress: "",
      pickupTime: "", clientReturnTime: "", vehicleType: "", transportPerson: "", advanceRate: TITAN_DEFAULT_ADVANCE_RATE
    });
    setDeliveryFee("");
    setPayment({ method: "Espèces", amount: "", percent: (TITAN_DEFAULT_ADVANCE_RATE * 100).toString() });
    setClientAttachments([]);
    setDedicatedAttachments({});
    setPaymentAttachments([]);
    setRecordedPayments([]);
    setDiscountValue(0);
    setDiscountIsPercentage(true);
    setDiscountReason("");
    setProspectProformaEmission(null); setIsEditingClient(false); createdClientIdRef.current = null; customerCreationKeyRef.current = null; lastOfferRef.current = null;
    setProformaGenerated(false); setIssuedProspectProformaId(null); setPaymentDone(false); setDocumentReference("");
    setDeliveryModifiedManually(false); setReturnModifiedManually(false); depositRecordingKeyRef.current = null;
  };

  useEffect(() => {
    if (restoredRouteRef.current) { setCheckingRecovery(false); return; }
    let cancelled = false;
    setCheckingRecovery(true);
    getWizardSessions().then(rows => {
      if (cancelled) return;
      const compatible = rows.filter(row => row.status === "active");
      setServerSessions(compatible);
      if (compatible.length) { setShowDraftPrompt(true); draftInitializingRef.current = true; }
    }).catch(() => { if (!cancelled) setRecoveryStatus("Serveur indisponible : seul le secours local est disponible. Réessayez avant de quitter."); })
      .finally(() => { if (!cancelled) setCheckingRecovery(false); });
    return () => { cancelled = true; };
  }, [draftKey]);

  useEffect(() => {
    if (checkingRecovery) return;
    if (showDraftPrompt) document.getElementById("draft-prompt-title")?.focus();
    else wizardRootRef.current?.focus();
  }, [showDraftPrompt, checkingRecovery]);

  // Init from URL param if needed, or prompt to restore draft if unfinished
  useEffect(() => {
    if (param && param.startsWith('quote/')) {
      const clientId = param.split('/')[1];
      setTimeout(() => onNavigate('customer', clientId), 0);
      return;
    }

    if (restoredRouteRef.current) { restoredRouteRef.current = false; return; }
    recoveryRef.current?.dispose();
    recoveryRef.current = null;
    snapshotRef.current = {};
    ++routeRequestRef.current;
    draftInitializingRef.current = true;
    draftClosedRef.current = false;
    const saved = localStorage.getItem(draftKey);
    if (saved) {
      try {
        const data = JSON.parse(saved);
        if (data && (data.step >= 3 || data.maxReachedStep >= 3 || data.selectedClientId || data.newClient?.name?.trim() || data.selectedMaterials?.length > 0 || (data.domain && (data.hDetails?.startDate || data.tDetails?.startDate)))) {
          setShowDraftPrompt(true);
          return;
        }
      } catch {
        localStorage.removeItem(draftKey);
      }
    }

    resetAllWizardState();
    applyParamRouting(param);
  }, [param, draftKey]);

  useEffect(() => {
    if (domain === 'titan' && tDetails.startDate && tDetails.endDate) {
      try {
        const closedDates = new Set(titanClosedDays.map((closedDay) => closedDay.date));
        const suggDeliveryDate = titanMovementDate(tDetails.startDate, -1, closedDates);
        const suggReturnDate = titanMovementDate(tDetails.endDate, 1, closedDates);
        
        let changed = false;
        const newDetails = { ...tDetails };
        
        if (!deliveryModifiedManually) {
          if (newDetails.pickupDate !== suggDeliveryDate) {
            newDetails.pickupDate = suggDeliveryDate;
            newDetails.deliveryTime = "";
            newDetails.pickupTime = "";
            changed = true;
          }
        } else if (lastCalculatedDelivery.date !== suggDeliveryDate) {
          setShowResuggest(true);
        }
        
        if (!returnModifiedManually) {
          if (newDetails.returnDate !== suggReturnDate) {
            newDetails.returnDate = suggReturnDate;
            newDetails.returnTime = "";
            changed = true;
          }
        } else if (lastCalculatedReturn.date !== suggReturnDate) {
          setShowResuggest(true);
        }

        if (lastCalculatedDelivery.date !== suggDeliveryDate) {
          setLastCalculatedDelivery({ date: suggDeliveryDate, time: "" });
        }
        if (lastCalculatedReturn.date !== suggReturnDate) {
          setLastCalculatedReturn({ date: suggReturnDate, time: "" });
        }
        
        if (changed) {
          setTDetails(newDetails);
        }
      } catch (e) {
        // ignore invalid dates
      }
    }
  }, [tDetails.startDate, tDetails.endDate, domain, titanClosedDays]);

  const applySuggestions = () => {
    setDeliveryModifiedManually(false);
    setReturnModifiedManually(false);
    setShowResuggest(false);
    setTDetails(prev => ({...prev})); // trigger the effect again
  };

  // Draft persistence
  const hasDraftContent = !showDraftPrompt && Boolean(
    selectedClientId ||
    newClient.name.trim() ||
    step >= 3 ||
    maxReachedStep >= 3 ||
    selectedMaterials.length > 0 ||
    selectedPackages.length > 0 ||
    selectedServices.length > 0 ||
    (domain && (hDetails.startDate || tDetails.startDate))
  );

  const saveDraft = () => {
    if (draftClosedRef.current || draftInitializingRef.current || editingDraftContext.loading || showDraftPrompt || restoringDraft) return;
    const draft = {
      routeParam: param ?? null, editingDraftContext, isEditingClient, documentReference, issuedProspectProformaId, proformaGenerated, proformaValidity,
      deliveryModifiedManually, returnModifiedManually, lastCalculatedDelivery, lastCalculatedReturn,
      useCustomReference, customPublicReference, depositRecordingKey: depositRecordingKeyRef.current, customerCreationKey: customerCreationKeyRef.current,
      path, step, maxReachedStep, clientMode, selectedClientId, newClient, domain,
      hDetails, tDetails, selectedMaterials, selectedPackages, selectedServices, deliveryFee, payment,
      clientAttachments: clientAttachments.map(({ file: _file, ...attachment }) => attachment),
      dedicatedAttachments: Object.fromEntries(Object.entries(dedicatedAttachments).map(([category, pages]) => [category, (pages || []).map(({ file: _file, ...rest }) => rest)])),
      paymentAttachments: paymentAttachments.map(({ file: _file, ...attachment }) => attachment),
      recordedPayments,
      discountValue, discountIsPercentage, discountReason,
      prospectProformaEmission,
    };
    const confirmedEmission = snapshotRef.current.prospectProformaEmission as ProspectProformaEmission | undefined;
    snapshotRef.current = { ...draft, ...(confirmedEmission && !draft.prospectProformaEmission ? { prospectProformaEmission: confirmedEmission } : {}) };
    try { localStorage.setItem(draftKey, JSON.stringify(draft)); }
    catch { setDraftWarning("La sauvegarde automatique est indisponible. Gardez cette page ouverte."); }
  };

  const persistRecovery = async (override: Partial<WizardWrite> = {}) => {
    if (!currentUserId) return;
    saveDraft();
    const state = { ...snapshotRef.current };
    if (clientMode === "new" && !selectedClientId && createdClientIdRef.current) { state.selectedClientId = createdClientIdRef.current; state.clientMode = "existing"; state.isEditingClient = false; }
    state.customerCreationKey = customerCreationKeyRef.current;
    state.depositRecordingKey = depositRecordingKeyRef.current;
    if (!recoveryRef.current) {
      const identityKey = `${draftKey}:server-client-key`;
      let key = localStorage.getItem(identityKey);
      if (!key) { key = crypto.randomUUID(); localStorage.setItem(identityKey, key); }
      recoveryRef.current = new WizardServerRecovery(key);
    }
    const writer = recoveryRef.current;
    const savedDomain = state.domain as "titan" | "hahitantsoa" | null;
    const emission = state.prospectProformaEmission as ProspectProformaEmission | null;
    const context = state.editingDraftContext as EditingDraftContext | undefined;
    const draftId = emission?.draftId || context?.draftId;
    const pages = [...clientAttachments, ...paymentAttachments, ...Object.values(dedicatedAttachments).flatMap(items => items || [])];
    setRecoveryStatus("Sauvegarde privée sur le serveur en cours…");
    try {
      if (override.status === "completed") { await writer.save({ status: "completed" }); return; }
      await writer.save({ state, domain: savedDomain, step: Number(state.step) || 0,
        customer_id: String(state.selectedClientId || "") || null,
        ...(draftId ? savedDomain === "titan" ? { reservation_draft_id: draftId } : { hahitantsoa_event_draft_id: draftId } : {}), ...override, ...(override.state ? { state: { ...state, ...override.state, selectedClientId: state.selectedClientId, clientMode: state.clientMode, isEditingClient: state.isEditingClient, customerCreationKey: state.customerCreationKey, depositRecordingKey: state.depositRecordingKey, prospectProformaEmission: override.state.prospectProformaEmission ?? state.prospectProformaEmission } } : {}) }, pages);
      setRecoveryStatus("Sauvegardé sur le serveur privé. Reprise possible avec ce même compte sur un autre appareil.");
    } catch (error) {
      setRecoveryConflict(writer.conflict);
      setRecoveryStatus(writer.conflict ? "Conflit : une autre version est enregistrée. Vos saisies locales sont conservées ; aucune version serveur n’a été écrasée." : "Sauvegarde serveur interrompue. Vos saisies restent en secours local ; réessayez avant de quitter.");
      throw error;
    }
  };

  useEffect(() => {
    if (hasDraftContent) {
      saveDraft();
    }
  }, [hasDraftContent, step, path, maxReachedStep, clientMode, selectedClientId, newClient, domain, hDetails, tDetails, selectedMaterials, selectedPackages, selectedServices, deliveryFee, payment, clientAttachments, dedicatedAttachments, paymentAttachments, recordedPayments, discountValue, discountIsPercentage, discountReason, prospectProformaEmission, documentReference, issuedProspectProformaId, proformaGenerated, proformaValidity, deliveryModifiedManually, returnModifiedManually, lastCalculatedDelivery, lastCalculatedReturn, useCustomReference, customPublicReference, isEditingClient, draftKey]);

  useEffect(() => {
    if (!hasDraftContent || checkingRecovery || draftInitializingRef.current || draftClosedRef.current || restoringDraft || recoveryConflict) return;
    const timer = setTimeout(() => { void persistRecovery().catch(() => undefined); }, 700);
    return () => clearTimeout(timer);
  }, [hasDraftContent, checkingRecovery, step, path, maxReachedStep, clientMode, selectedClientId, newClient, domain, hDetails, tDetails, selectedMaterials, selectedPackages, selectedServices, deliveryFee, payment, clientAttachments, dedicatedAttachments, paymentAttachments, recordedPayments, discountValue, discountIsPercentage, discountReason, prospectProformaEmission, documentReference, issuedProspectProformaId, proformaGenerated, restoringDraft, recoveryConflict]);

  useEffect(() => {
    const handleBeforeUnload = () => { if (hasDraftContent) saveDraft(); };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [hasDraftContent, step, path, maxReachedStep, clientMode, selectedClientId, newClient, domain, hDetails, tDetails, selectedMaterials, selectedPackages, selectedServices, deliveryFee, payment, clientAttachments, dedicatedAttachments, paymentAttachments, recordedPayments, discountValue, discountIsPercentage, discountReason, prospectProformaEmission, documentReference, issuedProspectProformaId, proformaGenerated, proformaValidity, deliveryModifiedManually, returnModifiedManually, lastCalculatedDelivery, lastCalculatedReturn, useCustomReference, customPublicReference, draftKey]);

  useEffect(() => {
    if (!hasDraftContent || draftClosedRef.current || restoringDraft) return;
    const pages = [...clientAttachments, ...paymentAttachments, ...Object.values(dedicatedAttachments).flatMap(items => items || [])];
    if (pages.some(page => page.file)) void saveDraftFiles(draftKey, pages).catch(() => setDraftWarning("Les fichiers ne peuvent pas être sauvegardés sur cet appareil. Ils devront être sélectionnés à nouveau après rechargement."));
  }, [clientAttachments, paymentAttachments, dedicatedAttachments, draftKey, hasDraftContent, restoringDraft]);

  useEffect(() => () => { ++routeRequestRef.current; recoveryRef.current?.dispose(); }, []);

  const restoreDraft = async (serverSessionId?: string) => {
    if (restoringDraft) return;
    const requestId = routeRequestRef.current;
    setRestoringDraft(true);
    try {
      const server = serverSessionId ? await getWizardSession(serverSessionId) : null;
      const saved = localStorage.getItem(draftKey);
      if (!server && !saved) return;
      const data = server ? { ...server.state } : JSON.parse(saved!);
      if (server) {
        const linkedDraftId = server.reservation_draft_id || server.hahitantsoa_event_draft_id;
        const linkedDomain = server.reservation_draft_id ? "titan" : server.hahitantsoa_event_draft_id ? "hahitantsoa" : null;
        if (linkedDraftId && (
          (server.reservation_draft_id && server.hahitantsoa_event_draft_id) ||
          server.domain !== linkedDomain ||
          data.domain !== linkedDomain ||
          (data.prospectProformaEmission?.draftId && data.prospectProformaEmission.draftId !== linkedDraftId) ||
          (data.prospectProformaEmission?.domain && data.prospectProformaEmission.domain !== linkedDomain) ||
          (data.editingDraftContext?.draftId && data.editingDraftContext.draftId !== linkedDraftId) ||
          (data.editingDraftContext?.domain && data.editingDraftContext.domain !== linkedDomain)
        )) {
          throw new Error("Le dossier lié au parcours serveur ne correspond pas aux données enregistrées. Vos saisies locales sont conservées.");
        }
        if (server.customer_id) { data.selectedClientId = server.customer_id; data.clientMode = "existing"; }
        if (linkedDraftId && !data.prospectProformaEmission?.draftId) data.prospectProformaEmission = { domain: server.domain, draftId: linkedDraftId, htmlGenerated: false };
      }
      validateWizardSnapshot(data, server?.step);
      const serverFiles: Record<string, File> = {};
      if (server) {
        const neededPages: Attachment[] = [...(data.clientAttachments || []), ...(data.paymentAttachments || []), ...Object.values(data.dedicatedAttachments || {}).flatMap(pages => Array.isArray(pages) ? pages : pages ? [pages] : [])] as Attachment[];
        for (const page of neededPages.filter(page => !page.uploadedId)) {
          const file = server.files.find(file => file.client_file_key === page.id);
          if (!file) throw new Error(`Le fichier « ${page.name} » n’est pas disponible sur le serveur. Le secours local est conservé.`);
          serverFiles[file.client_file_key] = await downloadWizardFile(server.id, file);
        }
      }
      if (!data || typeof data !== "object") throw new Error("Brouillon invalide");
      const savedDraftId = data.editingDraftContext?.draftId || data.prospectProformaEmission?.draftId;
      const savedDomain = data.editingDraftContext?.domain || data.domain;
      const persistedSnapshot = savedDraftId ? (savedDomain === "titan" ? await getReservationDraft(savedDraftId) : await getHahitantsoaEventDraft(savedDraftId)) : null;
      if (requestId !== routeRequestRef.current) return;
      const persistedDraftLocked = persistedSnapshot && (
        persistedSnapshot.status !== "draft" ||
        (savedDomain === "hahitantsoa"
          ? !("prerequisite_status" in persistedSnapshot &&
              persistedSnapshot.prerequisite_status?.contract?.marker_present === false &&
              persistedSnapshot.prerequisite_status?.contract?.truth_present === false)
          : !("contract_signed_at" in persistedSnapshot && persistedSnapshot.contract_signed_at === null))
      );
      if (persistedDraftLocked) throw new Error("Ce dossier n’est plus modifiable directement ou son état de signature n’a pas pu être vérifié. Ouvrez son dossier pour consulter les actions autorisées.");
      const files = server ? serverFiles : await readDraftFiles(draftKey).catch(() => { setDraftWarning("Les champs sont conservés. Les fichiers devront être sélectionnés à nouveau."); return {} as Record<string, File>; });
      if (requestId !== routeRequestRef.current) return;
      const resumedStep = Number.isInteger(data.step) ? Math.max(0, Math.min(9, data.step)) : 0;
      let restoredPayments: typeof recordedPayments = [];
      let depositCovered = false;
      if (data.prospectProformaEmission?.draftId && (resumedStep >= 8 || data.maxReachedStep >= 8 || data.recordedPayments?.length || data.depositRecordingKey)) {
        const rows = data.domain === "hahitantsoa"
          ? await getHahitantsoaEventDraftPayments(data.prospectProformaEmission.draftId)
          : await getPayments(data.prospectProformaEmission.draftId);
        if (requestId !== routeRequestRef.current) return;
        if (!persistedSnapshot || persistedDraftLocked) throw new Error("Ce dossier est déjà signé ou n’est plus un brouillon. Consultez le dossier enregistré.");
        const confirmed = rows.filter(row => row.payment_status === "confirmed" || row.payment_status === "reconciled");
        restoredPayments = confirmed.map(row => ({ id: row.id, amount: Number(row.amount), method: row.payment_method, receiptDocumentId: row.receipt_document?.id }));
        depositCovered = restoredPayments.reduce((sum, row) => sum + row.amount, 0) >= Number(persistedSnapshot.required_deposit_amount ?? Number.POSITIVE_INFINITY);
      }
      const recoveryKey = server?.client_key || crypto.randomUUID();
      localStorage.setItem(`${draftKey}:server-client-key`, recoveryKey);
      // All fallible reads have completed. Commit the recovered form together.
      setEditingDraftContext(data.editingDraftContext?.isEditing ? { ...data.editingDraftContext, loading: false, error: null } : { isEditing: false, draftId: "", domain: null, publicReference: "", loading: false, error: null });
      createdClientIdRef.current = null;
      const restorePage = (page: Attachment): Attachment => ({ ...page, file: files[page.id] });
      setPath(data.path === "domain_first" ? "domain_first" : "client_first"); setStep(resumedStep);
      setMaxReachedStep(Math.max(resumedStep, Math.min(9, Number(data.maxReachedStep) || resumedStep)));
      lastOfferRef.current = null;
      setIsEditingClient(Boolean(data.isEditingClient));
      setClientMode(data.clientMode === "new" ? "new" : "existing"); setSelectedClientId(data.selectedClientId || "");
      setNewClient({ ...newClient, ...data.newClient, additionalEmails: Array.isArray(data.newClient?.additionalEmails) ? data.newClient.additionalEmails : [], additionalPhones: Array.isArray(data.newClient?.additionalPhones) ? data.newClient.additionalPhones : [] });
      setDomain(data.domain === "titan" || data.domain === "hahitantsoa" ? data.domain : null);
      const restoredDate = (value: unknown): string => typeof value === "string" && parseAndNormalizeDate(value) === value ? value : "";
      const restoredH = data.hDetails && typeof data.hDetails === "object" ? data.hDetails : {};
      const restoredT = data.tDetails && typeof data.tDetails === "object" ? data.tDetails : {};
      if ([restoredH.startDate, restoredH.endDate, restoredT.startDate, restoredT.endDate].some(value => value && !restoredDate(value))) setDraftWarning("Les informations sont conservées. Corrigez les dates incomplètes du brouillon pour continuer.");
      setHDetails({ ...hDetails, ...restoredH, startDate: restoredDate(restoredH.startDate), endDate: restoredDate(restoredH.endDate), bareRentalComposition: data.hDetails?.bareRentalComposition ?? (persistedSnapshot && "bare_rental_composition" in persistedSnapshot ? persistedSnapshot.bare_rental_composition : hDetails.bareRentalComposition) });
      setTDetails({ ...tDetails, ...restoredT, startDate: restoredDate(restoredT.startDate), endDate: restoredDate(restoredT.endDate), pickupDate: restoredDate(restoredT.pickupDate), returnDate: restoredDate(restoredT.returnDate), startTime: restoredT.startTime || "08:00", endTime: restoredT.endTime || "22:00" });
      setSelectedMaterials(Array.isArray(data.selectedMaterials) ? data.selectedMaterials : []);
      setSelectedPackages(Array.isArray(data.selectedPackages) ? data.selectedPackages : []);
      setSelectedServices(Array.isArray(data.selectedServices) ? data.selectedServices : []);
      setDeliveryFee(data.deliveryFee || ""); setPayment(data.payment || { method: "Espèces", amount: "", percent: (TITAN_DEFAULT_ADVANCE_RATE * 100).toString() });
      setClientAttachments((data.clientAttachments || []).map(restorePage));
      setDedicatedAttachments(Object.fromEntries(Object.entries(data.dedicatedAttachments || {}).map(([category, pages]) => [category, (Array.isArray(pages) ? pages : pages ? [pages] : []).map(restorePage)])));
      setPaymentAttachments((data.paymentAttachments || []).map(restorePage));
      setRecordedPayments(restoredPayments); setPaymentDone(depositCovered);
      if (depositCovered) setPayment(current => ({ ...current, amount: "" }));
      depositRecordingKeyRef.current = data.depositRecordingKey || null;
      customerCreationKeyRef.current = typeof data.customerCreationKey === "string" ? data.customerCreationKey : null;
      setDiscountValue(data.discountValue || 0); setDiscountIsPercentage(data.discountIsPercentage ?? true); setDiscountReason(data.discountReason || "");
      setProspectProformaEmission(data.prospectProformaEmission ? { ...data.prospectProformaEmission, ...(persistedSnapshot?.required_deposit_amount !== undefined ? { requiredDepositAmount: Number(persistedSnapshot.required_deposit_amount) } : {}) } : null); setDocumentReference(data.documentReference || "");
      setIssuedProspectProformaId(data.issuedProspectProformaId || null); setProformaGenerated(Boolean(data.proformaGenerated)); setProformaValidity(data.proformaValidity || 15);
      setDeliveryModifiedManually(Boolean(data.deliveryModifiedManually)); setReturnModifiedManually(Boolean(data.returnModifiedManually));
      setLastCalculatedDelivery(data.lastCalculatedDelivery || { date: "", time: "" }); setLastCalculatedReturn(data.lastCalculatedReturn || { date: "", time: "" });
      setUseCustomReference(Boolean(data.useCustomReference)); setCustomPublicReference(data.customPublicReference || "");
      if (!server) {
        recoveryRef.current = new WizardServerRecovery(recoveryKey);
        setRecoveryConflict(false);
      }
      if (server) {
        const writer = new WizardServerRecovery(server.client_key); writer.session = server;
        recoveryRef.current = writer;
        setRecoveryConflict(false);
        setRecoveryStatus("Version privée du serveur reprise. Le secours local reste disponible sur cet appareil.");
      }
      draftClosedRef.current = false; draftInitializingRef.current = false; setShowDraftPrompt(false);
      if (Object.hasOwn(data, "routeParam") && data.routeParam !== (param ?? null)) { restoredRouteRef.current = true; onNavigate("reservation-new", data.routeParam || undefined); }
    } catch (error) { setDraftWarning(error instanceof Error ? error.message : "Le brouillon ne peut pas être repris. Vos données sont conservées."); }
    finally { setRestoringDraft(false); }
  };

  const clearDraft = (resetState = true) => {
    ++routeRequestRef.current;
    draftClosedRef.current = !resetState;
    draftInitializingRef.current = false;
    recoveryRef.current?.dispose();
    recoveryRef.current = null;
    snapshotRef.current = {};
    localStorage.removeItem(`${draftKey}:server-client-key`);
    setRecoveryConflict(false);
    setServerSessions([]);
    localStorage.removeItem(draftKey);
    void clearDraftFiles(draftKey).catch(() => undefined);
    setShowDraftPrompt(false);
    if (resetState) {
      resetAllWizardState();
      applyParamRouting(param);
    }
  };

  const addAttachment = (type: 'client' | 'payment', category: string, fileList: FileList | null, label: string) => {
    if (!fileList || !fileList.length) return;
    const pages = Array.from(fileList).map(file => ({ id: crypto.randomUUID(), name: file.name, category, label: label.trim() || category, file }));
    if (type === 'client') setClientAttachments(current => [...current, ...pages]);
    else setPaymentAttachments(current => [...current, ...pages]);
  };
  const addDedicatedAttachment = (category: DedicatedAttachmentCategory, fileList: FileList | null) => {
    if (!fileList || !fileList.length) return;
    const pages = Array.from(fileList).map(file => ({ id: crypto.randomUUID(), name: file.name, category, label: category, file }));
    setDedicatedAttachments(current => ({
      ...current,
      [category]: [...(current[category] || []), ...pages],
    }));
  };
  const renderDedicatedPages = (category: DedicatedAttachmentCategory) => (dedicatedAttachments[category] || []).map(attachment => (
    <div key={attachment.id} className="flex items-center gap-1">
      <AttachmentMiniPreview attachment={attachment} />
      <button type="button" aria-label={`Retirer ${attachment.name}`} onClick={() => setDedicatedAttachments(current => ({ ...current, [category]: current[category]?.filter(page => page.id !== attachment.id) }))}>×</button>
    </div>
  ));
  const removeAttachment = (type: 'client' | 'payment', id: string) => {
    if (type === 'client') setClientAttachments(clientAttachments.filter(a => a.id !== id));
    else setPaymentAttachments(paymentAttachments.filter(a => a.id !== id));
  };

  const activeClient: Client | null = clientMode === "existing" && selectedClientId 
    ? clients.find(c => c.id === selectedClientId) || null
    : clientMode === "new" && newClient.name 
      ? { 
          id: "NEW", 
          initials: newClient.name.substring(0, 2).toUpperCase(), 
          name: newClient.name, 
          phone: newClient.phone, 
          email: newClient.email, 
          type: newClient.type, 
          status: "Client",
          colorClass: "bg-slate-100 text-slate-700",
          address: newClient.address || "",
          civilite: newClient.civilite || "",
          birthDate: newClient.birthDate || "",
          birthPlace: newClient.birthPlace || "",
          idType: newClient.idType || "",
          idNumber: newClient.idNumber || "",
          idIssueDate: newClient.idIssueDate || "",
          idIssuePlace: newClient.idIssuePlace || "",
          idDuplicataDate: newClient.idDuplicataDate || "",
          idDuplicataPlace: newClient.idDuplicataPlace || "",
          nif: newClient.nif || "",
          stat: newClient.stat || "",
          rcs: newClient.rcs || "",
          repFirstName: newClient.repFirstName || "",
          repRole: newClient.repRole || "",
          notes: newClient.notes || "",
        } 
      : null;

  const {
    venueAndLogisticsTotal,
    packageTotal,
    packageAdjustedTotal,
    complementaryMaterialsTotal,
    materialsTotal,
    servicesTotal,
    deliveryTotal,
    durationTotal,
    subTotalAmount,
    discountAmount,
    totalAmount,
  } = calculateReservationTotals({
    domain,
    hDetails,
    selectedMaterials,
    selectedPackages,
    selectedServices,
    packages,
    catalog,
    deliveryFee,
    discountValue,
    discountIsPercentage,
  });

  const offerFingerprint = JSON.stringify({ domain, selectedClientId, clientMode, newClient, hDetails, tDetails, selectedMaterials, selectedPackages, selectedServices, deliveryFee, discountValue, discountIsPercentage, discountReason, proformaValidity });
  useEffect(() => {
    if (lastOfferRef.current !== null && lastOfferRef.current !== offerFingerprint && !restoringDraft) {
      setProspectProformaEmission(current => current?.draftId ? { ...current, previousDocumentId: current.documentId || current.previousDocumentId, needsRevision: true, revisionKey: undefined, revisionSourceId: undefined, documentId: undefined, htmlGenerated: false, documentPdfGenerated: false } : current);
      setIssuedProspectProformaId(null); setProformaGenerated(false);
    }
    lastOfferRef.current = offerFingerprint;
  }, [offerFingerprint, restoringDraft]);

  const isBareOrLogistics = hDetails.rentalType === "Location nue" || hDetails.rentalType === "Location + logistique";
  const compositionError = domain === "hahitantsoa" && isBareOrLogistics && hDetails.bareRentalComposition && (
    hDetails.bareRentalComposition.length < 1 || hDetails.bareRentalComposition.length > 50 || hDetails.bareRentalComposition.some(item => !item.label.trim() || item.label.trim().length > 200 || !Number.isInteger(item.quantity) || item.quantity < 1 || item.quantity > 9999)
  ) ? "Composition de la location nue : renseignez un libellé et une quantité entière entre 1 et 9999 pour chaque élément (50 éléments maximum)." : null;

  const recoveryActionFailed = (error: unknown): never => {
    if (recoveryRef.current?.conflict) {
      setRecoveryConflict(true);
      setRecoveryStatus("Conflit : une autre version est enregistrée. Vos saisies locales sont conservées ; aucune version serveur n’a été écrasée.");
    } else setRecoveryStatus("Action serveur interrompue. Vos saisies sont conservées ; vous pouvez réessayer sans recréer le dossier.");
    throw error;
  };

  const createRecoverableDraft = async (targetDomain: "titan" | "hahitantsoa", payload: WizardDraftPayload) => {
    if (!currentUserId) return targetDomain === "titan"
      ? createReservationDraft(payload as Parameters<typeof createReservationDraft>[0])
      : createHahitantsoaEventDraft(payload as Parameters<typeof createHahitantsoaEventDraft>[0]);
    await persistRecovery();
    const result = await recoveryRef.current!.createDraft(targetDomain, payload, proformaValidity).catch(recoveryActionFailed);
    const emission: ProspectProformaEmission = { domain: targetDomain, draftId: result.draft.id, documentId: result.proforma_id || undefined, htmlGenerated: false, ...(result.draft.required_deposit_amount !== undefined ? { requiredDepositAmount: Number(result.draft.required_deposit_amount) } : {}) };
    snapshotRef.current = { ...snapshotRef.current, prospectProformaEmission: emission };
    setProspectProformaEmission(emission);
    return result.draft;
  };

  const persistCommercialDraft = async (): Promise<ProspectProformaEmission> => {
    if (compositionError) throw new Error(compositionError);
    if (!domain) throw new Error("Sélectionnez le volet métier avant d’enregistrer le dossier.");
    const details = domain === "hahitantsoa" ? hDetails : tDetails;
    if (!details.startDate || !details.startTime || !details.endDate || !details.endTime) {
      throw new Error("Renseignez les dates et heures avant d’enregistrer le dossier.");
    }
    if (domain === "titan" && selectedMaterials.length === 0 && selectedPackages.length === 0) {
      throw new Error("Ajoutez au moins un article ou un pack Titan avant d’enregistrer le dossier.");
    }

    const periodError = reservationPeriodError(details.startDate, details.startTime, details.endDate, details.endTime);
    if (periodError) throw new Error(periodError);
    const customerId = await ensureCustomerId();
    const startAt = toTimezoneAwareIso(details.startDate, details.startTime);
    const endAt = toTimezoneAwareIso(details.endDate, details.endTime);
    const lines = selectedMaterials.map((material) => ({
      inventory_item_id: material.id,
      quantity: material.quantity,
      notes: (material as { notes?: string }).notes || "",
    }));
    let emission: ProspectProformaEmission = prospectProformaEmission?.domain === domain
      ? prospectProformaEmission
      : { domain, htmlGenerated: false };

    setServerDraftSaving(true);
    try {
      const customRef = useCustomReference && customPublicReference.trim() ? customPublicReference.trim() : undefined;
      if (domain === "hahitantsoa") {
        const payload = {
          customer_id: customerId,
          public_reference: customRef,
          event_type: toHahitantsoaEventType(hDetails.eventType),
          event_name: resolveHahitantsoaEventName(hDetails, activeClient?.name, activeClient?.type === "Entreprise"),
          venue_name: hDetails.venue || undefined,
          location_details: hDetails.venue || undefined,
          service_notes: formatHahitantsoaServiceNotes(selectedServices),
          bare_rental_composition: hDetails.bareRentalComposition,
          start_at: startAt,
          end_at: endAt,
          rental_type: hDetails.rentalType === "Location + logistique" ? "logistics" as const : "bare" as const,
          duration_option: hDetails.durationOption,
          guest_count: Number(hDetails.guests || 0),
          notes: formatHahitantsoaNotes(hDetails),
          lines,
          ...(selectedPackages.length > 0 ? { package_selections: selectedPackages } : {}),
        };
        const draft = emission.draftId
          ? await updateHahitantsoaEventDraft(emission.draftId, payload)
          : await createRecoverableDraft("hahitantsoa", payload);
        emission = { ...emission, documentId: recoveryRef.current?.proformaId || emission.documentId, draftId: draft.id, ...(draft.required_deposit_amount !== undefined ? { requiredDepositAmount: Number(draft.required_deposit_amount) } : {}) };
      } else {
        const payload = {
          customer_id: customerId,
          public_reference: customRef,
          start_at: startAt,
          end_at: endAt,
          notes: `${tDetails.usageTypeOther || tDetails.usageType} - ${tDetails.destinationName || ""} - ${tDetails.destinationAddress || ""}`,
          delivery_fee: Number(deliveryFee) || 0,
          discount_amount: discountAmount,
          discount_reason: discountAmount > 0 ? discountReason.trim() : "",
          lines,
          ...(selectedPackages.length > 0 ? { package_selections: selectedPackages } : {}),
        };
        const draft = emission.draftId
          ? await updateReservationDraft(emission.draftId, payload)
          : await createRecoverableDraft("titan", payload);
        emission = { ...emission, documentId: recoveryRef.current?.proformaId || emission.documentId, draftId: draft.id, ...(draft.required_deposit_amount !== undefined ? { requiredDepositAmount: Number(draft.required_deposit_amount) } : {}) };
      }
      snapshotRef.current = { ...snapshotRef.current, prospectProformaEmission: emission }; setProspectProformaEmission(emission);
      return emission;
    } finally {
      setServerDraftSaving(false);
    }
  };

  // Navigation
  const goNext = async (requestedPath?: unknown) => {
    const nextPath = requestedPath === "client_first" || requestedPath === "domain_first" ? requestedPath : path;
    if (serverDraftSaving || navigationSavingRef.current) return;
    setSubmitError(null);
    const clientStep = path === "client_first" ? 1 : 2;
    if (step === clientStep && !(clientMode === "existing" ? selectedClientId : newClient.name.trim())) { setSubmitError("Sélectionnez un client ou renseignez son nom."); return; }
    if (step === 3) {
      if (compositionError) { setSubmitError(compositionError); return; }
      const details = domain === "hahitantsoa" ? hDetails : tDetails;
      const periodError = reservationPeriodError(details.startDate, details.startTime, details.endDate, details.endTime);
      if (periodError) { setSubmitError(periodError); return; }
    }
    if (step > clientStep && domain === "hahitantsoa" && (errorHahitantsoaTerms || !hahitantsoaTerms)) {
      setSubmitError("Impossible de continuer : les conditions tarifaires officielles n'ont pas pu être chargées depuis le serveur. Veuillez réessayer le chargement des tarifs.");
      return;
    }
    navigationSavingRef.current = true;
    try {
      // The period step only navigates. Its next-step snapshot already includes the period.
      if (currentUserId && step > 0 && step !== 3) await persistRecovery();
      if (step === clientStep) {
        setServerDraftSaving(true);
        await ensureCustomerId();
      }
      const details = domain === "hahitantsoa" ? hDetails : tDetails;
      const reachesPersistableOfferCompletion = step === 5
        && domain !== null
        && Boolean(details.startDate && details.startTime && details.endDate && details.endTime)
        && (domain !== "titan" || selectedMaterials.length > 0);
      if (reachesPersistableOfferCompletion) {
        await persistCommercialDraft();
        showToastMsg("Dossier enregistré sur le serveur.", "success");
      }
      let savedNextStep = step + 1;
      if (step === 3 && domain === "hahitantsoa" && hDetails.rentalType === "Location nue") savedNextStep = 5;
      if (currentUserId) await persistRecovery({ step: savedNextStep, state: { step: savedNextStep, maxReachedStep: Math.max(maxReachedStep, savedNextStep), path: nextPath } });
    } catch (error: any) {
      setSubmitError(error?.message || "Impossible d’enregistrer le dossier.");
      return;
    } finally {
      navigationSavingRef.current = false;
      setServerDraftSaving(false);
    }
    let nextStep = step + 1;
    if (step === 3 && domain === 'hahitantsoa' && hDetails.rentalType === 'Location nue') {
      nextStep = 5; // Skip catalog
    }
    setStep(nextStep);
    setMaxReachedStep(Math.max(maxReachedStep, nextStep));
  };
  const goBack = () => {
    if (serverDraftSaving || navigationSavingRef.current) return;
    let prevStep = step - 1;
    if (step === 5 && domain === 'hahitantsoa' && hDetails.rentalType === 'Location nue') {
      prevStep = 3;
    }
    setStep(Math.max(0, prevStep));
  };
  const jumpTo = async (targetStep: number) => {
    if (targetStep > maxReachedStep || serverDraftSaving || navigationSavingRef.current) return;
    const clientStep = path === "client_first" ? 1 : 2;
    if (targetStep > step && step === clientStep) {
      if (!(clientMode === "existing" && !isEditingClient ? selectedClientId : newClient.name.trim())) {
        setSubmitError("Sélectionnez un client ou renseignez son nom.");
        return;
      }
      navigationSavingRef.current = true;
      setServerDraftSaving(true);
      try {
        await ensureCustomerId();
      } catch (error) {
        setSubmitError(error instanceof Error ? error.message : "Impossible d’enregistrer le client.");
        return;
      } finally {
        navigationSavingRef.current = false;
        setServerDraftSaving(false);
      }
    }
    if (targetStep > step && step === 3) {
      if (compositionError) { setSubmitError(compositionError); return; }
      const details = domain === "hahitantsoa" ? hDetails : tDetails;
      const periodError = reservationPeriodError(details.startDate, details.startTime, details.endDate, details.endTime);
      if (periodError) { setSubmitError(periodError); return; }
    }
    if (targetStep <= maxReachedStep) { setSubmitError(null); setStep(targetStep); }
  };

  const getStepTitle = (idx: number) => {
    if (idx === 0) return "Départ";
    if (path === "client_first") {
      if (idx === 1) return "Client";
      if (idx === 2) return "Volet";
    } else {
      if (idx === 1) return "Volet";
      if (idx === 2) return "Client";
    }
    if (idx === 3) return "Détails";
    if (idx === 4) return "Catalogue";
    if (idx === 5) return domain === "hahitantsoa" ? "Services" : "Livraison";
    if (idx === 6) return "Résumé";
    if (idx === 7) return isProspectProforma ? "Proforma" : "Devis";
    if (idx === 8) return "Conditions financières";
    if (idx === 9) return "Contrat";
    return "";
  };

  const ensureCustomerId = async (): Promise<string> => {
    if (clientMode === "existing" && selectedClientId && !isEditingClient) return selectedClientId;
    if (clientMode === "new" && createdClientIdRef.current) return createdClientIdRef.current;
    if ((clientMode !== "new" && !isEditingClient) || !newClient.name.trim()) {
      throw new Error("Sélectionnez un client enregistré ou renseignez le nouveau client.");
    }

    const payload: CustomerCreatePayload = {
      display_name: newClient.name.trim(),
      lifecycle_status: "client",
      party_type: newClient.type === "Entreprise" ? "company" : "individual",
      email: newClient.email.trim(),
      phone: newClient.phone.trim(),
      contact_points: [
        ...(newClient.email.trim() ? [{ kind: "email" as const, value: newClient.email.trim(), is_primary: true }] : []),
        ...newClient.additionalEmails.filter(Boolean).map(value => ({ kind: "email" as const, value })),
        ...(newClient.phone.trim() ? [{ kind: "phone" as const, value: newClient.phone.trim(), is_primary: true }] : []),
        ...newClient.additionalPhones.filter(Boolean).map(value => ({ kind: "phone" as const, value })),
      ],
      address: newClient.address?.trim() || "",
      notes: newClient.notes.trim(),
      civilite: newClient.civilite || "",
      birth_date: newClient.birthDate || undefined,
      birth_place: newClient.birthPlace || "",
      id_type: newClient.idType || "",
      id_number: newClient.idNumber || "",
      id_issue_date: newClient.idIssueDate || undefined,
      id_issue_place: newClient.idIssuePlace || "",
      id_duplicata_date: newClient.idDuplicataDate || undefined,
      id_duplicata_place: newClient.idDuplicataPlace || "",
      nif: newClient.nif || "",
      stat: newClient.stat || "",
      rcs: newClient.rcs || "",
      representative_name: newClient.repFirstName || "",
      representative_role: newClient.repRole || "",
    };
    const { lifecycle_status: _lifecycleStatus, ...customerChanges } = payload;
    if (!isEditingClient) {
      if (!customerCreationKeyRef.current) {
        const random = globalThis.crypto;
        if (typeof random?.randomUUID !== "function" && typeof random?.getRandomValues !== "function") {
          throw new Error("Votre navigateur ne peut pas sécuriser la création du client. Ouvrez l’application via son adresse HTTPS puis réessayez.");
        }
        customerCreationKeyRef.current = typeof random.randomUUID === "function"
          ? random.randomUUID()
          : Array.from(random.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
      }
      // Save the operation identity before the request: a lost response must be replayable.
      try {
        const saved = JSON.parse(localStorage.getItem(draftKey) || "{}");
        localStorage.setItem(draftKey, JSON.stringify({ ...saved, customerCreationKey: customerCreationKeyRef.current, newClient }));
      } catch {
        throw new Error("Impossible de sécuriser la reprise du client. Réessayez la sauvegarde avant de continuer.");
      }
    }
    await persistRecovery();
    const customer = isEditingClient && selectedClientId
      ? await updateCustomer(selectedClientId, customerChanges)
      : await createCustomer({ ...payload, idempotency_key: customerCreationKeyRef.current! });
    createdClientIdRef.current = customer.id;
    setIsEditingClient(false);
    setApiCustomers((current) => [...current.filter(item => item.id !== customer.id), customer]);
    setSelectedClientId(customer.id);
    setClientMode("existing");
    // Persist the returned identity before later uploads/document requests can fail or navigation occurs.
    try {
      const saved = JSON.parse(localStorage.getItem(draftKey) || "{}");
      localStorage.setItem(draftKey, JSON.stringify({ ...saved, selectedClientId: customer.id, clientMode: "existing", isEditingClient: false }));
    } catch { setDraftWarning("Le client est enregistré. La sauvegarde locale de la reprise est indisponible."); }
    return customer.id;
  };

  const uploadPendingAttachments = async (scope: {
    customerId: string;
    reservationDraftId?: string;
    hahitantsoaEventDraftId?: string;
  }) => {
    const pending = [
      ...Object.values(dedicatedAttachments).flatMap(pages => pages || []).map(attachment => ({ attachment, target: "dedicated" as const })),
      ...clientAttachments.map(attachment => ({ attachment, target: "client" as const })),
      ...paymentAttachments.map(attachment => ({ attachment, target: "payment" as const })),
    ].filter(({ attachment }) => !attachment.uploadedId);

    for (const { attachment, target } of pending) {
      if (!attachment.file) {
        throw new Error(`Sélectionnez à nouveau le fichier « ${attachment.name} » pour continuer.`);
      }
      if (currentUserId) await persistRecovery();
      const uploaded = currentUserId
        ? (await recoveryRef.current!.promoteFile(attachment.id, scope.reservationDraftId || scope.hahitantsoaEventDraftId ? "draft" : "customer").catch(recoveryActionFailed)).attachment
        : await uploadAttachment(attachment.file, attachment.category, {
        customerId: scope.customerId,
        reservationDraftId: scope.reservationDraftId,
        hahitantsoaEventDraftId: scope.hahitantsoaEventDraftId,
      }, undefined, attachment.label);
      const update = (current: Attachment[]) => current.map(item => (
        item.id === attachment.id ? { ...item, uploadedId: uploaded.id, file: undefined } : item
      ));
      const savedState = snapshotRef.current;
      const nextState = {
        ...savedState,
        clientAttachments: update((savedState.clientAttachments || []) as Attachment[]),
        paymentAttachments: update((savedState.paymentAttachments || []) as Attachment[]),
        dedicatedAttachments: Object.fromEntries(Object.entries((savedState.dedicatedAttachments || {}) as Record<string, Attachment[]>).map(([category, pages]) => [category, update(pages)])),
      };
      snapshotRef.current = nextState;
      localStorage.setItem(draftKey, JSON.stringify(nextState));
      if (target === "dedicated") {
        setDedicatedAttachments(current => Object.fromEntries(Object.entries(current).map(([category, pages]) => [category, update(pages || [])])) as Partial<Record<DedicatedAttachmentCategory, Attachment[]>>);
      } else if (target === "client") setClientAttachments(update);
      else setPaymentAttachments(update);
      await persistRecovery({ state: nextState });
    }
  };

  const issueProspectProforma = async (): Promise<{
    documentId: string;
    draftId: string;
    requiredDepositAmount?: number;
  }> => {
    if (!domain) {
      throw new Error("Sélectionnez un client et un volet avant d’émettre le proforma.");
    }
    if (compositionError) throw new Error(compositionError);
    await persistRecovery();
    const customerId = await ensureCustomerId();
    if (!Number.isInteger(proformaValidity) || proformaValidity < 1) {
      throw new Error("La durée de validité doit être d’au moins un jour.");
    }

    const isHahitantsoa = domain === "hahitantsoa";
    const details = isHahitantsoa ? hDetails : tDetails;
    if (!details.startDate || !details.startTime || !details.endDate || !details.endTime) {
      throw new Error("Renseignez les dates et heures de début et de fin avant d’émettre le proforma.");
    }

    const startAt = toTimezoneAwareIso(details.startDate, details.startTime);
    const endAt = toTimezoneAwareIso(details.endDate, details.endTime);
    const lines = selectedMaterials.map((material) => ({
      inventory_item_id: material.id,
      quantity: material.quantity,
      notes: (material as { notes?: string }).notes || "",
    }));
    const documentPayload = {
      template_key: isHahitantsoa ? "hahitantsoa.proforma.v1" : "titan.proforma.v1",
      proforma_validity_days: proformaValidity,
    };

    if (!isHahitantsoa && discountAmount > 0 && !discountReason.trim()) {
      throw new Error("Indiquez le motif de la remise avant d’émettre le proforma Titan.");
    }

    let emission: ProspectProformaEmission = prospectProformaEmission?.domain === domain
      ? prospectProformaEmission
      : { domain, htmlGenerated: false };
    if (!emission.draftId) {
      const customRef = useCustomReference && customPublicReference.trim() ? customPublicReference.trim() : undefined;
      if (isHahitantsoa) {
        const eventDraft = await createRecoverableDraft("hahitantsoa", {
          customer_id: customerId,
          public_reference: customRef,
          event_type: toHahitantsoaEventType(hDetails.eventType),
          event_name: resolveHahitantsoaEventName(hDetails, activeClient?.name, activeClient?.type === "Entreprise"),
          venue_name: hDetails.venue || undefined,
          location_details: hDetails.venue || undefined,
          service_notes: formatHahitantsoaServiceNotes(selectedServices),
          bare_rental_composition: hDetails.bareRentalComposition,
          start_at: startAt,
          end_at: endAt,
          rental_type: hDetails.rentalType === "Location + logistique" ? "logistics" : "bare",
          duration_option: hDetails.durationOption,
          guest_count: Number(hDetails.guests || 0),
          notes: formatHahitantsoaNotes(hDetails),
          lines,
        });
        emission = { ...emission, documentId: recoveryRef.current?.proformaId || emission.documentId, draftId: eventDraft.id };
      } else {
        const reservationDraft = await createRecoverableDraft("titan", {
          customer_id: customerId,
          public_reference: customRef,
          start_at: startAt,
          end_at: endAt,
          notes: `${tDetails.usageTypeOther || tDetails.usageType} - ${tDetails.destinationName || ""} - ${tDetails.destinationAddress || ""}`,
          delivery_fee: Number(deliveryFee) || 0,
          discount_amount: discountAmount,
          discount_reason: discountAmount > 0 ? discountReason.trim() : "",
          lines,
        });
        emission = {
          ...emission,
          documentId: recoveryRef.current?.proformaId || emission.documentId,
          draftId: reservationDraft.id,
          requiredDepositAmount: Number(reservationDraft.required_deposit_amount || "0"),
        };
      }
      snapshotRef.current = { ...snapshotRef.current, prospectProformaEmission: emission }; setProspectProformaEmission(emission);
    } else {
      const customRef = useCustomReference && customPublicReference.trim() ? customPublicReference.trim() : undefined;
      if (isHahitantsoa) {
        await updateHahitantsoaEventDraft(emission.draftId, {
          customer_id: customerId,
          public_reference: customRef,
          event_type: toHahitantsoaEventType(hDetails.eventType),
          event_name: resolveHahitantsoaEventName(hDetails, activeClient?.name, activeClient?.type === "Entreprise"),
          venue_name: hDetails.venue || undefined,
          location_details: hDetails.venue || undefined,
          service_notes: formatHahitantsoaServiceNotes(selectedServices),
          bare_rental_composition: hDetails.bareRentalComposition,
          start_at: startAt,
          end_at: endAt,
          rental_type: hDetails.rentalType === "Location + logistique" ? "logistics" : "bare",
          duration_option: hDetails.durationOption,
          guest_count: Number(hDetails.guests || 0),
          notes: formatHahitantsoaNotes(hDetails),
          lines,
          ...(selectedPackages.length > 0 ? { package_selections: selectedPackages } : {}),
        });
      } else {
        const updated = await updateReservationDraft(emission.draftId, {
          customer_id: customerId,
          public_reference: customRef,
          start_at: startAt,
          end_at: endAt,
          notes: `${tDetails.usageTypeOther || tDetails.usageType} - ${tDetails.destinationName || ""} - ${tDetails.destinationAddress || ""}`,
          delivery_fee: Number(deliveryFee) || 0,
          discount_amount: discountAmount,
          discount_reason: discountAmount > 0 ? discountReason.trim() : "",
          lines,
          ...(selectedPackages.length > 0 ? { package_selections: selectedPackages } : {}),
        });
        if (updated.required_deposit_amount !== undefined) {
          emission = { ...emission, requiredDepositAmount: Number(updated.required_deposit_amount) };
          snapshotRef.current = { ...snapshotRef.current, prospectProformaEmission: emission }; setProspectProformaEmission(emission);
        }
      }
    }

    if (!emission.draftId) {
      throw new Error("Le brouillon du proforma n’a pas pu être identifié.");
    }
    const draftId = emission.draftId;
    if (currentUserId) {
      let sourceId = emission.revisionKey
        ? emission.revisionSourceId || emission.documentId || emission.previousDocumentId
        : recoveryRef.current?.proformaId || emission.documentId || emission.previousDocumentId || undefined;
      if (!sourceId) {
        // Both official list selectors order by created_at, id; use the latest active proforma of this exact dossier.
        const documents = isHahitantsoa ? await getHahitantsoaEventDraftDocumentInstances(draftId) : await getReservationDraftDocumentInstances(draftId);
        sourceId = documents.filter(document => document.template_key === documentPayload.template_key && document.status !== "voided").at(-1)?.id;
      }
      if (!sourceId) throw new Error("Le proforma officiel du dossier n’a pas été retrouvé. Vos saisies sont conservées.");
      if (emission.needsRevision || (editingDraftContext.isEditing && !emission.htmlGenerated)) {
        emission = { ...emission, revisionKey: emission.revisionKey || crypto.randomUUID(), revisionSourceId: emission.revisionSourceId || sourceId };
      }
      snapshotRef.current = { ...snapshotRef.current, prospectProformaEmission: emission };
      setProspectProformaEmission(emission);
      localStorage.setItem(draftKey, JSON.stringify(snapshotRef.current));
      await persistRecovery({ state: { prospectProformaEmission: emission } });
      localStorage.setItem(draftKey, JSON.stringify({ ...snapshotRef.current, prospectProformaEmission: emission }));
      const options = { proforma_id: emission.revisionSourceId || sourceId, ...(emission.revisionKey ? { revision_key: emission.revisionKey } : {}) };
      const prepared = (await recoveryRef.current!.prepareProforma(proformaValidity, options).catch(recoveryActionFailed)).document;
      emission = { ...emission, needsRevision: false, documentId: prepared.id, htmlGenerated: prepared.status !== "prepared", documentPdfGenerated: Boolean(prepared.pdf_storage_path) };
      setDocumentReference(prepared.document_reference || prepared.reservation_public_reference || draftId);
      snapshotRef.current = { ...snapshotRef.current, prospectProformaEmission: emission };
      setProspectProformaEmission(emission);
    }

    await uploadPendingAttachments({
      customerId,
      ...(isHahitantsoa
        ? { hahitantsoaEventDraftId: draftId }
        : { reservationDraftId: draftId }),
    });

    let documentId = emission.documentId;
    if (!documentId) {
      const existing = currentUserId ? (isHahitantsoa ? await getHahitantsoaEventDraftDocumentInstances(draftId) : await getReservationDraftDocumentInstances(draftId)).find(document => document.template_key === documentPayload.template_key) : undefined;
      if (currentUserId && !existing) throw new Error("Le proforma officiel n’a pas été retrouvé. Le dossier est conservé ; réessayez sa lecture avant de continuer.");
      const document = existing || (isHahitantsoa
        ? await createHahitantsoaEventDraftDocumentInstance(draftId, documentPayload)
        : await createReservationDraftDocumentInstance(draftId, documentPayload));
      documentId = document.id;
      emission = { ...emission, documentId: document.id };
      setDocumentReference(
        document.document_reference || document.reservation_public_reference || draftId,
      );
      snapshotRef.current = { ...snapshotRef.current, prospectProformaEmission: emission }; setProspectProformaEmission(emission);
    }

    if (!documentId) {
      throw new Error("Le document proforma n’a pas pu être identifié.");
    }

    if (!emission.htmlGenerated) {
      if (isHahitantsoa) {
        await generateHahitantsoaEventDraftDocumentInstance(draftId, documentId);
      } else {
        await generateReservationDraftDocumentInstance(draftId, documentId);
      }
      emission = { ...emission, htmlGenerated: true };
      snapshotRef.current = { ...snapshotRef.current, prospectProformaEmission: emission }; setProspectProformaEmission(emission);
    }

    if (isHahitantsoa) {
      if (!emission.documentPdfGenerated) {
        await generateHahitantsoaEventDraftDocumentInstancePdf(draftId, documentId);
        emission = { ...emission, documentPdfGenerated: true };
        snapshotRef.current = { ...snapshotRef.current, prospectProformaEmission: emission }; setProspectProformaEmission(emission);
      }
    } else {
      if (!emission.documentPdfGenerated) {
        await generateReservationDraftDocumentInstancePdf(draftId, documentId);
        emission = { ...emission, documentPdfGenerated: true };
        snapshotRef.current = { ...snapshotRef.current, prospectProformaEmission: emission }; setProspectProformaEmission(emission);
      }
    }
    return { documentId, draftId, requiredDepositAmount: emission.requiredDepositAmount };
  };

  const ensureContractGenerated = async (): Promise<{ contract: Awaited<ReturnType<typeof convertProformaToContract>>; draftId: string }> => {
    await persistRecovery();
    let emission = prospectProformaEmission;
    let proformaDocumentId = emission?.documentId;
    if (!emission?.draftId || !proformaDocumentId) {
      const created = await issueProspectProforma();
      proformaDocumentId = created.documentId;
      emission = {
        domain: domain as Exclude<DomainType, null>,
        draftId: created.draftId,
        documentId: created.documentId,
        htmlGenerated: true,
      };
    }
    if (!emission?.draftId || !proformaDocumentId) {
      throw new Error("Le brouillon et le proforma sont requis avant de générer le contrat.");
    }
    const scope = domain === "hahitantsoa" ? "hahitantsoa" : "titan";
    const workflow = await getContractWorkflow(scope, emission.draftId).catch(() => null);
    let contract: Awaited<ReturnType<typeof convertProformaToContract>>;
    if (workflow?.initial_proposal_enabled) {
      await prepareInitialContractProposal(scope, emission.draftId, {
        proforma_id: proformaDocumentId,
      });
      const targetTemplateKey =
        scope === "hahitantsoa" ? "hahitantsoa.contract.v1" : "titan.material_contract.v1";
      const allDocs =
        scope === "hahitantsoa"
          ? await getHahitantsoaEventDraftDocumentInstances(emission.draftId)
          : await getReservationDraftDocumentInstances(emission.draftId);
      const generatedContract = allDocs
        .filter(
          (document) =>
            document.template_key === targetTemplateKey &&
            (document.status === "generated" || document.status === "issued"),
        )
        .sort(
          (a, b) =>
            Date.parse(b.created_at || "") - Date.parse(a.created_at || "") ||
            b.id.localeCompare(a.id),
        )[0];
      if (!generatedContract) {
        throw new Error("Le contrat versionné a été préparé mais reste introuvable.");
      }
      contract = generatedContract;
      setDocumentReference(
        contract.document_reference || contract.reservation_public_reference || emission.draftId,
      );
      if (domain === "hahitantsoa") {
        let discharge = allDocs.find((document) => document.template_key === "hahitantsoa.liability_release.v1");
        if (!discharge) {
          const payload = { template_key: "hahitantsoa.liability_release.v1", notes: "Décharge générée avec le contrat." };
          if (currentUserId) {
            await persistRecovery();
            discharge = (await recoveryRef.current!.createDischarge(payload).catch(recoveryActionFailed)).document;
          } else discharge = await createHahitantsoaEventDraftDocumentInstance(emission.draftId, payload);
        }
        if (discharge.status === "prepared") {
          await generateHahitantsoaEventDraftDocumentInstance(emission.draftId, discharge.id);
        }
        if (!discharge.pdf_storage_path) {
          await generateHahitantsoaEventDraftDocumentInstancePdf(emission.draftId, discharge.id);
        }
      }
      return { contract, draftId: emission.draftId };
    }
    contract = await convertProformaToContract(proformaDocumentId);
    setDocumentReference(
      contract.document_reference || contract.reservation_public_reference || emission.draftId,
    );
    if (domain === "hahitantsoa") {
      if (contract.status === "prepared") {
        await generateHahitantsoaEventDraftDocumentInstance(emission.draftId, contract.id);
      }
      if (!contract.pdf_storage_path) {
        await generateHahitantsoaEventDraftDocumentInstancePdf(emission.draftId, contract.id);
      }
      const documents = await getHahitantsoaEventDraftDocumentInstances(emission.draftId);
      let discharge = documents.find((document) => document.template_key === "hahitantsoa.liability_release.v1");
      if (!discharge) {
        const payload = { template_key: "hahitantsoa.liability_release.v1", notes: "Décharge générée avec le contrat." };
        if (currentUserId) {
          await persistRecovery();
          discharge = (await recoveryRef.current!.createDischarge(payload).catch(recoveryActionFailed)).document;
        } else discharge = await createHahitantsoaEventDraftDocumentInstance(emission.draftId, payload);
      }
      if (discharge.status === "prepared") {
        await generateHahitantsoaEventDraftDocumentInstance(emission.draftId, discharge.id);
      }
      if (!discharge.pdf_storage_path) {
        await generateHahitantsoaEventDraftDocumentInstancePdf(emission.draftId, discharge.id);
      }
    } else {
      if (contract.status === "prepared") {
        await generateReservationDraftDocumentInstance(emission.draftId, contract.id);
      }
      if (!contract.pdf_storage_path) {
        await generateReservationDraftDocumentInstancePdf(emission.draftId, contract.id);
      }
    }
    return { contract, draftId: emission.draftId };
  };

  const renderStepper = () => {
    const stages = [
      { label: "Client & volet", steps: [1, 2] },
      { label: "Date & disponibilité", steps: [3] },
      { label: "Offre & logistique", steps: [4, 5] },
      { label: editingDraftContext.isEditing ? "Vérification & Proforma" : "Vérification & documents", steps: editingDraftContext.isEditing ? [6, 7] : [6, 7, 8, 9] },
    ];
    return (
      <div className="flex items-center justify-between mb-8 overflow-x-auto pb-4 text-sm scrollbar-hide">
        {stages.map((stage, index) => {
          const isActive = stage.steps.includes(step);
          const reachedSteps = stage.steps.filter((stageStep) => stageStep <= maxReachedStep);
          const isReached = reachedSteps.length > 0;
          const targetStep = reachedSteps[0] ?? stage.steps[0];
          return (
            <React.Fragment key={stage.label}>
              <button
                type="button"
                disabled={!isReached}
                aria-current={isActive ? "step" : undefined}
                className={`flex items-center space-x-2 shrink-0 ${isReached ? 'cursor-pointer hover:opacity-80' : 'opacity-40'} transition-opacity disabled:cursor-not-allowed`}
                onClick={() => isReached && jumpTo(targetStep)}
              >
                <div className={`flex items-center justify-center w-8 h-8 rounded-full ${isActive ? 'bg-indigo-600 text-white shadow-md' : isReached ? 'bg-green-500 text-white' : 'border-2 border-slate-300 text-slate-500'} font-bold transition-all`}>
                  {isReached && !isActive ? <i className="fa-solid fa-check" aria-hidden="true"></i> : index + 1}
                </div>
                <span className={`font-semibold ${isActive ? 'text-slate-900' : isReached ? 'text-green-600' : 'text-slate-500'} hidden md:inline-block`}>{stage.label}</span>
              </button>
              {index < stages.length - 1 && <div className={`h-0.5 flex-1 mx-2 min-w-[10px] md:mx-4 md:min-w-[20px] ${isReached && !isActive ? 'bg-green-500' : 'bg-slate-200'} transition-colors`}></div>}
            </React.Fragment>
          );
        })}
      </div>
    );
  };

  const renderStep0 = () => (
    <div className="space-y-6 animate-fade-in">
      <div className="flex justify-between items-center mb-8">
        <h3 className="text-xl font-bold text-slate-800 text-center flex-1">Comment voulez-vous commencer ?</h3>
        {localStorage.getItem(draftKey) && (
           <button onClick={() => void restoreDraft()} className="px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-700 text-sm font-medium rounded-lg">
             Reprendre le brouillon
           </button>
        )}
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        <div 
          className="bg-white rounded-2xl border-2 border-transparent hover:border-indigo-300 p-8 shadow-sm cursor-pointer transition-all hover:shadow-md text-center"
          onClick={() => { setPath("client_first"); goNext("client_first"); }}
        >
          <div className="w-16 h-16 rounded-full bg-indigo-50 text-indigo-600 flex items-center justify-center text-2xl mx-auto mb-4">
            <i className="fa-solid fa-user"></i>
          </div>
          <h4 className="text-lg font-bold text-slate-800 mb-2">Commencer par le client</h4>
          <p className="text-sm text-slate-500">Le client vous contacte et vous identifiez d'abord son profil avant de définir le besoin.</p>
        </div>
        <div 
          className="bg-white rounded-2xl border-2 border-transparent hover:border-indigo-300 p-8 shadow-sm cursor-pointer transition-all hover:shadow-md text-center"
          onClick={() => { setPath("domain_first"); goNext("domain_first"); }}
        >
          <div className="w-16 h-16 rounded-full bg-emerald-50 text-emerald-600 flex items-center justify-center text-2xl mx-auto mb-4">
            <i className="fa-solid fa-layer-group"></i>
          </div>
          <h4 className="text-lg font-bold text-slate-800 mb-2">Commencer par le volet</h4>
          <p className="text-sm text-slate-500">Vous savez déjà s'il s'agit d'une location Titan ou d'un événement Hahitantsoa.</p>
        </div>
      </div>
    </div>
  );

  const startNewClient = () => {
    if (navigationSavingRef.current || serverDraftSaving) return;
    if (clientMode === "new" && !isEditingClient) return;
    const startsFreshIdentity = Boolean(createdClientIdRef.current || selectedClientId || isEditingClient);
    createdClientIdRef.current = null;
    snapshotRef.current = {};
    setSelectedClientId("");
    setIsEditingClient(false);
    setClientMode("new");
    if (startsFreshIdentity) {
      customerCreationKeyRef.current = null;
      setNewClient({ name: "", phone: "", email: "", additionalEmails: [], additionalPhones: [], type: "Particulier", notes: "", civilite: "", idType: "CIN" });
      setClientAttachments([]);
      setDedicatedAttachments({});
    }
    setSubmitError(null);
  };

  const startClientCorrection = () => {
    if (serverDraftSaving || navigationSavingRef.current) return;
    const customer = apiCustomers.find(item => item.id === selectedClientId);
    if (!customer) return;
    const mapped = mapCustomerToClient(customer);
    setNewClient({ ...newClient, ...mapped, idType: mapped.idType === "Passeport" ? "Passeport" : "CIN", civilite: mapped.civilite === "Monsieur" || mapped.civilite === "Madame" ? mapped.civilite : "", name: customer.display_name, notes: customer.notes || "", email: customer.email || "", phone: customer.phone || "",
      additionalEmails: (customer.contact_points || []).filter(point => point.kind === "email" && !point.is_primary).map(point => point.value),
      additionalPhones: (customer.contact_points || []).filter(point => point.kind === "phone" && !point.is_primary).map(point => point.value),
    });
    setIsEditingClient(true);
  };

  const renderClientStep = () => (
    <fieldset disabled={serverDraftSaving} className="m-0 min-w-0 bg-white rounded-2xl border border-slate-100 p-6 shadow-sm animate-fade-in">
      <h3 className="text-lg font-bold text-slate-800 mb-4">Sélection ou création du client</h3>
      {isReservationClientParam(param) && (
        <div className="mb-4">
           <button onClick={() => onNavigate('customer', selectedClientId)} className="text-slate-500 hover:text-slate-800 text-sm font-medium">
             <i className="fa-solid fa-arrow-left mr-2"></i> 
             Retour à la fiche {clients.find(c => c.id === selectedClientId)?.name || 'client'}
           </button>
        </div>
      )}
      {param && (param === 'hahitantsoa' || param === 'titan') && (
        <div className="bg-indigo-50 text-indigo-700 text-sm p-3 rounded-lg mb-6 border border-indigo-200 flex items-center gap-2">
          <i className="fa-solid fa-lock text-indigo-400"></i>
          Volet sélectionné : <strong>{param === 'hahitantsoa' ? 'Hahitantsoa' : 'Titan Rental'}</strong>
        </div>
      )}
      {isReservationClientParam(param) || (param && param.startsWith('PROS-')) ? (
        <div className="bg-indigo-50 text-indigo-700 text-sm p-4 rounded-lg mb-6 border border-indigo-200 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <i className="fa-solid fa-lock text-indigo-400"></i>
            <div>
              Quel volet pour <strong>{clients.find(c => c.id === selectedClientId)?.name || 'ce client'}</strong> ?
            </div>
          </div>
        </div>
      ) : (
      <div className="flex gap-4 mb-6">
        <button 
          className={`px-4 py-2 rounded-lg text-sm font-medium ${clientMode === 'existing' ? 'bg-indigo-50 text-indigo-700 border border-indigo-200' : 'bg-slate-50 text-slate-600 border border-transparent'}`}
          onClick={() => { if (serverDraftSaving || navigationSavingRef.current) return; setClientMode("existing"); setIsEditingClient(false); }}
        >
          Client existant
        </button>
        <button 
          className={`px-4 py-2 rounded-lg text-sm font-medium ${clientMode === 'new' ? 'bg-indigo-50 text-indigo-700 border border-indigo-200' : 'bg-slate-50 text-slate-600 border border-transparent'}`}
          onClick={startNewClient}
          disabled={serverDraftSaving}
        >
          Nouveau client
        </button>
      </div>
      )}

      {clientMode === "existing" && selectedClientId && !isEditingClient && <button type="button" className="mb-4 text-indigo-700 underline font-semibold" onClick={startClientCorrection}>Corriger les informations du client</button>}
      {isEditingClient && <p className="mb-4 text-sm text-indigo-700">Les corrections de cette fiche client seront enregistrées en continuant.</p>}
      {clientMode === "existing" && !isEditingClient && !isReservationClientParam(param) ? (
        <div className="space-y-4">
          <label className="block text-sm font-medium text-slate-700">Chercher un client existant</label>
          <div className="relative">
             <i className="fa-solid fa-search absolute left-3 top-3 text-slate-400"></i>
             <input type="text" className="w-full border border-slate-300 rounded-lg pl-10 pr-3 py-2 text-sm focus:ring-2 focus:ring-indigo-500 focus:outline-none" placeholder="Nom, téléphone, email ou ID..." value={clientSearchStr} onChange={(e) => setClientSearchStr(e.target.value)} />
          </div>
          <div className="max-h-60 overflow-y-auto border border-slate-200 rounded-lg bg-slate-50">
             {loadingClients ? (
               <div className="p-4 text-center text-sm text-blue-600 flex items-center justify-center gap-2">
                 <i className="fa-solid fa-spinner fa-spin"></i> Chargement des clients...
               </div>
             ) : errorClients ? (
               <div className="p-4 text-center text-sm text-rose-600 flex items-center justify-center gap-2">
                 <i className="fa-solid fa-triangle-exclamation"></i> {errorClients}
               </div>
             ) : null}
             {!loadingClients && !errorClients && (<>
             {clients.filter(c => c.name.toLowerCase().includes(clientSearchStr.toLowerCase()) || c.phone.includes(clientSearchStr) || (c.email && c.email.toLowerCase().includes(clientSearchStr.toLowerCase())) || c.id.toLowerCase().includes(clientSearchStr.toLowerCase())).map(c => (
                <div key={c.id} data-testid={`client-select-${c.id}`} className={`p-3 border-b border-slate-100 cursor-pointer hover:bg-indigo-50 flex items-center justify-between ${selectedClientId === c.id ? 'bg-indigo-50 border-l-4 border-l-indigo-600' : ''}`} onClick={() => { if (serverDraftSaving || navigationSavingRef.current) return; createdClientIdRef.current = null; setSelectedClientId(c.id); setIsEditingClient(false); }}>
                   <div>
                     <p className="font-bold text-slate-800 text-sm">{c.name} <span className="text-xs font-normal text-slate-500 bg-slate-200 px-1.5 py-0.5 rounded ml-2">{c.type}</span></p>
                     <p className="text-xs text-slate-500 mt-0.5">{c.phone} {c.email ? `• ${c.email}` : ''}</p>
                   </div>
                   {selectedClientId === c.id && <i className="fa-solid fa-check text-indigo-600"></i>}
                </div>
             ))}
             {clients.filter(c => c.name.toLowerCase().includes(clientSearchStr.toLowerCase()) || c.phone.includes(clientSearchStr) || (c.email && c.email.toLowerCase().includes(clientSearchStr.toLowerCase())) || c.id.toLowerCase().includes(clientSearchStr.toLowerCase())).length === 0 && (
                <div className="p-4 text-center text-sm text-slate-500">Aucun client trouvé.</div>
             )}
             <button type="button" className="w-full p-3 text-center text-sm font-medium text-indigo-600 cursor-pointer hover:bg-slate-100 bg-white sticky bottom-0 border-t border-slate-200 disabled:opacity-50" onClick={startNewClient} disabled={serverDraftSaving}>
                + Créer un nouveau client
             </button>
             </>)}
          </div>
        </div>
      ) : clientMode === "new" || isEditingClient ? (
        <div className="space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium text-slate-700 mb-1">Type</label>
              <select className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.type} onChange={e => setNewClient({...newClient, type: e.target.value as any})}>
                <option value="Particulier">Particulier</option>
                <option value="Entreprise">Entreprise</option>
              </select>
            </div>
            <div>
              <label className="block text-sm font-medium text-slate-700 mb-1">Email (optionnel)</label>
              <input type="email" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.email} onChange={e => setNewClient({...newClient, email: e.target.value})} placeholder="email@domaine.mg" />
            </div>
          </div>
          
          {newClient.type === "Particulier" ? (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="flex gap-2">
                <div className="w-1/3">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Civilité</label>
                  <select className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.civilite || ''} onChange={e => setNewClient({...newClient, civilite: e.target.value as any})}>
                    <option value="">-</option>
                    <option value="Monsieur">Monsieur</option>
                    <option value="Madame">Madame</option>
                  </select>
                </div>
                <div className="w-2/3">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Nom complet</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.name} onChange={e => setNewClient({...newClient, name: e.target.value})} placeholder="Ex: Jean Dupont" />
                </div>
              </div>
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">Contact</label>
                <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.phone} onChange={e => setNewClient({...newClient, phone: e.target.value})} placeholder="+261..." />
              </div>
              <div className="flex gap-2">
                <div className="w-1/2">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Né(e) le</label>
                  <input type="date" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.birthDate || ''} onChange={e => setNewClient({...newClient, birthDate: e.target.value})} />
                </div>
                <div className="w-1/2">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Né(e) à</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.birthPlace || ''} onChange={e => setNewClient({...newClient, birthPlace: e.target.value})} />
                </div>
              </div>
              <div className="flex gap-2">
                <div className="w-1/3">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Pièce</label>
                  <select className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.idType || 'CIN'} onChange={e => setNewClient({...newClient, idType: e.target.value as any})}>
                    <option value="CIN">CIN</option>
                    <option value="Passeport">Passeport</option>
                  </select>
                </div>
                <div className="w-2/3">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Numéro et pièce jointe</label>
                  <div className="flex flex-wrap items-center gap-2">
                    <input type="text" className="min-w-0 flex-1 basis-40 border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.idNumber || ''} onChange={e => setNewClient({...newClient, idNumber: e.target.value})} />
                    {renderDedicatedPages((newClient.idType || "CIN") as DedicatedAttachmentCategory)}
                    <label className="flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border border-dashed border-indigo-300 bg-indigo-50 px-3 py-2 text-xs font-semibold text-indigo-700 hover:bg-indigo-100">
                      <i className="fa-solid fa-paperclip" aria-hidden="true"></i> Ajouter
                      <input type="file" multiple className="sr-only" accept=".jpg,.jpeg,.png,.webp,.pdf" aria-label={`Ajouter une pièce jointe pour ${newClient.idType || "CIN"}`} onChange={e => { addDedicatedAttachment((newClient.idType || "CIN") as DedicatedAttachmentCategory, e.target.files); e.target.value = ""; }} />
                    </label>
                  </div>
                </div>
              </div>
              <div className="flex gap-2">
                <div className="w-1/2">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Délivrée le</label>
                  <input type="date" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.idIssueDate || ''} onChange={e => setNewClient({...newClient, idIssueDate: e.target.value})} />
                </div>
                <div className="w-1/2">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Délivrée à</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.idIssuePlace || ''} onChange={e => setNewClient({...newClient, idIssuePlace: e.target.value})} />
                </div>
              </div>
              <div className="flex gap-2">
                <div className="w-1/2">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Duplicata du (opt.)</label>
                  <input type="date" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.idDuplicataDate || ''} onChange={e => setNewClient({...newClient, idDuplicataDate: e.target.value})} />
                </div>
                <div className="w-1/2">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Duplicata à (opt.)</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.idDuplicataPlace || ''} onChange={e => setNewClient({...newClient, idDuplicataPlace: e.target.value})} />
                </div>
              </div>
              <div className="md:col-span-2">
                <label className="block text-sm font-medium text-slate-700 mb-1">Adresse / Demeurant à</label>
                <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.address || ''} onChange={e => setNewClient({...newClient, address: e.target.value})} />
              </div>
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="md:col-span-2">
                <label className="block text-sm font-medium text-slate-700 mb-1">Nom de l'entreprise</label>
                <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.name} onChange={e => setNewClient({...newClient, name: e.target.value})} placeholder="Ex: Ergon Group" />
              </div>
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">Contact</label>
                <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.phone} onChange={e => setNewClient({...newClient, phone: e.target.value})} placeholder="+261..." />
              </div>
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">NIF</label>
                <div className="flex flex-wrap items-center gap-2"><input type="text" className="min-w-0 flex-1 basis-40 border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.nif || ''} onChange={e => setNewClient({...newClient, nif: e.target.value})} />{renderDedicatedPages("NIF")}<label className="flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border border-dashed border-indigo-300 bg-indigo-50 px-3 py-2 text-xs font-semibold text-indigo-700 hover:bg-indigo-100"><i className="fa-solid fa-paperclip" aria-hidden="true"></i> Ajouter<input type="file" multiple className="sr-only" accept=".jpg,.jpeg,.png,.webp,.pdf" aria-label="Ajouter une pièce jointe pour NIF" onChange={e => { addDedicatedAttachment("NIF", e.target.files); e.target.value = ""; }} /></label></div>
              </div>
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">STAT</label>
                <div className="flex flex-wrap items-center gap-2"><input type="text" className="min-w-0 flex-1 basis-40 border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.stat || ''} onChange={e => setNewClient({...newClient, stat: e.target.value})} />{renderDedicatedPages("STAT")}<label className="flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border border-dashed border-indigo-300 bg-indigo-50 px-3 py-2 text-xs font-semibold text-indigo-700 hover:bg-indigo-100"><i className="fa-solid fa-paperclip" aria-hidden="true"></i> Ajouter<input type="file" multiple className="sr-only" accept=".jpg,.jpeg,.png,.webp,.pdf" aria-label="Ajouter une pièce jointe pour STAT" onChange={e => { addDedicatedAttachment("STAT", e.target.files); e.target.value = ""; }} /></label></div>
              </div>
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">RCS</label>
                <div className="flex flex-wrap items-center gap-2"><input type="text" className="min-w-0 flex-1 basis-40 border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.rcs || ''} onChange={e => setNewClient({...newClient, rcs: e.target.value})} />{renderDedicatedPages("RCS")}<label className="flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border border-dashed border-indigo-300 bg-indigo-50 px-3 py-2 text-xs font-semibold text-indigo-700 hover:bg-indigo-100"><i className="fa-solid fa-paperclip" aria-hidden="true"></i> Ajouter<input type="file" multiple className="sr-only" accept=".jpg,.jpeg,.png,.webp,.pdf" aria-label="Ajouter une pièce jointe pour RCS" onChange={e => { addDedicatedAttachment("RCS", e.target.files); e.target.value = ""; }} /></label></div>
              </div>
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">Nom et prénom du représentant</label>
                <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.repFirstName || ''} onChange={e => setNewClient({...newClient, repFirstName: e.target.value})} />
              </div>
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">Qualité du représentant</label>
                <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={newClient.repRole || ''} onChange={e => setNewClient({...newClient, repRole: e.target.value})} placeholder="Ex: Gérant" />
              </div>
            </div>
          )}
        </div>
          ) : null}

      {(clientMode === "new" || isEditingClient) && (
        <div className="mt-4 rounded-xl border border-indigo-100 bg-indigo-50/40 p-4">
          <h4 className="text-sm font-bold text-slate-800">Autres références de contact</h4>
          <p className="mt-1 text-xs text-slate-500">Ajoutez autant d’e-mails ou de téléphones que nécessaire.</p>
          <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-semibold text-slate-600">E-mails supplémentaires</label>
              {newClient.additionalEmails.map((value, index) => (
                <div className="mb-2 flex gap-2" key={`email-${index}`}>
                  <input aria-label={`E-mail supplémentaire ${index + 1}`} type="email" className="min-w-0 flex-1 rounded-lg border border-slate-300 p-2 text-sm" value={value} onChange={event => setNewClient(current => ({ ...current, additionalEmails: current.additionalEmails.map((item, itemIndex) => itemIndex === index ? event.target.value : item) }))} />
                  <button type="button" aria-label="Supprimer cet e-mail" className="rounded-lg px-3 text-rose-600 hover:bg-rose-50" onClick={() => setNewClient(current => ({ ...current, additionalEmails: current.additionalEmails.filter((_, itemIndex) => itemIndex !== index) }))}><i className="fa-solid fa-trash" aria-hidden="true" /></button>
                </div>
              ))}
              <button type="button" className="text-xs font-semibold text-indigo-700 hover:underline" onClick={() => setNewClient(current => ({ ...current, additionalEmails: [...current.additionalEmails, ""] }))}><i className="fa-solid fa-plus mr-1" aria-hidden="true" />Ajouter un e-mail</button>
            </div>
            <div>
              <label className="mb-1 block text-xs font-semibold text-slate-600">Téléphones supplémentaires</label>
              {newClient.additionalPhones.map((value, index) => (
                <div className="mb-2 flex gap-2" key={`phone-${index}`}>
                  <input aria-label={`Téléphone supplémentaire ${index + 1}`} type="tel" className="min-w-0 flex-1 rounded-lg border border-slate-300 p-2 text-sm" value={value} onChange={event => setNewClient(current => ({ ...current, additionalPhones: current.additionalPhones.map((item, itemIndex) => itemIndex === index ? event.target.value : item) }))} />
                  <button type="button" aria-label="Supprimer ce téléphone" className="rounded-lg px-3 text-rose-600 hover:bg-rose-50" onClick={() => setNewClient(current => ({ ...current, additionalPhones: current.additionalPhones.filter((_, itemIndex) => itemIndex !== index) }))}><i className="fa-solid fa-trash" aria-hidden="true" /></button>
                </div>
              ))}
              <button type="button" className="text-xs font-semibold text-indigo-700 hover:underline" onClick={() => setNewClient(current => ({ ...current, additionalPhones: [...current.additionalPhones, ""] }))}><i className="fa-solid fa-plus mr-1" aria-hidden="true" />Ajouter un téléphone</button>
            </div>
          </div>
        </div>
      )}

      {clientMode === "new" && (
        <div>
          <label className="block text-sm font-medium text-slate-700 mb-1" htmlFor="new-client-notes">Notes client</label>
          <textarea
            id="new-client-notes"
            className="w-full border border-slate-300 rounded-lg p-2.5 text-sm"
            rows={3}
            value={newClient.notes}
            onChange={e => setNewClient({...newClient, notes: e.target.value})}
            placeholder="Informations utiles concernant le client"
          />
        </div>
      )}

      <div className="mt-8 pt-6 border-t border-slate-100">
        <h4 className="text-md font-bold text-slate-800 mb-1">Pièces jointes client</h4>
        <p className="text-xs text-slate-500 mb-4">Ajoutez les documents complémentaires du client. Les documents légaux restent attachés à leur champ ci-dessus.</p>
        <div className="mb-4 rounded-xl border border-slate-200 bg-white p-3">
          <p className="mb-2 text-sm font-semibold text-slate-800">Autres pièces jointes client</p>
          <div className="flex flex-wrap items-end gap-3">
            <label className="text-xs font-semibold text-slate-600">Intitulé<input id="clientAttachmentLabel" className="mt-1 block rounded-lg border border-slate-300 p-2 text-sm" placeholder="Ex. justificatif domicile" /></label>
            <label className="text-xs font-semibold text-slate-600">Type<select id="clientCat" className="mt-1 block min-w-[180px] rounded-lg border border-slate-300 bg-white p-2 text-sm"><option value="Justificatif domicile">Justificatif domicile</option><option value="Logo">Logo</option><option value="Pièce jointe email">Pièce jointe email</option><option value="Autre">Autre</option></select></label>
            <input type="file" multiple id="clientFile" className="text-sm file:mr-4 file:rounded-full file:border-0 file:bg-indigo-50 file:px-4 file:py-2 file:font-semibold file:text-indigo-700" accept=".jpg,.jpeg,.png,.webp,.pdf" />
            <button type="button" className="min-h-11 rounded-lg bg-slate-100 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-200" onClick={() => { const cat = (document.getElementById('clientCat') as HTMLSelectElement).value; const label = (document.getElementById('clientAttachmentLabel') as HTMLInputElement).value; const fileInput = document.getElementById('clientFile') as HTMLInputElement; if (!label.trim()) { showToastMsg("Indiquez l'intitulé de la pièce jointe.", "warning"); return; } addAttachment('client', cat, fileInput.files, label); fileInput.value = ""; (document.getElementById('clientAttachmentLabel') as HTMLInputElement).value = ""; }}><i className="fa-solid fa-plus mr-1" aria-hidden="true"></i> Ajouter</button>
          </div>
        </div>
        {clientAttachments.length === 0 ? (
          <p className="text-sm text-slate-400 italic">Aucune pièce jointe enregistrée.</p>
        ) : (
          <ul className="space-y-2">
            {clientAttachments.map(att => (
              <li key={att.id} className="flex justify-between items-center bg-slate-50 px-4 py-2 rounded-lg text-sm border border-slate-100">
                <span><span className="font-semibold text-slate-700">{att.label || att.category} :</span> <span className="text-slate-600">{att.name}</span> <span className={att.uploadedId ? "text-emerald-600" : "text-amber-600"}>{att.uploadedId ? "(enregistrée)" : "(à téléverser)"}</span></span>
                <button className="text-red-400 hover:text-red-600" onClick={() => removeAttachment('client', att.id)} title="Supprimer">
                  <i className="fa-solid fa-trash"></i>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="flex justify-between mt-8 pt-4 border-t border-slate-100">
        <button className="px-4 py-2 text-slate-500 hover:text-slate-700 font-medium text-sm" onClick={goBack}>Retour</button>
        <button 
          className="px-4 py-2 bg-indigo-600 text-white rounded-lg font-medium text-sm disabled:opacity-50"
          onClick={goNext}
          disabled={!activeClient || serverDraftSaving}
        >
          Continuer
        </button>
      </div>
    </fieldset>
  );

  const renderDomainStep = () => (
    <div className="bg-white rounded-2xl border border-slate-100 p-6 shadow-sm animate-fade-in">
      {(isReservationClientParam(param) || (param && param.startsWith('PROS-'))) && (
        <div className="mb-6 pb-4 border-b border-slate-100">
           <button onClick={() => onNavigate('customer', selectedClientId)} className="text-slate-500 hover:text-slate-800 text-sm font-medium flex items-center">
             <i className="fa-solid fa-arrow-left mr-2"></i> 
             Retour à la fiche {clients.find(c => c.id === selectedClientId)?.name || 'client'}
           </button>
        </div>
      )}
      <h3 className="text-lg font-bold text-slate-800 mb-6">Choix du volet métier</h3>
      {isReservationClientParam(param) || (param && param.startsWith('PROS-')) && (
        <div className="mb-6 bg-slate-50 border border-slate-200 rounded-lg p-4 flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div>
            <p className="text-sm text-slate-500 font-medium">Quel volet pour <span className="font-bold text-slate-800">{clients.find(c => c.id === selectedClientId)?.name || 'ce client'}</span> ?</p>
          </div>
        </div>
      )}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        <div 
          className={`border-2 rounded-xl p-6 cursor-pointer transition-colors ${domain === 'hahitantsoa' ? 'border-indigo-600 bg-indigo-50' : 'border-slate-200 hover:border-indigo-300'}`}
          onClick={() => setDomain('hahitantsoa')}
        >
          <div className="flex items-center gap-3 mb-2">
            <i className="fa-solid fa-champagne-glasses text-indigo-600 text-xl"></i>
            <h4 className="font-bold text-slate-800">Hahitantsoa</h4>
          </div>
          <p className="text-sm text-slate-600">Événement complet (mariage, séminaire). Inclut local, matériels, services, et règles événementielles.</p>
        </div>
        <div 
          className={`border-2 rounded-xl p-6 cursor-pointer transition-colors ${domain === 'titan' ? 'border-amber-500 bg-amber-50' : 'border-slate-200 hover:border-amber-300'}`}
          onClick={() => setDomain('titan')}
        >
          <div className="flex items-center gap-3 mb-2">
            <i className="fa-solid fa-box text-amber-600 text-xl"></i>
            <h4 className="font-bold text-slate-800">Titan Rental</h4>
          </div>
          <p className="text-sm text-slate-600">Location pure de matériels et packs. Aucun local ni prestation de service.</p>
        </div>
      </div>

      <div className="flex justify-between mt-8 pt-4 border-t border-slate-100">
        <button className="px-4 py-2 text-slate-500 hover:text-slate-700 font-medium text-sm" onClick={goBack}>Retour</button>
        <button 
          className="px-4 py-2 bg-indigo-600 text-white rounded-lg font-medium text-sm disabled:opacity-50"
          onClick={goNext}
          disabled={!domain}
        >
          Continuer
        </button>
      </div>
    </div>
  );

  const renderDetailsStep = () => {
    if (domain === 'hahitantsoa') {
      return (
        <div className="bg-white rounded-2xl border border-slate-100 p-6 shadow-sm animate-fade-in">
          <h3 className="text-lg font-bold text-slate-800 mb-4">Détails Événement (Hahitantsoa)</h3>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="block text-sm font-medium text-slate-700 mb-1">Type d'événement</label>
              <select className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.eventType} onChange={e => setHDetails({...hDetails, eventType: e.target.value})}>
                <option value="">Sélectionner un type</option>
                {HAHITANTSOA_EVENT_TYPES.map(et => (
                  <option key={et} value={et}>{et}</option>
                ))}
              </select>
              {hDetails.eventType === 'Autre' && (
                <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm mt-2" value={hDetails.eventTypeOther} onChange={e => setHDetails({...hDetails, eventTypeOther: e.target.value})} placeholder="Préciser le type d'événement" />
              )}
            </div>
            <div className="relative">
              <label className="block text-sm font-medium text-slate-700 mb-1">Local / Lieu</label>
              {errorVenues ? (
                <div className="flex items-center justify-between border border-rose-200 bg-rose-50 text-rose-700 p-2.5 rounded-lg text-sm" role="alert">
                  <div className="flex items-center gap-2">
                    <i className="fa-solid fa-circle-exclamation text-rose-600"></i>
                    <span>Erreur de chargement des locaux : {errorVenues}</span>
                  </div>
                  <button
                    type="button"
                    onClick={() => fetchVenues()}
                    className="text-xs text-rose-800 underline font-semibold hover:text-rose-950 ml-2"
                  >
                    Réessayer
                  </button>
                </div>
              ) : loadingVenues ? (
                <div className="flex items-center gap-2 border border-slate-200 bg-slate-50 text-slate-600 p-2.5 rounded-lg text-sm">
                  <i className="fa-solid fa-spinner fa-spin text-indigo-500"></i>
                  <span>Chargement des locaux...</span>
                </div>
              ) : venues && venues.length > 0 ? (
                <div className="flex flex-col gap-2 relative">
                  <div className="flex items-center justify-between border border-slate-200 bg-slate-50 p-2.5 rounded-lg text-sm">
                    <div className="flex items-center gap-2">
                      <i className="fa-solid fa-map-marker-alt text-indigo-500"></i>
                      <span className="font-medium text-slate-800">
                        {hDetails.venue === defaultVenueName ? 'Local par défaut' : 'Local choisi'} : {hDetails.venue || defaultVenueName}
                      </span>
                    </div>
                    <button type="button" onClick={() => setShowVenueSelector(!showVenueSelector)} className="text-xs text-indigo-600 hover:text-indigo-800 font-semibold px-2 py-1 bg-indigo-50 rounded hover:bg-indigo-100 transition-colors">Changer</button>
                  </div>
                  {showVenueSelector && (
                    <div className="absolute top-full left-0 right-0 mt-1 bg-white border border-slate-200 rounded-lg shadow-lg z-10 p-2 space-y-1">
                      {venues.filter(v => v.type === 'location_event' && v.active).map(v => (
                        <div key={v.id} onClick={() => { setHDetails({...hDetails, venue: v.name}); setShowVenueSelector(false); }} className={`p-2 rounded cursor-pointer text-sm font-medium hover:bg-slate-50 ${hDetails.venue === v.name ? 'bg-indigo-50 text-indigo-700' : 'text-slate-700'}`}>
                          <div>{v.name}</div>
                          {v.capacity && <div className="text-xs text-slate-500 font-normal">{v.capacity}</div>}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ) : (
                <div className="flex items-center gap-2 border border-amber-200 bg-amber-50 text-amber-700 p-2.5 rounded-lg text-sm">
                  <i className="fa-solid fa-triangle-exclamation"></i>
                  <span>Aucun local actif configuré</span>
                </div>
              )}
            </div>

            <div className="md:col-span-2 pt-4 border-t border-slate-100">
              <h4 className="font-bold text-slate-800 mb-4">Personnes concernées / Référents</h4>
            </div>
            {hDetails.eventType === 'Mariage' && activeClient?.type !== 'Entreprise' ? (
              <>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Marié(e) 1</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.mariageGroomName || ''} onChange={e => setHDetails({...hDetails, mariageGroomName: e.target.value})} />
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Marié(e) 2</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.mariageBrideName || ''} onChange={e => setHDetails({...hDetails, mariageBrideName: e.target.value})} />
                </div>
                <div className="md:col-span-2">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Contact référent (opt.)</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.mariageReferentName || ''} onChange={e => setHDetails({...hDetails, mariageReferentName: e.target.value})} />
                </div>
              </>
            ) : hDetails.eventType === 'Fiançailles' ? (
              <>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Fiancé(e) 1</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.fiancaillesPerson1 || ''} onChange={e => setHDetails({...hDetails, fiancaillesPerson1: e.target.value})} />
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Fiancé(e) 2</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.fiancaillesPerson2 || ''} onChange={e => setHDetails({...hDetails, fiancaillesPerson2: e.target.value})} />
                </div>
              </>
            ) : hDetails.eventType === 'Baptême' ? (
              <>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Nom/prénom de l'enfant</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.baptemeChildName || ''} onChange={e => setHDetails({...hDetails, baptemeChildName: e.target.value})} />
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Nom/prénom parent/tuteur</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.baptemeParentName || ''} onChange={e => setHDetails({...hDetails, baptemeParentName: e.target.value})} />
                </div>
                <div className="md:col-span-2">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Date de baptême (si différente de l'événement)</label>
                  <input type="date" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.baptemeDate || ''} onChange={e => setHDetails({...hDetails, baptemeDate: e.target.value})} />
                </div>
              </>
            ) : (
              <div className="md:col-span-2">
                <label className="block text-sm font-medium text-slate-700 mb-1">Personnes concernées / Référents événement (optionnel)</label>
                <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.otherReferentName || ''} onChange={e => setHDetails({...hDetails, otherReferentName: e.target.value})} />
              </div>
            )}
            
            <div className="md:col-span-2 pt-4 border-t border-slate-100">
              <h4 className="font-bold text-slate-800 mb-4">Type de location</h4>
            </div>
            <div className="md:col-span-2">
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                {HAHITANTSOA_RENTAL_TYPES.map(opt => (
                  <label key={opt} className={`border p-3 rounded-lg flex items-center gap-3 cursor-pointer transition-colors ${hDetails.rentalType === opt ? 'border-indigo-600 bg-indigo-50 text-indigo-700' : 'border-slate-300 hover:border-indigo-400'}`}>
                    <input type="radio" name="rentalType" value={opt} checked={hDetails.rentalType === opt} onChange={(e) => {
                      const newType = e.target.value;
                      setHDetails({
                        ...hDetails,
                        rentalType: newType,
                        logisticsPrice: newType === 'Location + logistique' ? (hDetails.logisticsPrice || 0) : 0,
                      });
                    }} className="w-4 h-4 text-indigo-600" />
                    <span className="font-medium text-sm">{opt}</span>
                  </label>
                ))}
              </div>
            </div>

            <div className="md:col-span-2 pt-4 border-t border-slate-100">
              <div className="flex justify-between items-center mb-4">
                <h4 className="font-bold text-slate-800">Date et horaires de l'événement</h4>
                <div className="flex gap-2">
                  <button type="button" onClick={() => {
                    const d = new Date();
                    setHDetails(p => ({...p, startDate: calendarDate(d), endDate: calendarDate(d)}));
                  }} className="px-2 py-1 bg-slate-100 text-slate-600 rounded text-xs hover:bg-slate-200 font-medium transition-colors">Aujourd'hui</button>
                  <button type="button" onClick={() => {
                    const d = new Date();
                    d.setDate(d.getDate() + 1);
                    setHDetails(p => ({...p, startDate: calendarDate(d), endDate: calendarDate(d)}));
                  }} className="px-2 py-1 bg-slate-100 text-slate-600 rounded text-xs hover:bg-slate-200 font-medium transition-colors">Demain</button>
                  <button type="button" onClick={() => {
                    const d = new Date();
                    d.setDate(d.getDate() + (6 - d.getDay()));
                    setHDetails(p => ({...p, startDate: calendarDate(d), endDate: calendarDate(d)}));
                  }} className="px-2 py-1 bg-slate-100 text-slate-600 rounded text-xs hover:bg-slate-200 font-medium transition-colors">Ce Samedi</button>
                </div>
              </div>

              <div className="mb-4">
                <AvailabilityDatePicker
                  mode="inline"
                  selectedDate={hDetails.startDate}
                  showHahitantsoaVenueOccupancy
                  showAvailabilityPreview
                  venueName={hDetails.venue}
                  domain="hahitantsoa"
                  disableIfVenueReserved={Boolean(hDetails.venue)}
                  onDateSelect={(dateStr: string) => {
                    let endDate = dateStr;
                    if (hDetails.durationOption === "night_2") {
                      const dt = new Date(dateStr + "T12:00:00");
                      dt.setDate(dt.getDate() + 1);
                      endDate = calendarDate(dt);
                    }
                    setHDetails(p => ({ ...p, startDate: dateStr, endDate }));
                  }}
                  allowPast={false}
                />
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="flex gap-2">
                  <div className="flex-1">
                    <label className="block text-sm font-medium text-slate-700 mb-1">Date début</label>
                    <input type="date" min={calendarDate(new Date())} className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" aria-label="Date début événement" value={hDetails.startDate} onChange={e => {
                        let endDate = e.target.value;
                        if (hDetails.durationOption === "night_2" && e.target.value) {
                          const dt = new Date(e.target.value + "T12:00:00");
                          dt.setDate(dt.getDate() + 1);
                          endDate = calendarDate(dt);
                        }
                        setHDetails({...hDetails, startDate: e.target.value, endDate});
                    }} />
                  </div>
                  <div className="w-1/3">
                    <label className="block text-sm font-medium text-slate-700 mb-1">Heure début</label>
                    <input type="time" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" aria-label="Heure début événement" value={hDetails.startTime} onChange={e => setHDetails({...hDetails, startTime: e.target.value})} />
                  </div>
                </div>
                <div className="flex gap-2">
                  <div className="flex-1">
                    <label className="block text-sm font-medium text-slate-700 mb-1">Date fin</label>
                    <input disabled type="date" min={hDetails.startDate || calendarDate(new Date())} className={`w-full border rounded-lg p-2.5 text-sm bg-slate-50 text-slate-500 border-slate-200 cursor-not-allowed`} aria-label="Date fin événement" value={hDetails.endDate} onChange={e => setHDetails({...hDetails, endDate: e.target.value})} />
                  </div>
                  <div className="w-1/3">
                    <label className="block text-sm font-medium text-slate-700 mb-1">Heure fin</label>
                    <input disabled type="time" className="w-full border border-slate-200 bg-slate-50 text-slate-500 rounded-lg p-2.5 text-sm cursor-not-allowed" aria-label="Heure fin événement" value={hDetails.endTime} onChange={e => setHDetails({...hDetails, endTime: e.target.value})} />
                  </div>
                </div>
              </div>

              {hDetails.startDate && hDetails.endDate && hDetails.endDate < hDetails.startDate && (
                <div className="mt-2 text-rose-600 text-sm font-medium flex items-center gap-2">
                  <i className="fa-solid fa-triangle-exclamation"></i> La date de fin ne peut pas être antérieure à la date de début.
                </div>
              )}
              {hDetails.startDate && hDetails.endDate && hDetails.startDate === hDetails.endDate && hDetails.startTime && hDetails.endTime && hDetails.endTime <= hDetails.startTime && (
                <div className="mt-2 text-rose-600 text-sm font-medium flex items-center gap-2">
                  <i className="fa-solid fa-triangle-exclamation"></i> L'heure de fin doit être postérieure à l'heure de début pour une même date.
                </div>
              )}
            </div>

            <div className="md:col-span-2 pt-4 border-t border-slate-100">
              <h4 className="font-bold text-slate-800 mb-1">Formule horaire</h4>
              <p className="text-xs text-slate-500 mb-4">La durée et son montant sont enregistrés puis recalculés par le dossier Hahitantsoa.</p>
            </div>
            <div className="md:col-span-2 space-y-2">
              {HAHITANTSOA_DURATION_OPTIONS.map(opt => {
                const isNight1 = opt.key === "night_1";
                const isNight2 = opt.key === "night_2";

                return (
                  <div key={opt.key} className={`border p-3 rounded-lg transition-colors ${hDetails.durationOption === opt.key ? 'border-indigo-600 bg-indigo-50' : 'border-slate-300 hover:border-indigo-400'}`}>
                    <label className="flex items-start gap-3 cursor-pointer">
                      <input type="radio" name="durationOption" value={opt.key} checked={hDetails.durationOption === opt.key} onChange={() => {
                        const updates: Partial<HahitantsoaDetails> = { durationOption: opt.key };

                        const startDate = hDetails.startDate || calendarDate(new Date());
                        if (!hDetails.startDate) updates.startDate = startDate;

                        let endDate = startDate;
                        if (opt.key === "night_2") {
                          updates.endTime = opt.endTime;
                          const d = new Date(startDate);
                          d.setDate(d.getDate() + 1);
                          endDate = calendarDate(d);
                        } else updates.endTime = opt.endTime;
                        updates.endDate = endDate;
                        setHDetails({...hDetails, ...updates});
                      }} className="w-4 h-4 mt-0.5 text-indigo-600" />
                      <div className="flex-1">
                        <span className={`font-medium text-sm block ${hDetails.durationOption === opt.key ? 'text-indigo-700' : 'text-slate-800'}`}>{opt.label}</span>
                        <span className="text-xs text-slate-500">
                          {isNight1 ? 'Sans sécurité nocturne.' : isNight2 ? 'Avec sécurité nocturne.' : 'Sortie le jour même.'}
                        </span>
                      </div>
                    </label>
                  </div>
                );
              })}
              <p className="text-xs text-slate-500 mt-2"><i className="fa-solid fa-info-circle mr-1"></i>Cette option pré-remplira l'heure de fin et ajustera automatiquement le tarif horaire.</p>
            </div>

            <div className="md:col-span-2 pt-4 border-t border-slate-100">
              <h4 className="font-bold text-slate-800 mb-4">Autres informations</h4>
            </div>
            <div>
              <label className="block text-sm font-medium text-slate-700 mb-1">Nombre d'invités estimé</label>
              <input type="number" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={hDetails.guests} onChange={e => setHDetails({...hDetails, guests: e.target.value})} placeholder="Ex: 200" />
            </div>
            <div className="md:col-span-2">
              <label className="block text-sm font-medium text-slate-700 mb-1">Remarques</label>
              <textarea className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" rows={2} value={hDetails.remarks} onChange={e => setHDetails({...hDetails, remarks: e.target.value})} placeholder="Notes spécifiques..."></textarea>
              {(hDetails.rentalType === "Location nue" || hDetails.rentalType === "Location + logistique") && <BareRentalCompositionEditor value={hDetails.bareRentalComposition || []} onChange={value => setHDetails(current => ({ ...current, bareRentalComposition: value }))} />}
            </div>
          </div>

          {/* Récapitulatif du total des choix faits dans cette étape */}
          <div className="mt-6 bg-indigo-50/80 p-5 rounded-xl border border-indigo-100">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <div>
                <span className="font-bold text-indigo-950 text-sm block flex items-center gap-2">
                  <i className="fa-solid fa-receipt text-indigo-600"></i> Récapitulatif des choix de l'étape :
                </span>
                <span className="text-xs text-indigo-700">
                  {hDetails.venue || 'Local par défaut'} • {hDetails.rentalType} • {HAHITANTSOA_DURATION_OPTIONS.find(o => o.key === hDetails.durationOption)?.label || hDetails.durationOption}
                </span>
              </div>
              <div className="sm:text-right">
                <span className="text-xs text-slate-500 block">Total</span>
                <span className="text-xl font-black text-indigo-700">{hahitantsoaSpaceRentalAmount.toLocaleString('fr-FR')} Ar</span>
              </div>
            </div>
          </div>

          <div className="flex justify-between mt-8 pt-4 border-t border-slate-100">
            <button className="px-4 py-2 text-slate-500 hover:text-slate-700 font-medium text-sm" onClick={goBack}>Retour</button>
            <div className="flex items-center gap-2">
              {editingDraftContext.isEditing && (
                <button
                  type="button"
                  data-testid="jump-to-proforma-step-btn-hahi"
                  onClick={() => jumpTo(7)}
                  className="px-4 py-2 bg-amber-500 hover:bg-amber-600 text-white rounded-lg font-bold text-sm transition-colors shadow-2xs cursor-pointer flex items-center gap-1.5"
                >
                  <i className="fa-solid fa-bolt"></i>
                  <span>Aller au Proforma</span>
                </button>
              )}
              <button className="px-4 py-2 bg-indigo-600 text-white rounded-lg font-medium text-sm" onClick={goNext}>
                {hDetails.rentalType === 'Location nue' ? 'Suivant (Services)' : 'Aller au catalogue / articles et packs'}
              </button>
            </div>
          </div>
        </div>
      );
    } else {
      return (
        <div className="bg-white rounded-2xl border border-slate-100 p-6 shadow-sm animate-fade-in">
          <h3 className="text-lg font-bold text-slate-800 mb-4">Détails Location (Titan)</h3>
          <div className="bg-amber-50 text-amber-800 p-3 rounded-lg text-xs mb-4">
            <i className="fa-solid fa-info-circle mr-2"></i><strong>Rappel Titan :</strong> Aucun champ lié à un local ou un service événementiel ne doit figurer ici. Uniquement de la location de matériels.
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div className="md:col-span-2">
              <h4 className="font-bold text-slate-800 mb-2">Destination de la location</h4>
            </div>
            
            <div>
              <label className="block text-sm font-medium text-slate-700 mb-1">Type d'usage</label>
              <select aria-label="Type d'usage" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.usageType} onChange={e => setTDetails({...tDetails, usageType: e.target.value})}>
                <option value="Mariage">Mariage</option>
                <option value="Anniversaire">Anniversaire</option>
                <option value="Séminaire / réunion">Séminaire / réunion</option>
                <option value="Événement entreprise">Événement entreprise</option>
                <option value="Cérémonie familiale">Cérémonie familiale</option>
                <option value="Autre">Autre</option>
              </select>
            </div>
            
            {tDetails.usageType === "Autre" ? (
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">Précisez l'usage</label>
                <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.usageTypeOther} onChange={e => setTDetails({...tDetails, usageTypeOther: e.target.value})} placeholder="Précisez..." />
              </div>
            ) : (
              <div className="hidden md:block"></div>
            )}

            <div className="md:col-span-2">
              <label className="block text-sm font-medium text-slate-700 mb-1">Nom du lieu</label>
              <input aria-label="Nom du lieu" type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.destinationName} onChange={e => setTDetails({...tDetails, destinationName: e.target.value})} placeholder="Ex: Espace Fitiavana, Villa privée, Salle communale, Domicile client" />
            </div>

            <div>
              <label className="block text-sm font-medium text-slate-700 mb-1">Commune / Ville</label>
              <input aria-label="Commune ou ville" type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.destinationCity} onChange={e => setTDetails({...tDetails, destinationCity: e.target.value})} placeholder="Ex: Antananarivo" />
            </div>
            <div className="md:col-span-2">
              <label className="block text-sm font-medium text-slate-700 mb-1">Adresse complète</label>
              <input aria-label="Adresse complète" type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.destinationAddress} onChange={e => setTDetails({...tDetails, destinationAddress: e.target.value})} placeholder="Ex: Lot XYZ Ambohibao" />
            </div>
            <div className="md:col-span-2 grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">Contact sur place</label>
                <input aria-label="Contact sur place" type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.destinationContactName} onChange={e => setTDetails({...tDetails, destinationContactName: e.target.value})} placeholder="Ex: Jean" />
              </div>
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">Téléphone contact</label>
                <input aria-label="Téléphone contact" type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.destinationContactPhone} onChange={e => setTDetails({...tDetails, destinationContactPhone: e.target.value})} placeholder="Ex: 034 00 000 00" />
              </div>
            </div>
            
            <div className="md:col-span-2 bg-slate-50 border border-slate-200 p-4 rounded-xl">
              <div className="flex justify-between items-center mb-4">
                <label className="block text-sm font-bold text-slate-700">Coordonnées GPS & Accès</label>
                <button 
                  type="button"
                  className="px-3 py-1.5 bg-indigo-100 text-indigo-700 hover:bg-indigo-200 rounded text-xs font-semibold flex items-center gap-2 transition-colors"
                  onClick={() => {
                    if (navigator.geolocation) {
                      navigator.geolocation.getCurrentPosition(
                        (position) => {
                          setTDetails(prev => ({
                            ...prev, 
                            destinationLat: position.coords.latitude.toString(),
                            destinationLng: position.coords.longitude.toString()
                          }));
                        },
                        (error) => {
                          showToastMsg("Impossible de récupérer la position : " + error.message, 'error');
                        }
                      );
                    } else {
                      showToastMsg("La géolocalisation n'est pas supportée par ce navigateur.", 'error');
                    }
                  }}
                >
                  <i className="fa-solid fa-location-crosshairs"></i> Utiliser ma position actuelle
                </button>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
                <div>
                  <label className="block text-xs font-medium text-slate-600 mb-1">Latitude</label>
                  <input aria-label="Latitude" type="text" className="w-full border border-slate-300 rounded-lg p-2 text-sm" value={tDetails.destinationLat} onChange={e => setTDetails({...tDetails, destinationLat: e.target.value})} placeholder="Ex: -18.8792" />
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-600 mb-1">Longitude</label>
                  <input aria-label="Longitude" type="text" className="w-full border border-slate-300 rounded-lg p-2 text-sm" value={tDetails.destinationLng} onChange={e => setTDetails({...tDetails, destinationLng: e.target.value})} placeholder="Ex: 47.5079" />
                </div>
              </div>
              
              <div className="mb-4 text-sm">
                {(tDetails.destinationLat && tDetails.destinationLng) ? (
                  <a href={`https://www.google.com/maps/search/?api=1&query=${tDetails.destinationLat},${tDetails.destinationLng}`} target="_blank" rel="noopener noreferrer" className="text-blue-600 hover:underline flex items-center gap-2">
                    <i className="fa-solid fa-map-location-dot"></i> Ouvrir dans Google Maps (GPS)
                  </a>
                ) : tDetails.destinationAddress ? (
                  <a href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(tDetails.destinationAddress + (tDetails.destinationCity ? ', ' + tDetails.destinationCity : ''))}`} target="_blank" rel="noopener noreferrer" className="text-blue-600 hover:underline flex items-center gap-2">
                    <i className="fa-solid fa-map-location-dot"></i> Ouvrir dans Google Maps (Adresse)
                  </a>
                ) : null}
              </div>

              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">Note d'accès</label>
                <input aria-label="Note d'accès" type="text" className="w-full border border-slate-300 rounded-lg p-2 text-sm" value={tDetails.destinationAccessNote} onChange={e => setTDetails({...tDetails, destinationAccessNote: e.target.value})} placeholder="Ex: Portail bleu au fond de l'impasse" />
              </div>
            </div>

            <div className="md:col-span-2 pt-4 border-t border-slate-100">
              <h4 className="font-bold text-slate-800 mb-2">Période de location</h4>
              
              <div className="flex flex-wrap gap-2 mb-4 mt-2">
                <button type="button" onClick={() => { const s = calendarDate(new Date()); setTDetails(p => ({...p, startDate: s, endDate: s})) }} className="px-3 py-1.5 bg-slate-100 hover:bg-indigo-50 text-slate-700 hover:text-indigo-700 text-xs font-medium rounded border border-slate-200 transition-colors">Aujourd'hui</button>
                <button type="button" onClick={() => { const d = new Date(); d.setDate(d.getDate() + 1); const s = calendarDate(d); setTDetails(p => ({...p, startDate: s, endDate: s})) }} className="px-3 py-1.5 bg-slate-100 hover:bg-indigo-50 text-slate-700 hover:text-indigo-700 text-xs font-medium rounded border border-slate-200 transition-colors">Demain</button>
                <button type="button" onClick={() => { const d = new Date(); const day = d.getDay(); const diffToSat = (6 - day + 7) % 7; d.setDate(d.getDate() + diffToSat); const d2 = new Date(d); d2.setDate(d.getDate() + 1); setTDetails(p => ({...p, startDate: calendarDate(d), endDate: calendarDate(d2)})) }} className="px-3 py-1.5 bg-slate-100 hover:bg-indigo-50 text-slate-700 hover:text-indigo-700 text-xs font-medium rounded border border-slate-200 transition-colors">Ce week-end</button>
                <button type="button" onClick={() => { const d = new Date(); const day = d.getDay(); const diffToSat = day === 6 ? 7 : day === 0 ? 6 : 13 - day; d.setDate(d.getDate() + diffToSat); const d2 = new Date(d); d2.setDate(d.getDate() + 1); setTDetails(p => ({...p, startDate: calendarDate(d), endDate: calendarDate(d2)})) }} className="px-3 py-1.5 bg-slate-100 hover:bg-indigo-50 text-slate-700 hover:text-indigo-700 text-xs font-medium rounded border border-slate-200 transition-colors">Week-end prochain</button>
                <button type="button" onClick={() => { const d = new Date(); d.setDate(d.getDate() + 7); const s = calendarDate(d); setTDetails(p => ({...p, startDate: s, endDate: s})) }} className="px-3 py-1.5 bg-slate-100 hover:bg-indigo-50 text-slate-700 hover:text-indigo-700 text-xs font-medium rounded border border-slate-200 transition-colors">+7 jours</button>
                <button type="button" onClick={() => { const d = new Date(); d.setDate(d.getDate() + 14); const s = calendarDate(d); setTDetails(p => ({...p, startDate: s, endDate: s})) }} className="px-3 py-1.5 bg-slate-100 hover:bg-indigo-50 text-slate-700 hover:text-indigo-700 text-xs font-medium rounded border border-slate-200 transition-colors">+14 jours</button>
                <button type="button" onClick={() => setTDetails(p => ({...p, startDate: '', endDate: ''}))} className="px-3 py-1.5 bg-rose-50 hover:bg-rose-100 text-rose-600 text-xs font-medium rounded border border-rose-200 transition-colors ml-auto">Effacer</button>
              </div>

              <div className="mb-4">
                <AvailabilityDatePicker
                  mode="inline"
                  selectedDate={tDetails.startDate}
                  showAvailabilityPreview
                  showHahitantsoaVenueOccupancy
                  domain="titan"
                  disableIfVenueReserved={false}
                  disabledDates={titanClosedDays.map((closedDay) => closedDay.date)}
                  onDateSelect={(dateStr: string) => setTDetails((previous) => ({
                    ...previous,
                    startDate: dateStr,
                    endDate: !previous.endDate || previous.endDate < dateStr ? dateStr : previous.endDate,
                  }))}
                  allowPast={false}
                />
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="flex gap-2">
                  <div className="flex-1">
                    <label className="block text-sm font-medium text-slate-700 mb-1">Date début de location</label>
                    <input aria-label="Date début de location" type="date" min={calendarDate(new Date())} className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.startDate || ''} onChange={e => setTDetails({...tDetails, startDate: e.target.value})} />
                  </div>
                  <div className="w-1/3">
                    <label className="block text-sm font-medium text-slate-700 mb-1">Heure</label>
                    <input aria-label="Heure de début de location" type="time" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.startTime || ''} onChange={e => setTDetails({...tDetails, startTime: e.target.value})} />
                  </div>
                </div>
                <div className="flex gap-2">
                  <div className="flex-1">
                    <label className="block text-sm font-medium text-slate-700 mb-1">Date fin de location</label>
                    <input aria-label="Date fin de location" type="date" min={tDetails.startDate || calendarDate(new Date())} className={`w-full border rounded-lg p-2.5 text-sm ${tDetails.startDate && tDetails.endDate && tDetails.endDate < tDetails.startDate ? 'border-rose-500 bg-rose-50' : 'border-slate-300'}`} value={tDetails.endDate || ''} onChange={e => setTDetails({...tDetails, endDate: e.target.value})} />
                  </div>
                  <div className="w-1/3">
                    <label className="block text-sm font-medium text-slate-700 mb-1">Heure</label>
                    <input aria-label="Heure de fin de location" type="time" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.endTime || ''} onChange={e => setTDetails({...tDetails, endTime: e.target.value})} />
                  </div>
                </div>
              </div>

              {tDetails.startDate && tDetails.endDate && tDetails.endDate < tDetails.startDate && (
                <div className="mt-2 text-rose-600 text-sm font-medium flex items-center gap-2">
                  <i className="fa-solid fa-triangle-exclamation"></i> La date de fin ne peut pas être antérieure à la date de début.
                </div>
              )}
              {tDetails.startDate && tDetails.endDate && tDetails.startDate === tDetails.endDate && tDetails.startTime && tDetails.endTime && tDetails.endTime <= tDetails.startTime && (
                <div className="mt-2 text-rose-600 text-sm font-medium flex items-center gap-2">
                  <i className="fa-solid fa-triangle-exclamation"></i> L'heure de fin doit être postérieure à l'heure de début pour une même date.
                </div>
              )}

              {tDetails.startDate && (!tDetails.endDate || tDetails.endDate >= tDetails.startDate) && (
                <div className="mt-3 p-3 bg-slate-50 border border-slate-200 rounded-lg text-sm flex justify-between items-center">
                  <div>
                    <span className="font-semibold text-slate-700">Période sélectionnée : </span>
                    <span className="text-indigo-700 font-medium">{formatDateFr(tDetails.startDate)} {tDetails.endDate && tDetails.endDate !== tDetails.startDate ? ` → ${formatDateFr(tDetails.endDate)}` : ''}</span>
                  </div>
                  <span className="text-slate-500 font-medium text-xs flex items-center gap-1">
                    <i className="fa-solid fa-circle-info"></i> La disponibilité sera confirmée avec le catalogue réel.
                  </span>
                </div>
              )}
            </div>
            
            <div className="md:col-span-2 pt-4 border-t border-slate-100">
              <h4 className="font-bold text-slate-800 mb-2">Mode mouvement & Logistique</h4>
            </div>
            <div className="md:col-span-2">
              <div className="flex gap-4">
                {TITAN_MOVEMENT_MODES.map(mode => (
                  <label key={mode} className={`border p-3 rounded-lg flex items-center gap-3 cursor-pointer transition-colors flex-1 ${tDetails.movementMode === mode ? 'border-indigo-600 bg-indigo-50 text-indigo-700' : 'border-slate-300 hover:border-indigo-400'}`}>
                    <input type="radio" name="movementMode" value={mode} checked={tDetails.movementMode === mode} onChange={(e) => setTDetails({...tDetails, movementMode: e.target.value})} className="w-4 h-4 text-indigo-600" />
                    <span className="font-medium text-sm">{mode}</span>
                  </label>
                ))}
              </div>
            </div>

            {tDetails.movementMode === 'Livraison par Titan' ? (
              <>
                {showResuggest && (
                  <div className="md:col-span-2 mb-4">
                    <div className="bg-indigo-50 border border-indigo-200 p-3 rounded-lg flex items-center justify-between">
                      <span className="text-sm text-indigo-700"><i className="fa-solid fa-lightbulb mr-2"></i>Les dates d'événement ont changé. Voulez-vous réappliquer les horaires suggérés ?</span>
                      <button type="button" onClick={applySuggestions} className="px-3 py-1.5 bg-indigo-600 text-white text-xs font-bold rounded shadow hover:bg-indigo-700">Réappliquer</button>
                    </div>
                  </div>
                )}
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">
                    Livraison prévue (J-1, jour ouvré)
                    {!deliveryModifiedManually && tDetails.pickupDate && <span className="ml-2 text-xs text-indigo-600 bg-indigo-50 px-2 py-0.5 rounded">Calcul automatique</span>}
                  </label>
                  <input aria-label="Livraison prévue" type="date" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" min={calendarDate(new Date())} value={tDetails.pickupDate || ''} readOnly />
                  <p className="text-xs text-slate-500 mt-1">Aucune heure n’est demandée pour les manœuvres Titan.</p>
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">
                    Récupération prévue (J+1, jour ouvré)
                    {!returnModifiedManually && tDetails.returnDate && <span className="ml-2 text-xs text-indigo-600 bg-indigo-50 px-2 py-0.5 rounded">Calcul automatique</span>}
                  </label>
                  <input aria-label="Récupération prévue" type="date" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" min={tDetails.pickupDate || calendarDate(new Date())} value={tDetails.returnDate || ''} readOnly />
                </div>
                <div className="md:col-span-2">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Adresse livraison (si différente de la destination)</label>
                  <input aria-label="Adresse de livraison" type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.deliveryAddress || ''} onChange={e => setTDetails({...tDetails, deliveryAddress: e.target.value})} placeholder="Laisser vide si identique" />
                </div>
              </>
            ) : (
              <>
                <div className="md:col-span-2">
                  <div className="bg-blue-50 text-blue-800 p-3 rounded-lg text-sm mb-2 flex items-start gap-2">
                    <i className="fa-solid fa-truck mt-0.5"></i>
                    <div>
                      <strong>Note obligatoire :</strong> {TITAN_TRANSPORT_REQUIREMENT}
                    </div>
                  </div>
                </div>
                {showResuggest && (
                  <div className="md:col-span-2 mb-4">
                    <div className="bg-indigo-50 border border-indigo-200 p-3 rounded-lg flex items-center justify-between">
                      <span className="text-sm text-indigo-700"><i className="fa-solid fa-lightbulb mr-2"></i>Les dates d'événement ont changé. Voulez-vous réappliquer les horaires suggérés ?</span>
                      <button type="button" onClick={applySuggestions} className="px-3 py-1.5 bg-indigo-600 text-white text-xs font-bold rounded shadow hover:bg-indigo-700">Réappliquer</button>
                    </div>
                  </div>
                )}
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">
                    Prélèvement prévu (J-1, jour ouvré)
                    {!deliveryModifiedManually && tDetails.pickupDate && <span className="ml-2 text-xs text-indigo-600 bg-indigo-50 px-2 py-0.5 rounded">Calcul automatique</span>}
                  </label>
                  <input type="date" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" min={calendarDate(new Date())} value={tDetails.pickupDate || ''} readOnly />
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">
                    Retour prévu (J+1, jour ouvré)
                    {!returnModifiedManually && tDetails.returnDate && <span className="ml-2 text-xs text-indigo-600 bg-indigo-50 px-2 py-0.5 rounded">Calcul automatique</span>}
                  </label>
                  <input type="date" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" min={tDetails.pickupDate || calendarDate(new Date())} value={tDetails.returnDate || ''} readOnly />
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Type de véhicule prévu</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.vehicleType || ''} onChange={e => setTDetails({...tDetails, vehicleType: e.target.value})} placeholder="Ex: Sprinter Fourgon" />
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Personne chargée du transport</label>
                  <input type="text" className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" value={tDetails.transportPerson || ''} onChange={e => setTDetails({...tDetails, transportPerson: e.target.value})} placeholder="Ex: Chauffeur Rabe" />
                </div>
              </>
            )}



            <div className="md:col-span-2 pt-4 border-t border-slate-100">
              <label className="block text-sm font-medium text-slate-700 mb-1">Remarques matériels</label>
              <textarea className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" rows={3} value={tDetails.remarks} onChange={e => setTDetails({...tDetails, remarks: e.target.value})} placeholder="Conditions d'accès, etc..."></textarea>
            </div>
          </div>
          <div className="flex justify-between mt-8 pt-4 border-t border-slate-100">
            <button className="px-4 py-2 text-slate-500 hover:text-slate-700 font-medium text-sm" onClick={goBack}>Retour</button>
            <div className="flex items-center gap-2">
              {editingDraftContext.isEditing && (
                <button
                  type="button"
                  data-testid="jump-to-proforma-step-btn-titan"
                  onClick={() => jumpTo(7)}
                  className="px-4 py-2 bg-amber-500 hover:bg-amber-600 text-white rounded-lg font-bold text-sm transition-colors shadow-2xs cursor-pointer flex items-center gap-1.5"
                >
                  <i className="fa-solid fa-bolt"></i>
                  <span>Aller au Proforma</span>
                </button>
              )}
              <button className="px-4 py-2 bg-indigo-600 text-white rounded-lg font-medium text-sm" onClick={goNext}>Aller au catalogue</button>
            </div>
          </div>
        </div>
      );
    }
  };

  const [catalogSubStep, setCatalogSubStep] = useState(1);
  const [catalogSearch, setCatalogSearch] = useState("");
  const [catalogCategory, setCatalogCategory] = useState("all");
  const [catalogSelection, setCatalogSelection] = useState<"all" | "available" | "selected">("all");
  const catalogListRef = useRef<HTMLDivElement>(null);
  const catalogActionRef = useRef<HTMLDivElement>(null);

  const catalogCategories = Array.from(new Set(catalog.map(item => item.category))).sort((a, b) => a.localeCompare(b));
  const filteredCatalog = catalog.filter(item => {
    const normalizedSearch = catalogSearch.trim().toLocaleLowerCase();
    const matchesSearch = !normalizedSearch
      || item.name.toLocaleLowerCase().includes(normalizedSearch)
      || item.category.toLocaleLowerCase().includes(normalizedSearch)
      || item.id.toLocaleLowerCase().includes(normalizedSearch);
    const matchesCategory = catalogCategory === "all" || item.category === catalogCategory;
    const isSelected = selectedMaterials.some(material => material.id === item.id && material.quantity > 0);
    const matchesSelection = catalogSelection === "all"
      || (catalogSelection === "available" && item.available > 0)
      || (catalogSelection === "selected" && isSelected);
    return matchesSearch && matchesCategory && matchesSelection;
  });

  const resetCatalogFilters = () => {
    setCatalogSearch("");
    setCatalogCategory("all");
    setCatalogSelection("all");
  };

  const scrollCatalogToAction = () => {
    catalogListRef.current?.scrollTo({ top: catalogListRef.current.scrollHeight, behavior: "smooth" });
    catalogActionRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };

  const [quantityFeedback, setQuantityFeedback] = useState<string | null>(null);

  const renderCatalogStep = () => {
    const handleMaterialToggle = (mat: any, rawQty: number) => {
      let qty = rawQty;
      if (Number.isNaN(qty)) qty = 0;
      
      const maxQty = mat.available;
      if (qty > maxQty) {
        qty = maxQty;
        setQuantityFeedback(`Maximum disponible : ${maxQty}`);
        setTimeout(() => setQuantityFeedback(null), 3000);
      } else if (qty < 0) {
        qty = 0;
      }

      if (qty > 0 && selectedPackages.length > 0 && catalog.some(item => item.quantitative)) {
        const nextIndividual = [
          ...selectedMaterials.filter(m => m.id !== mat.id).map(m => ({ id: m.id, quantity: m.quantity })),
          { id: mat.id, quantity: qty },
        ];
        const activeSelections = selectedPackages
          .map(sel => {
            const pkg = packages.find(p => p.id === sel.package_id);
            return pkg && sel.quantity > 0 ? { quantity: sel.quantity, lines: pkg.lines } : null;
          })
          .filter((entry): entry is { quantity: number; lines: MaterialPackage["lines"] } => entry !== null);
        const demand = expandPackageDemand(activeSelections, nextIndividual);
        const unavailable = findInsufficientPackageComponent(demand, catalog);
        if (unavailable) {
          const itemName = catalog.find(c => c.id === unavailable.id)?.name ?? unavailable.id;
          setQuantityFeedback(`${itemName} : ${unavailable.quantity} requis (packs + individuel), ${unavailable.available} disponible(s).`);
          return;
        }
      }

      if (qty <= 0) {
        setSelectedMaterials(selectedMaterials.filter(m => m.id !== mat.id));
      } else {
        const existing = selectedMaterials.find(m => m.id === mat.id);
        if (existing) {
          setSelectedMaterials(selectedMaterials.map(m => m.id === mat.id ? { ...m, quantity: qty } : m));
        } else {
          setSelectedMaterials([...selectedMaterials, { id: mat.id, name: mat.name, price: mat.price, quantity: qty }]);
        }
      }
    };

    const handlePackageSelect = (pkgId: string) => {
      const pkg = packages.find(p => p.id === pkgId);
      const demand = pkg ? expandPackageDemand([{ lines: pkg.lines, quantity: 1 }]) : [];
      if (pkg && catalog.some(item => item.quantitative)) {
        const unavailable = findInsufficientPackageComponent(demand, catalog);
        if (unavailable) {
          const name = pkg.lines.find(line => line.inventory_item === unavailable.id)?.inventory_item_name;
          setQuantityFeedback(
            `${name || "Composant du pack"} : ${unavailable.quantity} requis, ${unavailable.available} disponible(s).`,
          );
          return;
        }
      }
      setHDetails({ ...hDetails, packageMode: 'package', packageId: pkgId });
      setSelectedMaterials(demand.map(({ id, quantity }) => {
        const item = catalog.find(candidate => candidate.id === id);
        return { id, name: item?.name ?? "Article Inconnu", price: item?.price ?? 0, quantity };
      }));
    };

    const switchToFreeCatalog = () => {
      const selectedPackage = packages.find((pkg) => pkg.id === hDetails.packageId);
      const packageItemIds = new Set(selectedPackage?.lines.map((line) => line.inventory_item) ?? []);
      setHDetails(previous => ({ ...previous, packageMode: 'free', packageId: undefined }));
      setSelectedMaterials(previous => previous.filter((material) => !packageItemIds.has(material.id)));
      setCatalogSubStep(1);
    };

    const switchToPackageCatalog = () => {
      setHDetails(previous => ({ ...previous, packageMode: 'package', packageId: undefined }));
      setSelectedMaterials([]);
      setCatalogSubStep(1);
    };

    const renderCatalogToolbar = () => (
      <div className="mb-5 rounded-xl border border-slate-200 bg-slate-50 p-4">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)_auto] md:items-end">
          <div>
            <label htmlFor="volet-catalog-search" className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-600">
              Rechercher un article
            </label>
            <div className="relative">
              <i className="fa-solid fa-magnifying-glass pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" aria-hidden="true"></i>
              <input id="volet-catalog-search" type="search" value={catalogSearch} onChange={event => setCatalogSearch(event.target.value)} placeholder="Nom, code ou catégorie" className="w-full rounded-lg border border-slate-300 bg-white py-2.5 pl-9 pr-3 text-sm focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-100" />
            </div>
          </div>
          <div>
            <label htmlFor="volet-catalog-category" className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-600">Catégorie</label>
            <select id="volet-catalog-category" value={catalogCategory} onChange={event => setCatalogCategory(event.target.value)} className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-100">
              <option value="all">Toutes les catégories</option>
              {catalogCategories.map(category => <option key={category} value={category}>{category}</option>)}
            </select>
          </div>
          <div>
            <label htmlFor="volet-catalog-selection" className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-600">Afficher</label>
            <select id="volet-catalog-selection" value={catalogSelection} onChange={event => setCatalogSelection(event.target.value as typeof catalogSelection)} className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-100">
              <option value="all">Tous les articles</option>
              <option value="available">Disponibles uniquement</option>
              <option value="selected">Articles sélectionnés</option>
            </select>
          </div>
          <button type="button" onClick={resetCatalogFilters} className="min-h-[44px] rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm font-medium text-slate-700 hover:bg-slate-100">Réinitialiser</button>
        </div>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500" aria-live="polite">
          <span>{filteredCatalog.length} article{filteredCatalog.length > 1 ? "s" : ""} affiché{filteredCatalog.length > 1 ? "s" : ""}</span>
          {(catalogSearch || catalogCategory !== "all" || catalogSelection !== "all") && <button type="button" onClick={resetCatalogFilters} className="font-semibold text-indigo-600 hover:underline">Effacer les filtres</button>}
        </div>
      </div>
    );

    const renderCatalogEmptyState = () => (
      <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50 p-8 text-center text-sm text-slate-600">
        <i className="fa-solid fa-filter-circle-xmark mb-3 text-2xl text-slate-400" aria-hidden="true"></i>
        <p className="font-semibold">Aucun article ne correspond aux filtres.</p>
        <button type="button" onClick={resetCatalogFilters} className="mt-2 font-semibold text-indigo-600 hover:underline">Réinitialiser les filtres</button>
      </div>
    );

    if (domain === 'hahitantsoa' && hDetails.rentalType === 'Location + logistique' && hDetails.packageMode !== 'free') {
      return (
        <div className="bg-white rounded-2xl border border-slate-100 p-6 shadow-sm animate-fade-in">
          <h3 className="text-lg font-bold text-slate-800 mb-2">Location + logistique</h3>
          <p className="text-sm text-slate-500 mb-6">Vous pouvez choisir un package, le modifier et ajouter des articles, ou ouvrir directement le catalogue.</p>
          <div className="mb-5 flex flex-wrap gap-2">
            <button
              type="button"
              className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50"
              onClick={() => setCatalogSubStep(1)}
            >
              Voir les packages
            </button>
            <button
              type="button"
              className="rounded-lg border border-indigo-300 bg-white px-4 py-2 text-sm font-semibold text-indigo-700 hover:bg-indigo-50"
              onClick={switchToFreeCatalog}
            >
              Ouvrir le catalogue sans package
            </button>
          </div>
          {quantityFeedback && (
            <div className="mb-4 p-3 bg-amber-50 text-amber-700 border border-amber-200 rounded-lg text-sm flex items-center gap-2 animate-fade-in">
              <i className="fa-solid fa-circle-exclamation"></i>
              {quantityFeedback}
            </div>
          )}
          {loadingPackages && <p className="mb-5 rounded-lg bg-blue-50 p-3 text-sm text-blue-700">Chargement des packages réels…</p>}
          {errorPackages && <p className="mb-5 rounded-lg bg-rose-50 p-3 text-sm text-rose-700" role="alert">{errorPackages}</p>}
          {!loadingPackages && !errorPackages && packages.length === 0 && <p className="mb-5 rounded-lg bg-amber-50 p-3 text-sm text-amber-700">Aucun package actif n’est configuré.</p>}
          
          <div className="grid grid-cols-1 md:grid-cols-3 gap-6 mb-10">
            {hDetails.packageId && <div
              className={`min-h-[140px] p-6 rounded-2xl border-2 cursor-pointer transition-all flex flex-col justify-center ${catalogSubStep === 1 ? 'border-indigo-600 bg-indigo-50 shadow-md ring-4 ring-indigo-50 scale-[1.02]' : 'border-slate-200 bg-white hover:border-indigo-300 hover:shadow-sm'}`} 
              onClick={() => setCatalogSubStep(1)}
            >
              <div className="flex items-start gap-4">
                <div className={`w-12 h-12 shrink-0 rounded-full flex items-center justify-center font-bold text-xl ${catalogSubStep === 1 ? 'bg-indigo-600 text-white shadow-md' : 'bg-slate-100 text-slate-400'}`}>1</div>
                <div>
                  <h4 className={`text-lg font-bold mb-1 ${catalogSubStep === 1 ? 'text-indigo-900' : 'text-slate-700'}`}>Choisir package</h4>
                  <p className="text-sm text-slate-500 leading-snug">Sélectionner un package actif.</p>
                </div>
              </div>
            </div>}
            
            {hDetails.packageId && <div
              className={`min-h-[140px] p-6 rounded-2xl border-2 transition-all flex flex-col justify-center ${!hDetails.packageId ? 'border-slate-100 bg-slate-50/50 opacity-60 cursor-not-allowed' : catalogSubStep === 2 ? 'border-indigo-600 bg-indigo-50 shadow-md ring-4 ring-indigo-50 scale-[1.02] cursor-pointer' : 'border-slate-200 bg-white hover:border-indigo-300 hover:shadow-sm cursor-pointer'}`} 
              onClick={() => hDetails.packageId && setCatalogSubStep(2)}
            >
              <div className="flex items-start gap-4">
                <div className={`w-12 h-12 shrink-0 rounded-full flex items-center justify-center font-bold text-xl ${catalogSubStep === 2 ? 'bg-indigo-600 text-white shadow-md' : 'bg-slate-100 text-slate-400'}`}>2</div>
                <div>
                  <h4 className={`text-lg font-bold mb-1 ${catalogSubStep === 2 ? 'text-indigo-900' : 'text-slate-700'}`}>Ajuster package</h4>
                  <p className="text-sm text-slate-500 leading-snug">Adapter les quantités incluses.</p>
                  {!hDetails.packageId && <p className="text-xs text-rose-500 font-bold mt-2"><i className="fa-solid fa-lock mr-1"></i> Sélectionnez d'abord un package</p>}
                </div>
              </div>
            </div>}
            
            {hDetails.packageId && <div
              className={`min-h-[140px] p-6 rounded-2xl border-2 transition-all flex flex-col justify-center ${!hDetails.packageId ? 'border-slate-100 bg-slate-50/50 opacity-60 cursor-not-allowed' : catalogSubStep === 3 ? 'border-indigo-600 bg-indigo-50 shadow-md ring-4 ring-indigo-50 scale-[1.02] cursor-pointer' : 'border-slate-200 bg-white hover:border-indigo-300 hover:shadow-sm cursor-pointer'}`} 
              onClick={() => hDetails.packageId && setCatalogSubStep(3)}
            >
              <div className="flex items-start gap-4">
                <div className={`w-12 h-12 shrink-0 rounded-full flex items-center justify-center font-bold text-xl ${catalogSubStep === 3 ? 'bg-indigo-600 text-white shadow-md' : 'bg-slate-100 text-slate-400'}`}>3</div>
                <div>
                  <h4 className={`text-lg font-bold mb-1 ${catalogSubStep === 3 ? 'text-indigo-900' : 'text-slate-700'}`}>Articles complémentaires</h4>
                  <p className="text-sm text-slate-500 leading-snug">Ajouter des articles hors package.</p>
                  {!hDetails.packageId && <p className="text-xs text-rose-500 font-bold mt-2"><i className="fa-solid fa-lock mr-1"></i> Sélectionnez d'abord un package</p>}
                </div>
              </div>
            </div>}
          </div>

          {catalogSubStep === 1 && (
            <div className="mb-6 animate-fade-in">
              <MultiPackSelector
                packages={packages}
                selectedPackages={selectedPackages}
                individualMaterials={selectedMaterials.map((m) => ({ id: m.id, quantity: m.quantity }))}
                catalog={catalog}
                onChange={(next) => {
                  setSelectedPackages(next);
                  if (next.length > 0) {
                    setHDetails((prev) => ({ ...prev, packageMode: 'free', packageId: undefined }));
                  }
                }}
                onFeedback={setQuantityFeedback}
              />
              {quantityFeedback && (
                <div role="alert" className="mb-4 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
                  {quantityFeedback}
                </div>
              )}
              <label className="block text-sm font-medium text-slate-700 mb-2">Packages disponibles (mode simple)</label>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {packages.map(p => (
                  <div key={p.id} className={`border rounded-xl p-4 cursor-pointer transition-colors ${hDetails.packageId === p.id ? 'border-indigo-500 bg-indigo-50 shadow-sm' : 'border-slate-200 hover:border-indigo-300'}`} onClick={() => handlePackageSelect(p.id)}>
                    <div className="w-full h-32 bg-slate-100 rounded-lg mb-3 flex items-center justify-center overflow-hidden">
                      <i className="fa-solid fa-box-open text-4xl text-slate-400" aria-hidden="true"></i>
                    </div>
                    <div className="flex justify-between items-start mb-2">
                      <h5 className="font-bold text-slate-800">{p.name}</h5>
                      <span className="bg-indigo-100 text-indigo-800 font-bold px-2 py-1 rounded text-xs">{p.price.toLocaleString('fr-FR')} Ar</span>
                    </div>
                    <p className="text-xs text-slate-600 mb-3">{p.description || "Aucune description renseignée."}</p>
                  </div>
                ))}
              </div>
              <button
                type="button"
                className="mt-4 rounded-lg border border-indigo-300 bg-white px-4 py-2 text-sm font-semibold text-indigo-700 hover:bg-indigo-50"
                onClick={switchToFreeCatalog}
              >
                Ouvrir le catalogue sans package
              </button>
            </div>
          )}

          {catalogSubStep === 2 && hDetails.packageId && (
            <div className="mb-6 animate-fade-in">
              <div className="bg-indigo-50 p-4 rounded-xl border border-indigo-100 mb-4">
                <h4 className="font-bold text-indigo-900 mb-1">Ajustement du package</h4>
                <p className="text-sm text-indigo-700">Modifiez les quantités prévues pour ce dossier. Retirez à 0 pour enlever un article. Le prix du package s'ajustera automatiquement.</p>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {(() => {
                  const pkg = packages.find(p => p.id === hDetails.packageId);
                  if (!pkg) return null;
                  return pkg.lines.map(art => {
                    const catItem = catalog.find(c => c.id === art.inventory_item);
                    if (!catItem) return null;
                    const selected = selectedMaterials.find(m => m.id === catItem.id);
                    const currentQty = selected ? selected.quantity : 0;
                    return (
                      <div key={catItem.id} className="border border-slate-200 rounded-xl p-4 flex gap-4">
                        <div className="w-16 h-16 bg-slate-100 rounded-lg flex items-center justify-center text-slate-400">
                          <i className="fa-solid fa-image text-xl"></i>
                        </div>
                        <div className="flex-1">
                          <h4 className="font-bold text-slate-800 text-sm mb-1">{catItem.name}</h4>
                          <div className="flex justify-between items-center text-xs text-slate-500 mb-2">
                            <span>Quantité base: {art.quantity}</span>
                            <span className="font-bold text-indigo-600">{catItem.price.toLocaleString('fr-FR')} Ar/u</span>
                          </div>
                          <div className="flex items-center gap-2">
                            <input 
                              type="number" min="0" max={catItem.available}
                              className="w-full border border-slate-300 rounded p-1 text-sm text-center"
                              value={currentQty} placeholder="0"
                              onChange={e => handleMaterialToggle(catItem, parseInt(e.target.value || '0', 10))}
                            />
                          </div>
                        </div>
                      </div>
                    );
                  });
                })()}
              </div>
            </div>
          )}

          {catalogSubStep === 3 && hDetails.packageId && (
            <div className="mb-6 animate-fade-in">
              <div className="bg-slate-50 p-4 rounded-xl border border-slate-200 mb-4">
                <h4 className="font-bold text-slate-800 mb-1">Articles complémentaires</h4>
                <p className="text-sm text-slate-600">Ajoutez des articles hors package depuis le catalogue complet.</p>
              </div>
              {renderCatalogToolbar()}
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {filteredCatalog.filter(item => {
                  const pkg = packages.find(p => p.id === hDetails.packageId);
                  return !pkg?.lines.find(a => a.inventory_item === item.id);
                }).map(item => {
                  const selected = selectedMaterials.find(m => m.id === item.id);
                  const currentQty = selected ? selected.quantity : 0;
                  return (
                    <div key={item.id} className={`border rounded-xl p-4 flex gap-4 transition-colors ${selected ? 'border-indigo-400 bg-indigo-50/30' : 'border-slate-200 hover:border-slate-300'}`}>
                      <div className="w-16 h-16 bg-slate-100 rounded-lg flex items-center justify-center text-slate-400">
                        <i className="fa-solid fa-image text-xl"></i>
                      </div>
                      <div className="flex-1">
                        <h4 className="font-bold text-slate-800 text-sm mb-1">{item.name}</h4>
                        <div className="flex justify-between items-center text-xs text-slate-500 mb-2">
                          <span>{item.category}</span>
                          <span className={`${item.available > 0 ? "bg-emerald-100 text-emerald-700" : "bg-red-100 text-red-700"} px-2 py-0.5 rounded-full`}>{item.available > 0 ? `${item.available} dispo` : "Indisponible"}</span>
                        </div>
                        <div className="flex justify-between items-center mt-2">
                          <span className="font-bold text-indigo-600 text-sm">{item.price.toLocaleString('fr-FR')} Ar</span>
                          <div className="flex items-center gap-2">
                            <input 
                              type="number" min="0" max={item.available} 
                              className="w-16 border border-slate-300 rounded p-1 text-sm text-center"
                              value={currentQty} placeholder="0"
                              onChange={e => handleMaterialToggle(item, parseInt(e.target.value || '0', 10))}
                            />
                          </div>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
              {filteredCatalog.filter(item => {
                const pkg = packages.find(p => p.id === hDetails.packageId);
                return !pkg?.lines.find(a => a.inventory_item === item.id);
              }).length === 0 && renderCatalogEmptyState()}
            </div>
          )}

          <div className="bg-slate-50 p-4 rounded-xl border border-slate-200 flex flex-col gap-2">
            <div className="flex justify-between items-center">
              <span className="font-semibold text-slate-700">Total Package (Ajusté) :</span>
              <span className="text-lg font-bold text-indigo-600">{packageAdjustedTotal.toLocaleString('fr-FR')} Ar</span>
            </div>
            <div className="flex justify-between items-center">
              <span className="font-semibold text-slate-700">Total Articles complémentaires :</span>
              <span className="text-lg font-bold text-emerald-600">{complementaryMaterialsTotal.toLocaleString('fr-FR')} Ar</span>
            </div>
          </div>
          
          <div className="flex justify-between mt-8 pt-4 border-t border-slate-100">
            <button className="px-4 py-2 text-slate-500 hover:text-slate-700 font-medium text-sm" onClick={goBack}>Retour</button>
            <div className="flex gap-2">
              <button type="button" className="px-4 py-2 border border-indigo-300 text-indigo-700 rounded-lg font-medium text-sm hover:bg-indigo-50" onClick={switchToFreeCatalog}>
                Retirer le package
              </button>
              {catalogSubStep < 3 && hDetails.packageId && (
                <button className="px-4 py-2 bg-slate-200 text-slate-700 rounded-lg font-medium text-sm hover:bg-slate-300" onClick={() => setCatalogSubStep(catalogSubStep + 1)}>Étape suivante</button>
              )}
              <button className="px-4 py-2 bg-indigo-600 text-white rounded-lg font-medium text-sm" onClick={goNext} disabled={!hDetails.packageId || loadingPackages}>Aller aux Services</button>
            </div>
          </div>
        </div>
      );
    }

    return (
      <div className="bg-white rounded-2xl border border-slate-100 p-6 shadow-sm animate-fade-in">
        <h3 className="text-lg font-bold text-slate-800 mb-2">Catalogue Matériels</h3>
        <p className="text-sm text-slate-500 mb-6">Sélectionnez les articles souhaités.</p>
        {domain === 'hahitantsoa' && hDetails.rentalType === 'Location + logistique' && (
          <button type="button" className="mb-5 rounded-lg border border-indigo-300 bg-white px-4 py-2 text-sm font-semibold text-indigo-700 hover:bg-indigo-50" onClick={switchToPackageCatalog}>
            Revenir au choix du package
          </button>
        )}
        {renderCatalogToolbar()}

        {(domain === "titan" || (domain === "hahitantsoa" && hDetails.rentalType === "Location + logistique")) && (
          <MultiPackSelector
            packages={packages}
            selectedPackages={selectedPackages}
            individualMaterials={selectedMaterials.map((m) => ({ id: m.id, quantity: m.quantity }))}
            catalog={catalog}
            onChange={setSelectedPackages}
            onFeedback={setQuantityFeedback}
          />
        )}
        
        {quantityFeedback && (
          <div className="mb-4 p-3 bg-amber-50 text-amber-700 border border-amber-200 rounded-lg text-sm flex items-center gap-2 animate-fade-in">
            <i className="fa-solid fa-circle-exclamation"></i>
            {quantityFeedback}
          </div>
        )}

        <div className="relative">
          <div className="mb-4 rounded-xl border border-indigo-200 bg-indigo-50 p-3" aria-live="polite">
            <div className="mb-2 flex items-center justify-between">
              <h4 className="text-sm font-bold text-indigo-900">Sélection actuelle</h4>
              <span className="text-xs font-semibold text-indigo-700">{selectedMaterials.length} article{selectedMaterials.length > 1 ? "s" : ""}</span>
            </div>
            {selectedMaterials.length === 0 ? (
              <p className="text-xs text-indigo-700">Les articles sélectionnés apparaîtront ici pendant vos recherches.</p>
            ) : (
              <div className="flex flex-wrap gap-2">
                {selectedMaterials.map(material => (
                  <span key={material.id} className="inline-flex items-center gap-2 rounded-full bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 shadow-sm">
                    {material.name} × {material.quantity}
                    <button type="button" className="text-rose-600 hover:text-rose-800" aria-label={`Retirer ${material.name}`} onClick={() => setSelectedMaterials(current => current.filter(item => item.id !== material.id))}><i className="fa-solid fa-xmark" aria-hidden="true" /></button>
                  </span>
                ))}
              </div>
            )}
          </div>
          <div ref={catalogListRef} className="max-h-[min(55vh,520px)] overflow-y-auto scroll-smooth pr-2">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6">
              {filteredCatalog.map(item => {
              const selected = selectedMaterials.find(m => m.id === item.id);
              const currentQty = selected ? selected.quantity : 0;
              return (
                <div key={item.id} className={`border rounded-xl p-4 flex gap-4 transition-colors ${selected ? 'border-indigo-400 bg-indigo-50/30' : 'border-slate-200 hover:border-slate-300'}`}>
                  <div className="w-20 h-20 bg-slate-100 rounded-lg flex items-center justify-center text-slate-400">
                    <i className="fa-solid fa-image text-2xl"></i>
                  </div>
                  <div className="flex-1">
                    <h4 className="font-bold text-slate-800 text-sm mb-1">{item.name}</h4>
                    <div className="flex justify-between items-center text-xs text-slate-500 mb-2">
                      <span>{item.category}</span>
                      <span className={`${item.available > 0 ? "bg-emerald-100 text-emerald-700" : "bg-red-100 text-red-700"} px-2 py-0.5 rounded-full`}>{item.available > 0 ? `${item.available} dispo` : "Indisponible"}</span>
                    </div>
                    <div className="flex justify-between items-center mt-2">
                      <span className="font-bold text-indigo-600 text-sm">{item.price.toLocaleString('fr-FR')} Ar</span>
                      <div className="flex items-center gap-2">
                        <input 
                          aria-label={`Quantité pour ${item.name}`}
                          type="number" 
                          min="0" 
                          max={item.available} 
                          className="w-16 border border-slate-300 rounded p-1 text-sm text-center"
                          value={currentQty}
                          placeholder="0"
                          onChange={e => handleMaterialToggle(item, parseInt(e.target.value || '0', 10))}
                        />
                      </div>
                    </div>
                  </div>
                </div>
              );
            })}
            </div>
            {filteredCatalog.length === 0 && renderCatalogEmptyState()}
          </div>
          {filteredCatalog.length > 0 && (
            <div className="mt-2 flex justify-end border-t border-slate-100 pt-3">
              <button
                type="button"
                onClick={scrollCatalogToAction}
                className="flex min-h-[44px] items-center gap-2 rounded-full bg-slate-800 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-slate-700"
                aria-label="Faire défiler jusqu'à l'action suivante"
              >
                <i className="fa-solid fa-arrow-down" aria-hidden="true"></i>
                Aller à l’action suivante
              </button>
            </div>
          )}
        </div>

        <div className="bg-slate-50 p-4 rounded-xl border border-slate-200 flex justify-between items-center">
          <span className="font-semibold text-slate-700">Total Matériels sélectionnés :</span>
          <span className="text-xl font-bold text-indigo-600">{materialsTotal.toLocaleString('fr-FR')} Ar</span>
        </div>

        <div ref={catalogActionRef} className="sticky bottom-0 z-10 flex justify-between mt-8 pt-4 border-t border-slate-100 bg-white/95 pb-1 backdrop-blur">
          <button className="px-4 py-2 text-slate-500 hover:text-slate-700 font-medium text-sm" onClick={goBack}>Retour</button>
          <div className="flex items-center gap-2">
            {editingDraftContext.isEditing && (
              <button
                type="button"
                data-testid="jump-to-proforma-step-btn-catalog"
                onClick={() => jumpTo(7)}
                className="px-4 py-2 bg-amber-500 hover:bg-amber-600 text-white rounded-lg font-bold text-sm transition-colors shadow-2xs cursor-pointer flex items-center gap-1.5"
              >
                <i className="fa-solid fa-bolt"></i>
                <span>Aller au Proforma</span>
              </button>
            )}
            <button className="px-4 py-2 bg-indigo-600 text-white rounded-lg font-medium text-sm" onClick={goNext}>{domain === 'hahitantsoa' ? 'Aller aux Services' : 'Aller à la Livraison'}</button>
          </div>
        </div>
      </div>
    );
  };

  const renderServicesStep = () => {
    if (domain === 'hahitantsoa') {
      const handleServiceToggle = (srv: any) => {
        const existing = selectedServices.find(s => s.id === srv.id);
        if (existing) {
          setSelectedServices(selectedServices.filter(s => s.id !== srv.id));
        } else {
          setSelectedServices([
            ...selectedServices,
            {
              id: srv.id,
              name: srv.name,
              price: Number(srv.price) || 0,
              quantity: 1,
              unit_label: srv.unit_label || "",
              category: srv.category,
              pricing_type: srv.pricing_type,
              image_url: srv.image_url,
            },
          ]);
        }
      };

      const handleQuantityChange = (srvId: string, basePrice: number, nextQty: number) => {
        const qty = Math.max(1, nextQty);
        setSelectedServices(selectedServices.map(s => s.id === srvId ? { ...s, quantity: qty, price: basePrice * qty } : s));
      };

      const serviceCategories = [
        { key: 'all', label: 'Toutes', icon: 'fa-layer-group' },
        { key: 'drapery', label: 'Draperie', icon: 'fa-ribbon' },
        { key: 'starry_sky', label: 'Ciels Étoilés', icon: 'fa-star' },
        { key: 'scenography', label: 'Piste LED', icon: 'fa-gem' },
        { key: 'special_effects', label: 'Effets Spéciaux', icon: 'fa-wand-magic-sparkles' },
        { key: 'technical_facility', label: 'Technique & Sol', icon: 'fa-wrench' },
      ];

      const displayedServices = hahitantsoaServices
        .filter(s => s.active !== false)
        .filter(s => serviceCategoryFilter === 'all' || s.category === serviceCategoryFilter)
        .filter(s => {
          const normalize = (value: string) => value.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLocaleLowerCase('fr').trim();
          return normalize(`${s.name} ${s.desc || ''}`).includes(normalize(serviceSearch));
        });

      return (
        <div className="bg-white rounded-2xl border border-slate-100 p-6 shadow-sm animate-fade-in space-y-6">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-slate-100 pb-4">
            <div>
              <h3 className="text-lg font-bold text-slate-800">Services Hahitantsoa</h3>
              <p className="text-xs text-slate-500">Catalogue des Prestations & Scénographies 2026 : sélectionnez les options pour l'événement.</p>
            </div>
            <span className="text-xs font-bold px-3 py-1 bg-indigo-50 text-indigo-700 rounded-full self-start sm:self-auto">
              {selectedServices.length} prestation(s) sélectionnée(s)
            </span>
          </div>

          <div>
            <label htmlFor="wizard-service-search" className="block text-sm font-medium text-slate-700 mb-1">Rechercher un service</label>
            <input id="wizard-service-search" type="search" value={serviceSearch} onChange={event => setServiceSearch(event.target.value)} className="w-full border border-slate-300 rounded-lg p-2.5 text-sm" placeholder="Nom ou description du service…" />
            <p role="status" className="text-xs text-slate-500 mt-1">{displayedServices.length} prestation(s) trouvée(s). Les sélections restent conservées.</p>
          </div>
          {/* Category Pills */}
          <div className="flex flex-wrap gap-2">
            {serviceCategories.map(cat => {
              const active = serviceCategoryFilter === cat.key;
              return (
                <button
                  key={cat.key}
                  type="button"
                  onClick={() => setServiceCategoryFilter(cat.key)}
                  className={`px-3 py-1.5 rounded-lg text-xs font-bold transition-colors flex items-center gap-1.5 ${
                    active ? 'bg-indigo-600 text-white shadow-xs' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                  }`}
                >
                  <i className={`fa-solid ${cat.icon}`}></i>
                  <span>{cat.label}</span>
                </button>
              );
            })}
          </div>

          {/* Services Cards Grid */}
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {displayedServices.length === 0 && <p className="text-sm text-slate-500">Aucun service ne correspond à cette recherche.</p>}
            {displayedServices.map(srv => {
              const selected = selectedServices.find(s => s.id === srv.id);
              const isSelected = !!selected;
              const unitPrice = Number(srv.price) || 0;
              const isMultiUnit = srv.pricing_type === 'per_line' || srv.pricing_type === 'per_unit';

              return (
                <div
                  key={srv.id}
                  className={`rounded-xl border transition-all flex flex-col justify-between overflow-hidden ${
                    isSelected ? 'border-indigo-600 bg-indigo-50/20 shadow-xs' : 'border-slate-200 hover:border-slate-300 bg-white'
                  }`}
                >
                  {/* Photo or Banner */}
                  <div className="h-28 w-full bg-slate-100 relative overflow-hidden flex items-center justify-center">
                    {srv.image_url ? (
                      <img src={srv.image_url} alt={srv.name} className="w-full h-full object-cover" onError={(e) => { (e.currentTarget as HTMLElement).style.display = 'none'; }} />
                    ) : (
                      <div className="text-slate-300 text-center">
                        <i className={`fa-solid ${
                          srv.category === 'drapery' ? 'fa-ribbon' :
                          srv.category === 'starry_sky' ? 'fa-star' :
                          srv.category === 'scenography' ? 'fa-gem' :
                          srv.category === 'special_effects' ? 'fa-wand-magic-sparkles' :
                          'fa-wrench'
                        } text-3xl opacity-40`}></i>
                      </div>
                    )}
                    <span className="absolute top-2 left-2 px-2 py-0.5 rounded text-[10px] font-bold bg-white/90 text-slate-700 shadow-xs">
                      {srv.category_display || srv.category || 'Hahitantsoa'}
                    </span>
                    {srv.is_external_fee && (
                      <span className="absolute top-2 right-2 px-1.5 py-0.5 rounded text-[9px] font-bold bg-amber-500 text-white">
                        Droit externe
                      </span>
                    )}
                  </div>

                  {/* Body */}
                  <div className="p-4 flex-1 flex flex-col justify-between space-y-3">
                    <div>
                      <div className="flex items-start justify-between gap-2">
                        <h4 className="font-bold text-slate-800 text-sm">{srv.name}</h4>
                        <button
                          type="button"
                          onClick={() => handleServiceToggle(srv)}
                          className={`w-6 h-6 rounded flex items-center justify-center shrink-0 text-xs transition-colors ${
                            isSelected ? 'bg-indigo-600 text-white' : 'border border-slate-300 text-transparent hover:border-indigo-400'
                          }`}
                        >
                          <i className="fa-solid fa-check"></i>
                        </button>
                      </div>
                      <p className="text-xs text-slate-500 mt-1 line-clamp-2">{srv.desc}</p>

                      {Array.isArray(srv.features) && srv.features.length > 0 && (
                        <div className="flex flex-wrap gap-1 mt-2">
                          {srv.features.map((feat: string, idx: number) => (
                            <span key={idx} className="text-[9px] bg-slate-100 text-slate-600 px-1.5 py-0.5 rounded">
                              {feat}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>

                    {/* Price & Selection controls */}
                    <div className="border-t border-slate-100 pt-2">
                      <div className="flex items-baseline justify-between text-xs mb-1">
                        <span className="text-slate-500 font-medium">
                          {srv.pricing_type === 'on_quote' ? 'Tarification :' :
                           srv.pricing_type === 'per_line' ? 'Tarif unitaire :' :
                           srv.pricing_type === 'per_unit' ? `Tarif / ${srv.unit_label || 'u'} :` : 'Forfait :'}
                        </span>
                        <span className="font-bold text-slate-900">
                          {srv.pricing_type === 'on_quote' ? 'Sur devis' :
                           srv.pricing_type === 'per_line' ? `${unitPrice.toLocaleString('fr-FR')} Ar / ligne` :
                           srv.pricing_type === 'per_unit' ? `${unitPrice.toLocaleString('fr-FR')} Ar / ${srv.unit_label || 'u'}` :
                           `${unitPrice.toLocaleString('fr-FR')} Ar`}
                        </span>
                      </div>

                      {isSelected && (
                        <div className="mt-2 pt-2 border-t border-indigo-100 space-y-2 bg-indigo-50/60 p-2.5 rounded-lg">
                          {isMultiUnit && (
                            <div className="flex items-center justify-between text-xs">
                              <span className="font-semibold text-slate-700">Nombre de {srv.unit_label || 'ligne'}s :</span>
                              <div className="flex items-center gap-1">
                                <button
                                  type="button"
                                  className="w-6 h-6 rounded bg-white border border-slate-200 text-slate-600 font-bold hover:bg-slate-100"
                                  onClick={() => handleQuantityChange(srv.id, unitPrice, (selected.quantity || 1) - 1)}
                                >
                                  -
                                </button>
                                <span className="w-8 text-center font-bold text-slate-900">{selected.quantity || 1}</span>
                                <button
                                  type="button"
                                  className="w-6 h-6 rounded bg-white border border-slate-200 text-slate-600 font-bold hover:bg-slate-100"
                                  onClick={() => handleQuantityChange(srv.id, unitPrice, (selected.quantity || 1) + 1)}
                                >
                                  +
                                </button>
                              </div>
                            </div>
                          )}

                          <div className="flex items-center justify-between text-xs">
                            <span className="font-semibold text-slate-700">Total retenu :</span>
                            <div className="flex items-center gap-1">
                              <input
                                type="number"
                                className="w-24 border border-slate-300 rounded p-1 text-right text-xs bg-white font-bold"
                                value={selected.price || ''}
                                onChange={(e) => {
                                  const val = parseInt(e.target.value || '0', 10);
                                  setSelectedServices(selectedServices.map(s => s.id === srv.id ? { ...s, price: val } : s));
                                }}
                              />
                              <span className="font-bold text-slate-600 text-[11px]">Ar</span>
                            </div>
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Subtotal banner */}
          <div className="bg-indigo-50/80 p-4 rounded-xl border border-indigo-100 flex justify-between items-center">
            <div>
              <span className="font-bold text-indigo-950 text-sm block">Total des Prestations Hahitantsoa :</span>
              <span className="text-xs text-indigo-700">{selectedServices.length} prestation(s) ajoutée(s) au devis</span>
            </div>
            <span className="text-xl font-black text-indigo-700">{servicesTotal.toLocaleString('fr-FR')} Ar</span>
          </div>

          <div className="flex justify-between mt-8 pt-4 border-t border-slate-100">
            <button className="px-4 py-2 text-slate-500 hover:text-slate-700 font-medium text-sm" onClick={goBack}>Retour</button>
            <div className="flex items-center gap-2">
              {editingDraftContext.isEditing && (
                <button
                  type="button"
                  data-testid="jump-to-proforma-step-btn-hahi-services"
                  onClick={() => jumpTo(7)}
                  className="px-4 py-2 bg-amber-500 hover:bg-amber-600 text-white rounded-lg font-bold text-sm transition-colors shadow-2xs cursor-pointer flex items-center gap-1.5"
                >
                  <i className="fa-solid fa-bolt"></i>
                  <span>Aller au Proforma</span>
                </button>
              )}
              <button className="px-4 py-2 bg-indigo-600 text-white rounded-lg font-medium text-sm" onClick={goNext}>Vérifier le résumé</button>
            </div>
          </div>
        </div>
      );
    } else {
      return (
        <div className="bg-white rounded-2xl border border-slate-100 p-6 shadow-sm animate-fade-in">
          <h3 className="text-lg font-bold text-slate-800 mb-2">Option Livraison (Titan)</h3>
          <p className="text-sm text-slate-500 mb-6">Souhaitez-vous inclure un service de livraison matériels ?</p>
          
          <div className="mb-6 max-w-md">
            <label className="block text-sm font-medium text-slate-700 mb-2">Tarif de livraison (Saisir un montant ou laisser vide si pas de livraison)</label>
            <div className="relative">
              <input 
                aria-label="Tarif de livraison"
                type="number" 
                className="w-full border border-slate-300 rounded-lg p-2.5 text-sm pl-4 pr-12" 
                placeholder="Ex: 50000"
                value={deliveryFee}
                onChange={e => setDeliveryFee(e.target.value)}
              />
              <span className="absolute right-4 top-1/2 -translate-y-1/2 text-slate-400 text-sm font-bold">Ar</span>
            </div>
          </div>

          <div className="flex justify-between mt-8 pt-4 border-t border-slate-100">
            <button className="px-4 py-2 text-slate-500 hover:text-slate-700 font-medium text-sm" onClick={goBack}>Retour</button>
            <div className="flex items-center gap-2">
              {editingDraftContext.isEditing && (
                <button
                  type="button"
                  data-testid="jump-to-proforma-step-btn-titan-services"
                  onClick={() => jumpTo(7)}
                  className="px-4 py-2 bg-amber-500 hover:bg-amber-600 text-white rounded-lg font-bold text-sm transition-colors shadow-2xs cursor-pointer flex items-center gap-1.5"
                >
                  <i className="fa-solid fa-bolt"></i>
                  <span>Aller au Proforma</span>
                </button>
              )}
              <button className="px-4 py-2 bg-indigo-600 text-white rounded-lg font-medium text-sm" onClick={goNext}>Vérifier le résumé</button>
            </div>
          </div>
        </div>
      );
    }
  };

  const renderSummaryStep = () => (
    <div className="bg-white rounded-2xl border border-slate-100 p-6 shadow-sm animate-fade-in">
      <div className="flex justify-between items-center mb-6">
        <h3 className="text-lg font-bold text-slate-800">Résumé modifiable</h3>
        <button className="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg text-sm font-medium" onClick={saveDraft}>
          <i className="fa-solid fa-save mr-2"></i> Enregistrer brouillon
        </button>
      </div>
      
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6 mb-6">
        <div className="bg-slate-50 p-4 rounded-xl border border-slate-100">
          <div className="flex justify-between items-start mb-3">
            <h4 className="font-semibold text-slate-700 text-sm uppercase">Client</h4>
            <button className="text-indigo-600 text-xs hover:underline" onClick={() => jumpTo(path === 'client_first' ? 1 : 2)}>Modifier</button>
          </div>
          {activeClient && (
            <div className="text-sm text-slate-600">
              <p className="font-medium text-slate-900">{activeClient.name}</p>
              <p>{activeClient.phone}</p>
              <p>{activeClient.type}</p>
            </div>
          )}
        </div>

        <div className="bg-slate-50 p-4 rounded-xl border border-slate-100">
          <div className="flex justify-between items-start mb-3">
            <h4 className="font-semibold text-slate-700 text-sm uppercase">Volet Métier & Détails</h4>
            <button className="text-indigo-600 text-xs hover:underline" onClick={() => jumpTo(3)}>Modifier</button>
          </div>
          <div className="text-sm text-slate-600">
            <p className="font-medium text-slate-900 capitalize">{domain}</p>
            {domain === 'hahitantsoa' ? (
              <>
                <p>{hDetails.venue} • {hDetails.guests} pax</p>
                <p className="mt-1">Du {hDetails.startDate} à {hDetails.startTime} au {hDetails.endDate} à {hDetails.endTime}</p>
                <p className="mt-1 font-medium">{hDetails.rentalType}</p>
                <p className="text-xs">{hDetails.durationOption}</p>
                {hDetails.bareRentalComposition && hDetails.bareRentalComposition.length > 0 && (
                  <div className="mt-2 pt-2 border-t border-slate-200">
                    <p className="text-xs font-semibold text-slate-700">Composition de la location nue :</p>
                    <ul className="mt-1 text-xs text-slate-500 list-disc list-inside space-y-0.5">
                      {hDetails.bareRentalComposition.map((item, idx) => (
                        <li key={idx}>
                          {item.quantity === 1 ? item.label : `${String(item.quantity).padStart(3, "0")} ${item.label}`}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </>
            ) : (
              <>
                <p className="font-medium text-slate-800 mb-1">{tDetails.usageType === 'Autre' ? tDetails.usageTypeOther : tDetails.usageType}</p>
                <p className="mb-2"><strong>Période:</strong> Du {tDetails.startDate} {tDetails.startTime} au {tDetails.endDate} {tDetails.endTime}</p>
                
                <div className="bg-slate-100 p-2 rounded text-xs mb-2">
                  <p><strong>Destination:</strong> {tDetails.destinationName || 'Non précisé'}</p>
                  <p><strong>Adresse:</strong> {tDetails.destinationAddress || 'Non précisé'} {tDetails.destinationCity ? ` - ${tDetails.destinationCity}` : ''}</p>
                  <p><strong>Contact sur place:</strong> {tDetails.destinationContactName || 'Non précisé'} {tDetails.destinationContactPhone ? `(${tDetails.destinationContactPhone})` : ''}</p>
                  
                  {(tDetails.destinationLat && tDetails.destinationLng) ? (
                    <div className="mt-1">
                      <p><strong>GPS:</strong> {tDetails.destinationLat}, {tDetails.destinationLng}</p>
                      <a href={`https://www.google.com/maps/search/?api=1&query=${tDetails.destinationLat},${tDetails.destinationLng}`} target="_blank" rel="noopener noreferrer" className="text-blue-600 hover:underline inline-flex items-center gap-1 mt-0.5">
                        <i className="fa-solid fa-map-location-dot"></i> Ouvrir dans Google Maps (GPS)
                      </a>
                    </div>
                  ) : tDetails.destinationAddress ? (
                    <div className="mt-1">
                      <a href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(tDetails.destinationAddress + (tDetails.destinationCity ? ', ' + tDetails.destinationCity : ''))}`} target="_blank" rel="noopener noreferrer" className="text-blue-600 hover:underline inline-flex items-center gap-1 mt-0.5">
                        <i className="fa-solid fa-map-location-dot"></i> Ouvrir dans Google Maps (Adresse)
                      </a>
                    </div>
                  ) : null}
                </div>

                <p className="font-medium text-xs text-indigo-700">{tDetails.movementMode}</p>
                <div className="text-xs">
                  {tDetails.movementMode === 'Livraison par Titan' ? (
                    <>
                      <p>Livraison prévue : {tDetails.pickupDate} (J-1, jour ouvré)</p>
                      <p>Récupération prévue : {tDetails.returnDate} (J+1, jour ouvré)</p>
                    </>
                  ) : (
                    <>
                      <p>Prélèvement prévu : {tDetails.pickupDate} (J-1, jour ouvré)</p>
                      <p>Restitution prévue : {tDetails.returnDate} (J+1, jour ouvré)</p>
                    </>
                  )}
                </div>
              </>
            )}
          </div>
        </div>
      </div>

      {/* ── Numéro de référence / proforma ── */}
      <div className="bg-slate-50 p-5 rounded-2xl border border-slate-200 mb-6 space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <i className="fa-solid fa-hashtag text-indigo-600"></i>
            <h4 className="font-bold text-slate-800 text-sm uppercase">Numéro de dossier & Proforma</h4>
          </div>
          <label className="flex items-center gap-2 cursor-pointer text-xs font-semibold text-slate-700">
            <input
              type="checkbox"
              checked={useCustomReference}
              onChange={(e) => {
                setUseCustomReference(e.target.checked);
                if (e.target.checked && !customPublicReference && previewReference) {
                  setCustomPublicReference(previewReference);
                }
              }}
              className="rounded text-indigo-600 focus:ring-indigo-500"
            />
            Personnaliser le numéro
          </label>
        </div>

        {!useCustomReference ? (
          <div className="flex items-center gap-3 bg-white p-3.5 rounded-xl border border-slate-200">
            <span className="text-xs text-slate-500">Référence séquentielle automatique :</span>
            <span className="font-mono font-bold text-sm text-indigo-700 bg-indigo-50 px-2.5 py-1 rounded-lg border border-indigo-200">
              {previewReference || (domain === "hahitantsoa" ? "H-001/2026" : "001/2026")}
            </span>
            <span className="text-[11px] text-slate-400 italic">(Attribuée automatiquement à la validation)</span>
          </div>
        ) : (
          <div className="space-y-1.5 bg-white p-3.5 rounded-xl border border-indigo-200">
            <label className="block text-xs font-bold text-slate-700 uppercase">
              Référence manuelle personnalisée
            </label>
            <input
              type="text"
              value={customPublicReference}
              onChange={(e) => setCustomPublicReference(e.target.value)}
              placeholder={domain === "hahitantsoa" ? "ex: H-050/2026" : "ex: 050/2026"}
              className="w-full rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-mono font-bold text-slate-900 focus:border-indigo-500 focus:outline-none"
            />
            <p className="text-[11px] text-slate-500">
              Ce numéro sera appliqué au proforma et se répercutera sur l'ensemble des documents du dossier (contrat, factures, bons de livraison/retour, fiches de préparation, reçus).
            </p>
          </div>
        )}
      </div>

      <div className="bg-white p-4 rounded-xl border border-slate-200 mb-6">
        <div className="flex justify-between items-start mb-4">
          <h4 className="font-semibold text-slate-700 text-sm uppercase">{domain === 'hahitantsoa' && hDetails.packageId ? 'Détails Package & Matériels' : 'Matériels sélectionnés'}</h4>
          <button className="text-indigo-600 text-xs hover:underline" onClick={() => jumpTo(4)}>Modifier catalogue</button>
        </div>
        
        {domain === 'hahitantsoa' && hDetails.packageId && hDetails.packageMode !== 'free' && (
          <div className="mb-4 pb-4 border-b border-slate-100">
            <h5 className="font-bold text-slate-800 text-sm mb-2">Package choisi : {packages.find(p => p.id === hDetails.packageId)?.name}</h5>
            
            <h6 className="text-xs font-semibold text-slate-500 uppercase mt-4 mb-2">Articles du package ajustés</h6>
            <div className="overflow-x-auto mb-4">
              <table className="w-full text-sm text-left">
                <tbody>
                  {selectedMaterials.filter(m => {
                    const pkg = packages.find(p => p.id === hDetails.packageId);
                    return pkg?.lines.find(a => a.inventory_item === m.id);
                  }).map(m => (
                    <tr key={m.id} className="border-b border-slate-50 last:border-0">
                      <td className="px-4 py-2 font-medium w-16">{m.quantity}</td>
                      <td className="px-4 py-2">{m.name}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <h6 className="text-xs font-semibold text-slate-500 uppercase mb-2">Articles complémentaires du catalogue</h6>
            {selectedMaterials.filter(m => {
              const pkg = packages.find(p => p.id === hDetails.packageId);
              return !pkg?.lines.find(a => a.inventory_item === m.id);
            }).length === 0 ? (
              <p className="text-xs text-slate-400 italic px-4">Aucun article complémentaire.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm text-left">
                  <tbody>
                    {selectedMaterials.filter(m => {
                      const pkg = packages.find(p => p.id === hDetails.packageId);
                      return !pkg?.lines.find(a => a.inventory_item === m.id);
                    }).map(m => (
                      <tr key={m.id} className="border-b border-slate-50 last:border-0">
                        <td className="px-4 py-2 font-medium w-16">{m.quantity}</td>
                        <td className="px-4 py-2">{m.name}</td>
                        <td className="px-4 py-2 text-right">{(m.price * m.quantity).toLocaleString('fr-FR')} Ar</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {selectedPackages.length > 0 && (
          <div className="mb-4 rounded-lg border border-indigo-100 bg-indigo-50/40 p-3">
            <h5 className="mb-2 text-xs font-bold uppercase text-indigo-900">Packs sélectionnés (sans double facturation)</h5>
            <ul className="space-y-1 text-sm">
              {selectedPackages.map((sel) => {
                const pkg = packages.find((p) => p.id === sel.package_id);
                if (!pkg) return null;
                return (
                  <li key={sel.package_id} className="flex justify-between">
                    <span>{sel.quantity} × {pkg.name}</span>
                    <span className="font-semibold">{(pkg.price * sel.quantity).toLocaleString("fr-FR")} Ar</span>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
        {!(domain === 'hahitantsoa' && hDetails.packageId && hDetails.packageMode !== 'free') && (
          selectedMaterials.length === 0 ? (
            <p className="text-sm text-slate-500 italic">Aucun matériel sélectionné.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm text-left">
                <thead className="text-xs text-slate-500 uppercase bg-slate-50">
                  <tr>
                    <th className="px-4 py-2 rounded-l-lg">Qté</th>
                    <th className="px-4 py-2">Article</th>
                    <th className="px-4 py-2">P.U</th>
                    <th className="px-4 py-2 rounded-r-lg text-right">Montant</th>
                  </tr>
                </thead>
                <tbody>
                  {selectedMaterials.map(m => (
                    <tr key={m.id} className="border-b border-slate-50 last:border-0">
                      <td className="px-4 py-2 font-medium">{m.quantity}</td>
                      <td className="px-4 py-2">{m.name}</td>
                      <td className="px-4 py-2">{m.price.toLocaleString('fr-FR')} Ar</td>
                      <td className="px-4 py-2 text-right font-medium">{(m.price * m.quantity).toLocaleString('fr-FR')} Ar</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        )}
      </div>

      {(selectedServices.length > 0 || deliveryFee) && (
        <div className="bg-slate-50 p-4 rounded-xl border border-slate-100 mb-6">
          <div className="flex justify-between items-start mb-3">
            <h4 className="font-semibold text-slate-700 text-sm uppercase">{domain === 'hahitantsoa' ? 'Services sélectionnés' : 'Livraison'}</h4>
            <button className="text-indigo-600 text-xs hover:underline" onClick={() => jumpTo(5)}>Modifier</button>
          </div>
          <div className="text-sm text-slate-600">
            {selectedServices.map(s => (
              <div key={s.id} className="flex justify-between py-1">
                <span>{s.name}{s.quantity && s.quantity > 1 ? ` (x${s.quantity})` : ""}</span>
                <span className="font-medium">{s.price.toLocaleString('fr-FR')} Ar</span>
              </div>
            ))}
            {deliveryFee && (
              <div className="flex justify-between py-1">
                <span>Frais de livraison</span>
                <span className="font-medium">{parseInt(deliveryFee, 10).toLocaleString('fr-FR')} Ar</span>
              </div>
            )}
          </div>
        </div>
      )}

      <div className="bg-slate-50 p-4 rounded-xl border border-slate-100 mb-6 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h4 className="font-semibold text-slate-700 text-sm uppercase mb-1">Remise commerciale</h4>
          <p className="text-xs text-slate-500">Proposition de remise ; le dossier Titan valide le montant final.</p>
        </div>
        <div className="flex items-center gap-2">
          <input 
            type="number" 
            min="0"
            className="w-24 border border-slate-300 rounded-lg p-2 text-sm text-right"
            value={discountValue}
            onChange={(e) => setDiscountValue(parseFloat(e.target.value) || 0)}
          />
          <button 
            className={`px-3 py-1.5 rounded-l-lg border border-slate-300 text-sm font-medium ${discountIsPercentage ? 'bg-indigo-600 text-white border-indigo-600' : 'bg-white text-slate-600 hover:bg-slate-50'}`}
            onClick={() => setDiscountIsPercentage(true)}
          >
            %
          </button>
          <button 
            className={`px-3 py-1.5 rounded-r-lg border border-slate-300 -ml-2 text-sm font-medium ${!discountIsPercentage ? 'bg-indigo-600 text-white border-indigo-600' : 'bg-white text-slate-600 hover:bg-slate-50'}`}
            onClick={() => setDiscountIsPercentage(false)}
          >
            Ar
          </button>
        </div>
        {domain === 'titan' && discountAmount > 0 && (
          <div className="mt-3 w-full">
            <label htmlFor="titan-discount-reason" className="block text-xs font-medium text-slate-700 mb-1">
              Motif de la remise <span className="text-rose-600">*</span>
            </label>
            <input
              id="titan-discount-reason"
              type="text"
              className="w-full border border-slate-300 rounded-lg p-2 text-sm"
              value={discountReason}
              onChange={(event) => setDiscountReason(event.target.value)}
              placeholder="Ex. remise commerciale validée"
              required
            />
          </div>
        )}
      </div>

      <div className="bg-indigo-50 text-indigo-900 p-6 rounded-xl border border-indigo-100 mb-4">
        <div className="flex justify-between items-center mb-2">
          <p className="text-sm font-medium opacity-80">Sous-total</p>
          <p className="text-sm font-medium">{subTotalAmount.toLocaleString('fr-FR')} Ar</p>
        </div>
        {discountAmount > 0 && (
          <div className="flex justify-between items-center mb-2 text-emerald-600">
            <p className="text-sm font-medium">Remise {discountIsPercentage ? `(${discountValue}%)` : ''}</p>
            <p className="text-sm font-medium">- {discountAmount.toLocaleString('fr-FR')} Ar</p>
          </div>
        )}
        <div className="flex justify-between items-end mt-4 pt-4 border-t border-indigo-200/50">
          <p className="text-xs font-semibold uppercase opacity-70">Montant total net</p>
          <p className="text-3xl font-black">{totalAmount.toLocaleString('fr-FR')} Ar</p>
        </div>
      </div>

      {domain === 'hahitantsoa' && (
        <div className="bg-emerald-50 text-emerald-900 p-4 rounded-xl border border-emerald-100 flex items-center justify-between mb-4">
          <div>
            <p className="text-xs font-semibold uppercase opacity-70">Versement contractuel à la réservation</p>
            <p className="text-lg font-bold">{hahitantsoaDepositAmount.toLocaleString('fr-FR')} Ar</p>
            <p className="text-xs opacity-80 mt-1">Versement contractuel requis ({hDetails.rentalType === "Location + logistique" ? "Location + logistique" : "Location nue"}).</p>
          </div>
          <i className="fa-solid fa-file-signature text-2xl opacity-50"></i>
        </div>
      )}

      <div className="bg-orange-50 text-orange-800 p-4 rounded-xl border border-orange-100 flex items-center justify-between">
        <div>
          <p className="text-xs font-semibold uppercase opacity-70">Caution obligatoire (Dépôt de garantie)</p>
          <p className="text-lg font-bold">{(domain === 'hahitantsoa' ? hahitantsoaCautionAmount : calculateTitanCautionAmount(totalAmount)).toLocaleString('fr-FR')} Ar</p>
          <p className="text-xs opacity-80 mt-1">À verser en plus du total. Restituée après l'événement en l'absence de casse.</p>
        </div>
        <i className="fa-solid fa-shield-halved text-2xl opacity-50"></i>
      </div>

      {/* ── Bloc Dépliable : Détail des compositions sous la synthèse financière (R10) ── */}
      <div data-testid="summary-financial-breakdown" className="mt-4 rounded-xl border border-slate-200 bg-white shadow-2xs overflow-hidden">
        <button
          type="button"
          onClick={() => setShowSummaryBreakdown(current => !current)}
          aria-expanded={showSummaryBreakdown}
          aria-controls="wizard-financial-breakdown"
          className="w-full text-left font-bold text-xs uppercase text-slate-700 p-3.5 bg-slate-50 hover:bg-slate-100 flex items-center justify-between select-none cursor-pointer"
        >
          <span className="flex items-center gap-2">
            <i className="fa-solid fa-list-check text-indigo-600"></i>
            Détail des compositions & lignes de l'offre
          </span>
          <span className="text-[11px] text-indigo-600 lowercase font-medium">
            {showSummaryBreakdown ? "masquer le détail ▲" : "afficher le détail ▼"}
          </span>
        </button>
        {showSummaryBreakdown && (
          <div id="wizard-financial-breakdown" className="p-4 space-y-4 text-xs divide-y divide-slate-100">
            {domain === 'hahitantsoa' && (
              <div className="space-y-1.5">
                <span className="font-bold text-slate-800 uppercase block">Espace & Lieu de réception</span>
                <div className="flex justify-between items-center text-slate-700">
                  <span>{hDetails.venue || "Salle"} ({hDetails.rentalType})</span>
                  <span className="font-semibold">{formatMoney(hDetails.venuePrice || 0)}</span>
                </div>
                {hDetails.bareRentalComposition && hDetails.bareRentalComposition.length > 0 && (
                  <div className="mt-1 pl-3 border-l-2 border-indigo-200 text-slate-500 space-y-0.5">
                    <span className="text-[10px] uppercase font-bold text-slate-400 block">Inclusions location nue :</span>
                    {hDetails.bareRentalComposition.map((item, idx) => (
                      <div key={idx} className="flex justify-between">
                        <span>• {item.quantity === 1 ? item.label : `${item.quantity} ${item.label}`}</span>
                        <span className="text-emerald-600 italic">Inclus</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {domain === 'hahitantsoa' && hDetails.packageId && (
              <div className="pt-3 space-y-1.5">
                <span className="font-bold text-slate-800 uppercase block">Pack sélectionné</span>
                <p className="text-slate-500">Ventilation du pack non archivée. Les quantités sélectionnées ci-dessous ne sont pas facturées une seconde fois ; consultez le montant global de l'offre.</p>
              </div>
            )}

            {selectedMaterials.length > 0 && (
              <div className="pt-3 space-y-1.5">
                <span className="font-bold text-slate-800 uppercase block">Articles & Matériels</span>
                <div className="space-y-1">
                  {selectedMaterials.map((m) => (
                    <div key={m.id} className="flex justify-between items-center text-slate-700">
                      <span>{m.name} <span className="text-slate-400">x{m.quantity}</span></span>
                      <span className="font-semibold">{domain === "hahitantsoa" && hDetails.packageId ? "Ventilation non archivée" : formatMoney(m.price * m.quantity)}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {selectedServices.length > 0 && (
              <div className="pt-3 space-y-1.5">
                <span className="font-bold text-slate-800 uppercase block">Prestations de services</span>
                <div className="space-y-1">
                  {selectedServices.map((s) => (
                    <div key={s.id} className="flex justify-between items-center text-slate-700">
                      <span>{s.name} {s.quantity && s.quantity > 1 ? `(x${s.quantity})` : ""}</span>
                      <span className="font-semibold">{formatMoney(s.price)}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {domain === "titan" && deliveryFee && Number(deliveryFee) > 0 && (
              <div className="pt-3 flex justify-between items-center text-slate-700">
                <span className="font-bold uppercase">Frais de livraison / transport</span>
                <span className="font-semibold">{formatMoney(Number(deliveryFee))}</span>
              </div>
            )}

            {discountAmount > 0 && (
              <div className="pt-3 flex justify-between items-center text-emerald-700">
                <span className="font-bold uppercase">Remise commerciale déduite</span>
                <span className="font-semibold">-{formatMoney(discountAmount)}</span>
              </div>
            )}

            <div className="pt-3 border-t-2 border-slate-200 bg-slate-50 -mx-4 -mb-4 p-3 space-y-1 text-slate-600">
              <span className="text-[10px] font-bold text-slate-400 uppercase block">Séquestres & Éléments hors CA :</span>
              <div className="flex justify-between items-center text-slate-700">
                <span>Dépôt de garantie (Caution restituable)</span>
                <span className="font-bold text-amber-700">
                  {formatMoney(domain === 'hahitantsoa' ? hahitantsoaCautionAmount : calculateTitanCautionAmount(totalAmount))}
                </span>
              </div>
            </div>
          </div>
        )}
      </div>

      <div className="flex justify-between mt-8 pt-4 border-t border-slate-100">
        <button className="px-4 py-2 text-slate-500 hover:text-slate-700 font-medium text-sm" onClick={goBack}>Retour</button>
        <button className="px-4 py-2 bg-indigo-600 text-white rounded-lg font-medium text-sm" onClick={goNext}>{editingDraftContext.isEditing ? "Continuer vers le Proforma" : "Générer Devis/Proforma"}</button>
      </div>
    </div>
  );

  const renderProformaStep = () => (
    <div className="bg-white rounded-2xl border border-slate-100 p-8 shadow-sm animate-fade-in relative">
      <div className="absolute top-8 right-8 text-slate-200">
        <i className="fa-solid fa-file-invoice fa-4x"></i>
      </div>
      <h3 className="text-2xl font-bold text-slate-800 mb-2">Aperçu Proforma</h3>
      <div className="flex items-center gap-3 mb-6">
         {editingDraftContext.isEditing ? (
            <span className="bg-amber-100 text-amber-800 px-3 py-1 rounded-full text-xs font-bold uppercase tracking-wide">Mode modification de devis</span>
         ) : isProspectProforma ? (
            <span className="bg-amber-100 text-amber-700 px-3 py-1 rounded-full text-xs font-bold uppercase tracking-wide">Proforma prospect - non confirmée</span>
         ) : (
            <span className="bg-blue-100 text-blue-700 px-3 py-1 rounded-full text-xs font-bold uppercase tracking-wide">Valide</span>
         )}
         <span className="text-sm text-slate-500">Réf : {documentReference || editingDraftContext.publicReference || "Brouillon en préparation"}</span>
         <span className="text-sm text-slate-500">Émise le : {new Date().toLocaleDateString('fr-FR')}</span>
      </div>
      
      <DocumentPreviewDispatcher
        type="proforma"
        domain={domain as 'titan' | 'hahitantsoa'}
        documentInstanceId={prospectProformaEmission?.htmlGenerated ? prospectProformaEmission.documentId : null}
        reservationDraftId={domain === 'titan' ? prospectProformaEmission?.draftId : null}
        hahitantsoaEventDraftId={domain === 'hahitantsoa' ? prospectProformaEmission?.draftId : null}
        client={activeClient}
        date={new Date().toLocaleDateString('fr-FR')}
          refNumber={documentReference || "Brouillon en préparation"}
        eventDate={domain === 'hahitantsoa' ? hDetails.date : tDetails.period}
        materials={selectedMaterials}
        services={selectedServices}
        deliveryFee={deliveryFee}
        totalAmount={totalAmount}
        subTotalAmount={subTotalAmount}
        discountAmount={discountAmount}
        hDetails={hDetails}
        tDetails={tDetails}
      />
      
      <div className="bg-indigo-50 border border-indigo-100 rounded-lg p-4 flex justify-between items-center text-sm mb-6">
        <div>
          <span className="block text-indigo-700 font-bold mb-1">Durée de validité</span>
          <div className="flex items-center gap-2">
            <input 
              type="number" 
              className="w-16 border border-slate-300 rounded p-1 text-center text-sm" 
              value={proformaValidity}
              disabled={Boolean(issuedProspectProformaId)}
              onChange={e => setProformaValidity(parseInt(e.target.value || "0", 10))}
            />
            <span className="text-slate-600">jours</span>
          </div>
        </div>
      </div>

      {/* Decision Cards */}
      {editingDraftContext.isEditing ? (
        <div className="bg-indigo-50/50 border border-indigo-200 rounded-2xl p-6 mb-6">
          <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
            <div className="space-y-1">
              <h4 className="font-bold text-slate-900 text-sm flex items-center gap-2">
                <i className="fa-solid fa-file-invoice text-indigo-600"></i>
                <span>Enregistrement & émission de la nouvelle révision</span>
              </h4>
              <p className="text-xs text-slate-600 leading-relaxed max-w-xl">
                Enregistre l'ensemble des modifications de contenu (dates, matériels, quantités, remises) sur le dossier <strong className="font-mono">{editingDraftContext.publicReference || editingDraftContext.draftId}</strong> et génère la nouvelle révision officielle du proforma.
              </p>
            </div>
            <div className="flex items-center gap-3 shrink-0">
              <button
                type="button"
                className="px-5 py-2.5 bg-indigo-600 hover:bg-indigo-700 text-white rounded-xl text-xs font-bold shadow-xs transition flex items-center gap-1.5 disabled:opacity-50 cursor-pointer"
                disabled={submitting}
                onClick={async () => {
                  setSubmitting(true);
                  setSubmitError(null);
                  try {
                    const issued = await issueProspectProforma();
                    setIssuedProspectProformaId(issued.documentId);
                    setProformaGenerated(true);
                    showToastMsg("Nouvelle révision du proforma émise avec succès.", 'success');
                  } catch (err: unknown) {
                    const message = err instanceof Error ? err.message : "Erreur lors de l’émission du proforma";
                    setSubmitError(message);
                    showToastMsg(`Erreur : ${message}`, 'error');
                  } finally {
                    setSubmitting(false);
                  }
                }}
              >
                {submitting ? (
                  <><i className="fa-solid fa-spinner fa-spin"></i><span>Émission en cours...</span></>
                ) : issuedProspectProformaId ? (
                  <><i className="fa-solid fa-check"></i><span>Révision émise ✓</span></>
                ) : (
                  <><i className="fa-solid fa-file-invoice"></i><span>Émettre la nouvelle révision</span></>
                )}
              </button>
            </div>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6">
          <div className={`p-5 rounded-2xl border transition-all ${
            issuedProspectProformaId ? 'bg-emerald-50/50 border-emerald-200' : 'bg-slate-50 border-slate-200 hover:border-slate-300'
          }`}>
            <div className="flex items-start gap-3.5">
              <div className="w-10 h-10 rounded-xl bg-amber-100 text-amber-800 flex items-center justify-center shrink-0">
                <i className="fa-solid fa-file-invoice text-lg"></i>
              </div>
              <div className="space-y-1">
                <h4 className="font-bold text-slate-900 text-sm">Option 1 : Émettre le Proforma (Prospect)</h4>
                <p className="text-xs text-slate-500 leading-relaxed">
                  Le contact demande un devis à emporter pour réflexion. Génère la facture proforma PDF officielle sans modifier son statut commercial.
                </p>
              </div>
            </div>
            <div className="mt-4 pt-3 border-t border-slate-200/60 flex items-center justify-between">
              <span className="text-[11px] font-semibold text-slate-500">Statut : {issuedProspectProformaId ? "Émis ✓" : "En attente"}</span>
              <button
                type="button"
                className="px-4 py-2 bg-emerald-600 hover:bg-emerald-700 text-white rounded-xl text-xs font-bold shadow-xs transition flex items-center gap-1.5 disabled:opacity-50"
                disabled={submitting || Boolean(issuedProspectProformaId)}
                onClick={async () => {
                  setSubmitting(true);
                  setSubmitError(null);
                  try {
                    const issued = await issueProspectProforma();
                    setIssuedProspectProformaId(issued.documentId);
                    setProformaGenerated(true);
                    showToastMsg("Proforma prospect émise et PDF généré.", 'success');
                  } catch (err: unknown) {
                    const message = err instanceof Error ? err.message : "Erreur lors de l’émission du proforma";
                    setSubmitError(message);
                    showToastMsg(`Erreur lors de l’émission : ${message}`, 'error');
                  } finally {
                    setSubmitting(false);
                  }
                }}
              >
                {submitting ? (
                  <><i className="fa-solid fa-spinner fa-spin"></i><span>Émission...</span></>
                ) : issuedProspectProformaId ? (
                  <><i className="fa-solid fa-check"></i><span>Proforma émise</span></>
                ) : (
                  <><i className="fa-solid fa-file-pdf"></i><span>Émettre le proforma</span></>
                )}
              </button>
            </div>
          </div>

          <div className="p-5 rounded-2xl border border-indigo-100 bg-indigo-50/40 hover:border-indigo-200 transition-all flex flex-col justify-between">
            <div className="flex items-start gap-3.5">
              <div className="w-10 h-10 rounded-xl bg-indigo-100 text-indigo-800 flex items-center justify-center shrink-0">
                <i className="fa-solid fa-file-signature text-lg"></i>
              </div>
              <div className="space-y-1">
                <h4 className="font-bold text-indigo-950 text-sm">Option 2 : Poursuivre vers la Confirmation (Client)</h4>
                <p className="text-xs text-indigo-900/70 leading-relaxed">
                  Le client valide immédiatement l'offre. Passe à la signature du contrat et au {domain === "hahitantsoa" ? "versement contractuel" : "versement de l'acompte"} pour confirmer fermement la réservation.
                </p>
              </div>
            </div>
            <div className="mt-4 pt-3 border-t border-indigo-200/50 flex items-center justify-end">
              <button
                type="button"
                className="px-5 py-2 bg-indigo-600 hover:bg-indigo-700 text-white rounded-xl text-xs font-bold shadow-xs transition flex items-center gap-1.5"
                disabled={submitting}
                onClick={async () => {
                  setSubmitting(true);
                  setSubmitError(null);
                  try {
                    await issueProspectProforma();
                    setProformaGenerated(true);
                    goNext();
                  } catch (err: unknown) {
                    const message = err instanceof Error ? err.message : "Erreur lors de la préparation du proforma";
                    setSubmitError(message);
                    showToastMsg(`Erreur lors de la préparation : ${message}`, "error");
                  } finally {
                    setSubmitting(false);
                  }
                }}
              >
                <span>Consulter les conditions financières</span>
                <i className="fa-solid fa-arrow-right text-[10px]"></i>
              </button>

            </div>
          </div>
        </div>
      )}

      {issuedProspectProformaId && (
        <div className="mb-6 rounded-2xl border border-emerald-200 bg-emerald-50/80 p-5 text-sm text-emerald-900 shadow-xs" role="status" aria-live="polite">
          <div className="flex items-center gap-2 font-bold text-emerald-800">
            <i className="fa-solid fa-circle-check text-emerald-600 text-base"></i>
            <span>{editingDraftContext.isEditing ? "Nouvelle révision du proforma émise avec succès" : "Proforma émise avec succès"}</span>
          </div>
          <p className="mt-1 text-xs text-emerald-700">
            {editingDraftContext.isEditing
              ? `Le dossier ${editingDraftContext.publicReference || editingDraftContext.draftId} a été mis à jour avec le nouveau contenu. La nouvelle révision officielle est prête.`
              : `Le document officiel a été généré avec une durée de validité de ${proformaValidity} jours. Le statut commercial du contact est conservé.`}
          </p>
          <div className="mt-4 flex flex-wrap gap-2">
            {editingDraftContext.isEditing ? (
              <button
                type="button"
                className="rounded-xl bg-emerald-700 px-4 py-2 text-xs font-bold text-white hover:bg-emerald-800 shadow-xs transition flex items-center gap-1.5 cursor-pointer"
                onClick={() => onNavigate("reservation-detail", editingDraftContext.domain === "hahitantsoa" ? `hahitantsoa:${editingDraftContext.draftId}` : editingDraftContext.draftId)}
              >
                <i className="fa-solid fa-arrow-left"></i>
                <span>Valider et retourner au dossier</span>
              </button>
            ) : (
              <button
                type="button"
                className="rounded-xl bg-emerald-700 px-4 py-2 text-xs font-bold text-white hover:bg-emerald-800 shadow-xs transition flex items-center gap-1.5"
                onClick={() => onNavigate("customer", selectedClientId)}
              >
                <i className="fa-solid fa-user"></i>
                <span>Voir le dossier client / prospect</span>
              </button>
            )}
            <button
              type="button"
              className="rounded-xl border border-emerald-300 bg-white px-4 py-2 text-xs font-bold text-emerald-800 hover:bg-emerald-50 transition flex items-center gap-1.5 cursor-pointer"
              onClick={() => onNavigate("documents")}
            >
              <i className="fa-solid fa-folder-open"></i>
              <span>Consulter dans le Hub Documentaire</span>
            </button>
          </div>
        </div>
      )}

      <div className="flex justify-between items-center mt-6 pt-4 border-t border-slate-100">
        <button
          className="px-4 py-2 text-indigo-600 hover:text-indigo-800 font-medium text-sm cursor-pointer"
          onClick={() => {
            if (editingDraftContext.isEditing) {
              setIssuedProspectProformaId(null);
              setProspectProformaEmission(prev => prev ? { ...prev, documentId: undefined, htmlGenerated: false, documentPdfGenerated: false } : null);
            }
            jumpTo(4);
          }}
        >
          <i className="fa-solid fa-arrow-left mr-1.5 text-xs"></i>Modifier lignes
        </button>
        <div className="flex items-center gap-3">
          {editingDraftContext.isEditing ? (
            <button
              type="button"
              className="px-4 py-2.5 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-xl font-semibold text-xs transition cursor-pointer"
              onClick={() => onNavigate("reservation-detail", editingDraftContext.domain === "hahitantsoa" ? `hahitantsoa:${editingDraftContext.draftId}` : editingDraftContext.draftId)}
            >
              <i className="fa-solid fa-arrow-left mr-1.5"></i>Retourner au dossier
            </button>
          ) : (
            <button
              type="button"
              className="px-4 py-2.5 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-xl font-semibold text-xs transition"
              onClick={() => {
                 setProformaGenerated(true);
                 saveDraft();
                 showToastMsg("Brouillon sauvegardé avec succès.", 'success');
              }}
            >
              <i className="fa-solid fa-floppy-disk mr-1.5"></i>Sauvegarder brouillon
            </button>
          )}
        </div>
      </div>
    </div>
  );


  const renderPaymentStep = () => {
    const hahitantsoaDeposit = hahitantsoaDepositAmount;
    const hahitantsoaSchedule = domain === "hahitantsoa"
      ? calculateHahitantsoaPaymentSchedule(totalAmount, hahitantsoaDeposit, hDetails.startDate || hDetails.date)
      : null;
    const requiredPaymentAmount = domain === "hahitantsoa"
      ? hahitantsoaDeposit
      : prospectProformaEmission?.requiredDepositAmount ?? totalAmount * TITAN_DEFAULT_ADVANCE_RATE;
    const recordedPaymentAmount = recordedPayments.reduce((sum, item) => sum + item.amount, 0);
    const totalRemainingBalance = Math.max(0, totalAmount - recordedPaymentAmount);
    const remainingRequiredPayment = Math.max(0, requiredPaymentAmount - recordedPaymentAmount);
    const currentPaymentAmount = Number(payment.amount || 0);

    return (
      <div className="bg-white rounded-2xl border border-slate-100 p-6 shadow-sm animate-fade-in">
        <h3 className="text-lg font-bold text-slate-800 mb-4">Conditions financières</h3>
        <p className="text-sm text-slate-500 mb-6">Préparez les conditions financières sans encaisser de paiement. Après génération et signature du contrat officiel valide, enregistrez le versement réel depuis le dossier.</p>
        
        <div className="bg-orange-50 p-4 rounded-xl border border-orange-200 mb-6 flex justify-between items-center">
          <div>
            <h4 className="font-bold text-orange-800 text-sm mb-1">Caution obligatoire</h4>
            <p className="text-xs text-orange-700">À régler lors du solde. Restituée après l'événement s'il n'y a pas de casse. Déduite en cas de dommages (solde restant à la charge du client si dépassement).</p>
          </div>
          <div className="font-bold text-lg text-orange-900 ml-4 whitespace-nowrap">
            {(domain === 'hahitantsoa' ? hahitantsoaCautionAmount : calculateTitanCautionAmount(totalAmount)).toLocaleString('fr-FR')} Ar
          </div>
        </div>

        {domain === 'hahitantsoa' && hDetails.durationOption === 'night_2' && (
          <div className="bg-purple-50 p-4 rounded-xl border border-purple-200 mb-6 flex justify-between items-center">
            <div>
              <h4 className="font-bold text-purple-900 text-sm mb-1 flex items-center gap-1.5">
                <i className="fa-solid fa-moon text-purple-600"></i> Frais de sécurité nocturne obligatoire (Option Nuit 2)
              </h4>
              <p className="text-xs text-purple-700">Obligatoire pour toute prestation jusqu'à 03h30 du matin. Non remboursable, exclu du montant HT/TTC du proforma. Donne lieu à un reçu officiel dédié.</p>
            </div>
            <div className="font-bold text-lg text-purple-900 ml-4 whitespace-nowrap">
              150 000 Ar
            </div>
          </div>
        )}

        {domain === 'titan' && (
          <div className="bg-blue-50 p-4 rounded-xl border border-blue-200 mb-6">
             <h4 className="font-bold text-blue-800 text-sm mb-1">Règles Financières Titan</h4>
             <ul className="list-disc pl-5 text-sm text-blue-700 space-y-1">
               <li>Acompte contractuel : <strong>{TITAN_DEFAULT_ADVANCE_RATE * 100}%</strong> du total</li>
               <li>Solde dû <strong>{TITAN_BALANCE_DUE_DAYS_BEFORE_PICKUP} jours</strong> avant le prélèvement/livraison (soit le {new Date(new Date(tDetails.pickupDate || tDetails.startDate).getTime() - (TITAN_BALANCE_DUE_DAYS_BEFORE_PICKUP * 24 * 60 * 60 * 1000)).toLocaleDateString('fr-FR')})</li>
               <li>Dépôt de garantie Titan : <strong>{calculateTitanCautionAmount(totalAmount).toLocaleString('fr-FR')} Ar</strong></li>
             </ul>
          </div>
        )}

        {domain === "hahitantsoa" && (
          <div className="mb-6 rounded-xl border border-indigo-200 bg-indigo-50 p-4 text-sm text-indigo-900">
            <h4 className="font-bold">Modalités Hahitantsoa</h4>
            <p className="mt-1">Le versement contractuel est dû après signature. Le solde peut être versé progressivement avant les échéances ci-dessous.</p>
            <div className="mt-4 grid gap-3 sm:grid-cols-3">
              <div className="rounded-lg bg-white/70 p-3"><p className="text-xs font-semibold uppercase text-indigo-600">Versement contractuel</p><p className="mt-1 font-bold">{hahitantsoaSchedule?.depositAmount.toLocaleString("fr-FR")} Ar</p><p className="text-xs text-indigo-700">À la réservation</p></div>
              <div className="rounded-lg bg-white/70 p-3"><p className="text-xs font-semibold uppercase text-indigo-600">1ère tranche</p><p className="mt-1 font-bold">{hahitantsoaSchedule?.firstInstallment.toLocaleString("fr-FR")} Ar</p><p className="text-xs text-indigo-700">Au plus tard le {formatDateFr(hahitantsoaSchedule?.firstDue)}</p></div>
              <div className="rounded-lg bg-white/70 p-3"><p className="text-xs font-semibold uppercase text-indigo-600">2ème tranche</p><p className="mt-1 font-bold">{hahitantsoaSchedule?.secondInstallment.toLocaleString("fr-FR")} Ar</p><p className="text-xs text-indigo-700">Au plus tard le {formatDateFr(hahitantsoaSchedule?.secondDue)}</p></div>
            </div>
          </div>
        )}

        <div className="bg-slate-50 p-6 rounded-xl border border-slate-200 mb-6">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
            <div>
              <label className="block text-sm font-medium text-slate-700 mb-1">Mode de paiement envisagé</label>
              <select 
                className="w-full border border-slate-300 rounded-lg p-2.5 text-sm"
                value={payment.method}
                onChange={e => setPayment({...payment, method: e.target.value})}
              >
                <option>Espèces</option>
                <option>Chèque</option>
                <option>Mobile Money</option>
                <option>Virement</option>
                <option>Carte Bancaire</option>
              </select>
            </div>
            <div>
              {domain === 'hahitantsoa' ? (
                <>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Versement contractuel</label>
                  <div className="rounded-lg border border-indigo-200 bg-indigo-50 p-2.5 text-sm font-bold text-indigo-800">
                    {hahitantsoaDeposit.toLocaleString('fr-FR')} Ar — payable à la réservation
                  </div>
                </>
              ) : (
                <>
                  <label className="block text-sm font-medium text-slate-700 mb-1">Acompte contractuel Titan</label>
                  <div className="rounded-lg border border-blue-200 bg-blue-50 p-2.5 text-sm font-bold text-blue-800">
                    {requiredPaymentAmount.toLocaleString('fr-FR')} Ar — {TITAN_DEFAULT_ADVANCE_RATE * 100}% du total
                  </div>
                </>
              )}
            </div>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label htmlFor="reservation-payment-amount" className="block text-sm font-medium text-slate-700 mb-1">Montant envisagé (Ar)</label>
              <input 
                id="reservation-payment-amount"
                type="number" 
                min="1"
                max={totalRemainingBalance || undefined}
                className="w-full border border-slate-300 rounded-lg p-2.5 text-sm font-bold" 
                value={payment.amount}
                placeholder={(remainingRequiredPayment > 0 ? remainingRequiredPayment : totalRemainingBalance).toLocaleString('fr-FR')}
                onChange={e => {
                  const amt = e.target.value;
                  setPayment({...payment, amount: amt});
                }} 
              />
              <p className="mt-1 text-xs text-slate-500">
                {remainingRequiredPayment > 0
                  ? `Versement minimum de ${remainingRequiredPayment.toLocaleString('fr-FR')} Ar requis après signature (maximum : ${totalRemainingBalance.toLocaleString('fr-FR')} Ar).`
                  : `Le client peut verser jusqu’au solde total restant de ${totalRemainingBalance.toLocaleString('fr-FR')} Ar.`}
              </p>
            </div>
            <div>
              <div className="space-y-2">
                <div>
                  <span className="block text-xs font-semibold text-slate-500 uppercase">Reste pour le versement requis (simulation)</span>
                  <div className="w-full bg-slate-100 border border-slate-300 rounded-lg p-2 text-sm font-bold text-slate-700">
                    {remainingRequiredPayment === 0
                      ? "0 Ar (Versement requis atteint ✓)"
                      : `${Math.max(0, remainingRequiredPayment - currentPaymentAmount).toLocaleString('fr-FR')} Ar`}
                  </div>
                </div>
                <div>
                  <span className="block text-xs font-semibold text-slate-500 uppercase">Solde simulé après versement</span>
                  <div className="w-full bg-slate-100 border border-slate-300 rounded-lg p-2 text-sm font-bold text-slate-700">
                    {Math.max(0, totalRemainingBalance - currentPaymentAmount).toLocaleString('fr-FR')} Ar
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div className="mb-6 rounded-xl border border-slate-200 bg-white p-4" aria-live="polite">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 className="font-bold text-slate-800">Paiements enregistrés</h4>
            <span className="text-sm font-semibold text-slate-600">
              {recordedPaymentAmount.toLocaleString('fr-FR')} / {requiredPaymentAmount.toLocaleString('fr-FR')} Ar
            </span>
          </div>
          {recordedPayments.length === 0 ? (
            <p className="mt-2 text-sm text-slate-500">Aucun paiement enregistré dans ce dossier.</p>
          ) : (
            <ul className="mt-3 space-y-2">
              {recordedPayments.map((item, index) => (
                <li key={item.id} className="flex items-center justify-between rounded-lg bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
                  <span>Paiement {index + 1} — {item.method}</span>
                  <strong>{item.amount.toLocaleString('fr-FR')} Ar</strong>
                  <details open={index === recordedPayments.length - 1} className="w-full"><summary className="cursor-pointer">Voir le reçu officiel</summary><OfficialPaymentReceipt documentId={item.receiptDocumentId} draftId={prospectProformaEmission?.draftId} domain={domain} /></details>
                </li>
              ))}
            </ul>
          )}
          {remainingRequiredPayment === 0 && (
            <p className="mt-3 text-sm font-semibold text-emerald-700">Le montant requis est déjà atteint d’après les paiements enregistrés. Vérifiez le contrat avant toute nouvelle opération.</p>
          )}
        </div>

        <div className="mt-6 pt-6 border-t border-slate-100">
          <h4 className="text-md font-bold text-slate-800 mb-1">Pièces jointes paiement</h4>
          <p className="text-xs text-slate-500 mb-4">Justificatifs existants uniquement. Cet écran ne crée aucun paiement ni reçu ; tout nouveau versement est enregistré après signature dans le dossier.</p>
          <div className="flex flex-wrap items-center gap-3 mb-4">
             <label className="text-xs font-semibold text-slate-600">Intitulé<input id="paymentAttachmentLabel" className="mt-1 block rounded-lg border border-slate-300 p-2 text-sm" placeholder="Ex. reçu d'acompte" /></label>
             <select id="paymentCat" className="border border-slate-300 rounded-lg p-2 text-sm bg-white min-w-[200px]">
               <option value="Justificatif paiement">Justificatif paiement</option>
               <option value="Reçu">Reçu</option>
               <option value="Capture Mobile Money">Capture Mobile Money</option>
               <option value="Copie chèque">Copie chèque</option>
               <option value="Bordereau virement">Bordereau virement</option>
               <option value="Preuve carte bancaire">Preuve carte bancaire</option>
               <option value="Pièce jointe email">Pièce jointe email</option>
               <option value="Autre">Autre</option>
             </select>
             <input type="file" multiple id="paymentFile" className="text-sm file:mr-4 file:py-2 file:px-4 file:rounded-full file:border-0 file:text-sm file:font-semibold file:bg-green-50 file:text-green-700 hover:file:bg-green-100" accept=".jpg,.jpeg,.png,.webp,.pdf" />
             <button 
               className="px-4 py-2 bg-slate-100 text-slate-700 rounded-lg font-medium text-sm hover:bg-slate-200 transition-colors whitespace-nowrap"
               onClick={() => {
                 const cat = (document.getElementById('paymentCat') as HTMLSelectElement).value;
                 const fileInput = document.getElementById('paymentFile') as HTMLInputElement;
                 const label = (document.getElementById('paymentAttachmentLabel') as HTMLInputElement).value;
                 if (!label.trim()) { showToastMsg("Indiquez l'intitulé de la pièce jointe.", "warning"); return; }
                 addAttachment('payment', cat, fileInput.files, label);
                 fileInput.value = "";
                 (document.getElementById('paymentAttachmentLabel') as HTMLInputElement).value = "";
               }}
             >
               <i className="fa-solid fa-plus mr-1"></i> Ajouter
             </button>
          </div>
          {paymentAttachments.length === 0 ? (
            <p className="text-sm text-slate-400 italic">Aucune pièce jointe enregistrée.</p>
          ) : (
            <ul className="space-y-2">
              {paymentAttachments.map(att => (
                <li key={att.id} className="flex justify-between items-center bg-slate-50 px-4 py-2 rounded-lg text-sm border border-slate-100">
                  <span><span className="font-semibold text-slate-700">{att.label || att.category} :</span> <span className="text-slate-600">{att.name}</span> <span className={att.uploadedId ? "text-emerald-600" : "text-amber-600"}>{att.uploadedId ? "(enregistrée)" : "(à téléverser)"}</span></span>
                  <button className="text-red-400 hover:text-red-600" onClick={() => removeAttachment('payment', att.id)} title="Supprimer">
                    <i className="fa-solid fa-trash"></i>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="flex justify-between mt-8 pt-4 border-t border-slate-100">
          <button className="px-4 py-2 text-slate-500 hover:text-slate-700 font-medium text-sm" onClick={goBack}>Retour au proforma</button>
          <button
            className="px-4 py-2 bg-green-600 text-white rounded-lg font-medium text-sm disabled:opacity-50 shadow-md hover:bg-green-700"
            disabled={submitting || serverDraftSaving}
            onClick={async () => {
              try {
                setSubmitting(true);
                setSubmitError(null);
                await persistRecovery();
                if (activeClient?.status === "Prospect" && selectedClientId) {
                  await convertProspectToClient(selectedClientId);
                  setApiCustomers(prev => prev.map(c =>
                    c.id === selectedClientId ? { ...c, lifecycle_status: "client" } : c
                  ));
                }
                await goNext();
              } catch (err: any) {
                setSubmitError(err?.message || "Erreur lors de la préparation du contrat.");
              } finally {
                setSubmitting(false);
              }
            }}
          >
            Passer à l’aperçu du contrat
          </button>
        </div>
      </div>
    );
  };

  const renderContractPreviewStep = () => {
    const paidAmount = recordedPayments.reduce((sum, item) => sum + item.amount, 0);
    const remainingAmount = Math.max(0, totalAmount - paidAmount);
    const requiredCaution = domain === "hahitantsoa" ? hahitantsoaCautionAmount : Math.round(totalAmount * 0.5);
    const projectedContractRef = documentReference
      ? (documentReference.endsWith("-CT")
          ? documentReference
          : documentReference.endsWith("-PF")
            ? documentReference.replace(/-PF$/, "-CT")
            : `${documentReference}-CT`)
      : "Référence officielle attribuée lors de la génération";
    const eventDateLabel = domain === "hahitantsoa"
      ? (hDetails.startDate ? `${hDetails.startDate} ${hDetails.startTime ? `(${hDetails.startTime} - ${hDetails.endTime})` : ''}` : (hDetails.date || "Non définie"))
      : (tDetails.startDate ? `${tDetails.startDate} au ${tDetails.endDate}` : (tDetails.period || "Non définie"));

    const activeDocKey = domain === "hahitantsoa" && contractPreviewTab === "discharge"
      ? "hahitantsoa.liability_release.v1"
      : domain === "hahitantsoa"
        ? "hahitantsoa.contract.v1"
        : "titan.material_contract.v1";
    const activeDocType = domain === "hahitantsoa" && contractPreviewTab === "discharge"
      ? "decharge"
      : "contrat";

    return (
      <div className="bg-white rounded-2xl border border-slate-100 p-8 shadow-sm animate-fade-in relative">
        <div className="absolute top-8 right-8 text-slate-200 pointer-events-none">
          <i className="fa-solid fa-file-signature fa-4x"></i>
        </div>
        <h3 className="text-2xl font-bold text-slate-800 mb-2">Aperçu Contrat</h3>
        {recordedPayments.map((item, index) => <details open={index === recordedPayments.length - 1} key={item.id} className="my-3 rounded-xl border p-3"><summary className="cursor-pointer">Reçu officiel — {item.amount.toLocaleString("fr-FR")} Ar</summary><OfficialPaymentReceipt documentId={item.receiptDocumentId} draftId={prospectProformaEmission?.draftId} domain={domain} /></details>)}
        <div className="flex flex-wrap items-center gap-3 mb-6">
          <span className="bg-emerald-100 text-emerald-800 px-3 py-1 rounded-full text-xs font-bold uppercase tracking-wide">
            Prêt pour contractualisation
          </span>
          <span className="text-sm text-slate-600 font-medium">
            Réf. prévue : <strong className="font-mono text-slate-900">{projectedContractRef}</strong>
          </span>
          <span className="text-sm text-slate-500">
            Événement : {eventDateLabel}
          </span>
        </div>

        {/* Executive summary cards */}
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-6">
          <div className="bg-slate-50 border border-slate-200/80 rounded-2xl p-4">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 block mb-1">Total TTC</span>
            <span className="text-lg font-bold text-slate-900">{(totalAmount || 0).toLocaleString('fr-FR')} Ar</span>
          </div>
          <div className="bg-emerald-50/60 border border-emerald-200/80 rounded-2xl p-4">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-emerald-700 block mb-1">{domain === "hahitantsoa" ? "Versement enregistré" : "Acompte enregistré"}</span>
            <div className="flex items-center gap-1.5">
              <span className="text-lg font-bold text-emerald-800">{paidAmount.toLocaleString('fr-FR')} Ar</span>
              {paidAmount >= (domain === "hahitantsoa" ? hahitantsoaDepositAmount : (totalAmount * TITAN_DEFAULT_ADVANCE_RATE)) && (
                <span className="text-[10px] font-bold bg-emerald-200 text-emerald-900 px-1.5 py-0.5 rounded">Couvert ✓</span>
              )}
            </div>
          </div>
          <div className="bg-blue-50/60 border border-blue-200/80 rounded-2xl p-4">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-blue-700 block mb-1">Solde restant</span>
            <span className="text-lg font-bold text-blue-900">{remainingAmount.toLocaleString('fr-FR')} Ar</span>
          </div>
          <div className="bg-amber-50/60 border border-amber-200/80 rounded-2xl p-4">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-amber-700 block mb-1">Caution obligatoire</span>
            <span className="text-lg font-bold text-amber-900">{requiredCaution.toLocaleString('fr-FR')} Ar</span>
          </div>
        </div>

        {/* Document switcher for Hahitantsoa / Document header for Titan */}
        {domain === "hahitantsoa" ? (
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4 pb-3 border-b border-slate-100">
            <div className="flex items-center gap-2">
              <i className="fa-solid fa-folder-tree text-indigo-600"></i>
              <span className="text-xs font-bold uppercase tracking-wider text-slate-500">Documents contractuels :</span>
            </div>
            <div className="flex rounded-xl bg-slate-100 p-1 border border-slate-200">
              <button
                type="button"
                onClick={() => setContractPreviewTab("contract")}
                className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 cursor-pointer ${
                  contractPreviewTab === "contract"
                    ? "bg-white text-indigo-700 shadow-xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <i className="fa-solid fa-file-contract"></i>
                <span>Contrat de location</span>
                <span className="text-[10px] bg-indigo-50 text-indigo-700 px-1.5 py-0.5 rounded font-mono">Principal</span>
              </button>
              <button
                type="button"
                onClick={() => setContractPreviewTab("discharge")}
                className={`px-4 py-2 rounded-lg text-xs font-bold transition-all flex items-center gap-2 cursor-pointer ${
                  contractPreviewTab === "discharge"
                    ? "bg-white text-purple-700 shadow-xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <i className="fa-solid fa-shield-halved"></i>
                <span>Décharge de responsabilité</span>
                <span className="text-[10px] bg-purple-50 text-purple-700 px-1.5 py-0.5 rounded font-mono">Annexe</span>
              </button>
            </div>
          </div>
        ) : (
          <div className="flex items-center justify-between gap-3 mb-4 pb-3 border-b border-slate-100">
            <div className="flex items-center gap-2">
              <i className="fa-solid fa-file-contract text-blue-600"></i>
              <span className="text-xs font-bold uppercase tracking-wider text-slate-500">Document contractuel officiel :</span>
              <span className="font-semibold text-xs text-slate-800">Contrat de location matériel Titan (CGV, mise à disposition & restitution)</span>
            </div>
            <span className="text-[10px] font-bold uppercase tracking-wide bg-blue-100 text-blue-800 px-2 py-0.5 rounded-full">
              Modèle officiel
            </span>
          </div>
        )}

        <div className="mb-6">
          <DocumentPreviewDispatcher
            key={activeDocKey}
            type={activeDocType}
            templateKey={activeDocKey}
            domain={domain as 'titan' | 'hahitantsoa'}
            reservationDraftId={domain === 'titan' ? prospectProformaEmission?.draftId : null}
            hahitantsoaEventDraftId={domain === 'hahitantsoa' ? prospectProformaEmission?.draftId : null}
            client={activeClient}
            date={new Date().toLocaleDateString('fr-FR')}
            refNumber={projectedContractRef}
            eventDate={domain === 'hahitantsoa' ? (hDetails.startDate || hDetails.date) : (tDetails.startDate || tDetails.period)}
            materials={selectedMaterials}
            services={selectedServices}
            deliveryFee={deliveryFee}
            totalAmount={totalAmount}
            subTotalAmount={subTotalAmount}
            discountAmount={discountAmount}
            paidAmount={paidAmount}
            paymentMethod={payment.method}
            hDetails={hDetails}
            tDetails={tDetails}
          />
        </div>

        {/* Operational guidance box */}
        <div className="bg-indigo-50/60 border border-indigo-200/80 rounded-2xl p-5 mb-6">
          <div className="flex items-start gap-3.5">
            <div className="w-10 h-10 rounded-xl bg-indigo-100 text-indigo-700 flex items-center justify-center shrink-0">
              <i className="fa-solid fa-file-signature text-lg"></i>
            </div>
            <div className="space-y-1 flex-1">
              <h4 className="font-bold text-slate-900 text-sm">
                Génération officielle & confirmation du dossier
              </h4>
              <p className="text-xs text-slate-600 leading-relaxed">
                En validant ci-dessous, le système attribue la référence définitive <strong className="font-mono">{projectedContractRef}</strong>,
                génère les documents contractuels PDF officiels
                {domain === "hahitantsoa" ? " (Contrat de location & Décharge de responsabilité civile)" : " (Contrat de location matériel)"},
                puis ouvre la fiche de réservation pour signature. Le versement réel ne peut être enregistré qu’après signature du contrat valide, avant la confirmation finale.
              </p>
            </div>
          </div>
        </div>

        {submitError && (
          <div className="mb-4 p-4 rounded-xl bg-red-50 border border-red-200 text-xs text-red-700 flex items-center gap-2" role="alert">
            <i className="fa-solid fa-triangle-exclamation text-red-600 text-base shrink-0"></i>
            <span>{submitError}</span>
          </div>
        )}

        <div className="flex flex-col-reverse sm:flex-row justify-between items-center gap-4 pt-4 border-t border-slate-100">
          <button
            type="button"
            className="px-5 py-2.5 text-slate-600 hover:text-slate-900 font-semibold text-sm flex items-center gap-2 rounded-xl hover:bg-slate-100 transition cursor-pointer"
            onClick={goBack}
            disabled={submitting}
          >
            <i className="fa-solid fa-arrow-left text-xs"></i>
            <span>Retour aux conditions financières</span>
          </button>
          <button 
            type="button"
            className={`px-8 py-3 bg-emerald-600 hover:bg-emerald-700 text-white rounded-xl font-bold text-sm shadow-md hover:shadow-lg transition-all flex items-center gap-2 ${submitting ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer hover:-translate-y-0.5'}`}
            disabled={submitting}
            onClick={async () => {
              try {
                setSubmitting(true);
                setSubmitError(null);
                await persistRecovery();
                const generated = await ensureContractGenerated();
                const customerId = await ensureCustomerId();
                await uploadPendingAttachments({
                  customerId,
                  ...(domain === "hahitantsoa"
                    ? { hahitantsoaEventDraftId: generated.draftId }
                    : { reservationDraftId: generated.draftId }),
                });
                const msg = domain === "hahitantsoa"
                  ? "Contrat Hahitantsoa préparé avec succès. Signature, versement et confirmation restent à effectuer."
                  : "Contrat Titan préparé avec succès. Signature, versement et confirmation restent à effectuer.";
                showToastMsg(msg, 'success');
                await persistRecovery({ status: "completed" });
                clearDraft(false);
                onNavigate("reservation-detail", `${domain}:${generated.draftId}`);
              } catch (err: any) {
                setSubmitError(err?.message || "Erreur lors de la création du dossier");
                showToastMsg("Erreur : " + (err?.message || "inconnue"), 'error');
              } finally {
                setSubmitting(false);
              }
            }}
          >
            {submitting ? (
              <>
                <i className="fa-solid fa-spinner fa-spin text-base"></i>
                <span>Génération du contrat en cours...</span>
              </>
            ) : (
              <>
                <i className="fa-solid fa-file-signature text-base"></i>
                <span>Générer le contrat et ouvrir le dossier</span>
              </>
            )}
          </button>
        </div>
      </div>
    );
  };

  const renderCurrentStep = () => {
    if (step === 0) return <div data-tutorial="reservation-new-type-select">{renderStep0()}</div>;
    
    if (path === "client_first") {
      if (step === 1) return <div data-tutorial="reservation-new-client-step">{renderClientStep()}</div>;
      if (step === 2) return <div data-tutorial="reservation-new-domain-step">{renderDomainStep()}</div>;
    } else {
      if (step === 1) return <div data-tutorial="reservation-new-domain-step">{renderDomainStep()}</div>;
      if (step === 2) return <div data-tutorial="reservation-new-client-step">{renderClientStep()}</div>;
    }

    if (step === 3) return <div data-tutorial="reservation-new-dates-step">{renderDetailsStep()}</div>;
    if (step === 4) return <div data-tutorial="reservation-new-items-step">{renderCatalogStep()}</div>;
    if (step === 5) return renderServicesStep();
    if (step === 6) return <div data-tutorial="reservation-new-summary-step">{renderSummaryStep()}</div>;
    if (step === 7) return renderProformaStep();
    if (step === 8) return renderPaymentStep();
    if (step === 9) return renderContractPreviewStep();

    return null;
  };

  if (checkingRecovery) return <div className="page active p-6" role="status">Recherche des parcours privés enregistrés…</div>;

  if (showDraftPrompt) {
    const saved = localStorage.getItem(draftKey);
    let draftInfo: any = null;
    try {
      if (saved) draftInfo = JSON.parse(saved);
    } catch {}

    const draftClientName = draftInfo?.selectedClientId
      ? clients.find(c => c.id === draftInfo.selectedClientId)?.name || draftInfo.selectedClientId
      : draftInfo?.newClient?.name;
    const draftDomain = draftInfo?.domain;
    const draftDate = draftDomain === "hahitantsoa" ? draftInfo?.hDetails?.startDate : draftInfo?.tDetails?.startDate;

    return (
      <div className="page active max-w-2xl mx-auto mt-12 text-center" role="dialog" aria-modal="true" aria-labelledby="draft-prompt-title">
        <div className="bg-white rounded-2xl border border-slate-100 p-10 shadow-sm animate-fade-in">
          <div className="w-20 h-20 bg-indigo-100 text-indigo-500 rounded-full flex items-center justify-center text-4xl mx-auto mb-6">
            <i className="fa-solid fa-file-signature"></i>
          </div>
          <h2 id="draft-prompt-title" tabIndex={-1} className="text-2xl font-bold text-slate-800 mb-4">Parcours de réservation en cours</h2>
          <p className="text-slate-600 mb-8">
            Un parcours de réservation est déjà commencé
            {draftDomain === 'hahitantsoa' ? ' pour un événement Hahitantsoa' : draftDomain === 'titan' ? ' pour une location Titan' : ''}
            {draftClientName ? ` (${draftClientName})` : ''}
            {draftDate ? ` prévu le ${draftDate}` : ''}.
            <br />
            Voulez-vous reprendre là où vous vous étiez arrêté ou directement commencer une nouvelle réservation ?
          </p>
          <p role="status" className="mb-4 text-sm text-slate-600">{recoveryStatus}</p>
          {serverSessions.map(session => <div key={session.id} data-testid={`wizard-session-${session.id}`} className="mb-4 rounded-xl border border-slate-200 p-3">
            <p>Parcours privé {session.domain === "titan" ? "Titan" : session.domain === "hahitantsoa" ? "Hahitantsoa" : "en cours"} — étape {session.step} — enregistré le {new Date(session.updated_at).toLocaleString("fr-FR")}</p>
            <button type="button" disabled={restoringDraft} className="px-6 py-3 text-indigo-700 underline" onClick={() => void restoreDraft(session.id)}>Reprendre cette version serveur</button>
          </div>)}
          {draftWarning && <p role="alert" className="mb-4 text-rose-700">{draftWarning}</p>}
          <div className="flex flex-col sm:flex-row justify-center gap-4">
            <button 
              type="button"
              disabled={restoringDraft}
              onClick={() => { if (param?.startsWith("edit-")) { clearDraft(false); onNavigate("reservation-new"); } else clearDraft(true); }}
              className="px-6 py-3 bg-slate-100 text-slate-700 font-medium rounded-xl hover:bg-slate-200 transition-colors flex items-center justify-center gap-2"
            >
              <i className="fa-solid fa-plus"></i>
              <span>Nouvelle réservation</span>
            </button>
            <button 
              type="button"
              disabled={restoringDraft || !saved} onClick={() => void restoreDraft()}
              className="px-6 py-3 bg-indigo-600 text-white font-medium rounded-xl hover:bg-indigo-700 transition-colors shadow-sm flex items-center justify-center gap-2"
            >
              <i className="fa-solid fa-rotate-left"></i>
              <span>Reprendre le secours local de cet appareil</span>
            </button>
          </div>
          <div className="mt-8 pt-6 border-t border-slate-100">
            <button 
              type="button"
              onClick={() => {
                if (isReservationClientParam(param) || (param && param.startsWith('PROS-'))) {
                  onNavigate('customer', param);
                } else {
                  onNavigate('dashboard');
                }
              }}
              className="text-slate-500 hover:text-slate-700 text-sm font-medium"
            >
              <i className="fa-solid fa-arrow-left mr-2"></i> Quitter sans modifier
            </button>
          </div>
        </div>
      </div>
    );
  }


  // Si on est sur #reservation-new/CUST-XXX mais que le client n'existe pas
  if (isReservationClientParam(param) && !loadingClients && !clients.find(c => c.id === param)) {
    return (
      <div className="page active max-w-2xl mx-auto mt-12 text-center">
        <div className="bg-white rounded-2xl border border-slate-100 p-10 shadow-sm animate-fade-in">
          <h2 className="text-2xl font-bold text-slate-800 mb-4">Client introuvable</h2>
          <button 
            onClick={() => onNavigate('customers')}
            className="px-4 py-3 bg-slate-100 text-slate-600 font-medium text-sm rounded-xl hover:bg-slate-200 transition-colors"
          >
            Retour aux Clients & Prospects
          </button>
        </div>
      </div>
    );
  }

  return (
    <div ref={wizardRootRef} tabIndex={-1} className="page active space-y-6 max-w-4xl mx-auto">
      <div className="mb-6">
        {editingDraftContext.isEditing ? (
          <>
            <div className="text-sm font-medium text-slate-500 mb-2">
              <span className="hover:text-indigo-600 cursor-pointer transition-colors" onClick={() => onNavigate(editingDraftContext.domain === "hahitantsoa" ? "hahitantsoa" : "titan")}>
                {editingDraftContext.domain === "hahitantsoa" ? "Événements Hahitantsoa" : "Réservations Titan"}
              </span>
              <span className="mx-2">/</span>
              <span className="hover:text-indigo-600 cursor-pointer transition-colors" onClick={() => onNavigate('reservation-detail', editingDraftContext.domain === "hahitantsoa" ? `hahitantsoa:${editingDraftContext.draftId}` : editingDraftContext.draftId)}>
                Dossier {editingDraftContext.publicReference || editingDraftContext.draftId}
              </span>
              <span className="mx-2">/</span>
              <span className="text-slate-800 font-bold">Modification du devis</span>
            </div>
            <div className="flex items-center justify-between">
              <div>
                <h2 className="text-2xl font-bold text-slate-800">
                  Modification du devis / proforma
                </h2>
                <p className="text-sm text-slate-500">
                  Dossier <span className="font-mono font-bold text-indigo-700">{editingDraftContext.publicReference || editingDraftContext.draftId}</span> ({editingDraftContext.domain === "hahitantsoa" ? "Hahitantsoa" : "Titan"})
                </p>
              </div>
              <button
                type="button"
                onClick={() => onNavigate('reservation-detail', editingDraftContext.domain === "hahitantsoa" ? `hahitantsoa:${editingDraftContext.draftId}` : editingDraftContext.draftId)}
                className="text-slate-600 hover:text-slate-900 text-sm font-medium border border-slate-200 bg-white px-3.5 py-2 rounded-xl hover:bg-slate-50 transition-colors shadow-xs flex items-center gap-2 cursor-pointer"
              >
                <i className="fa-solid fa-arrow-left"></i> Retour au dossier
              </button>
            </div>
          </>
        ) : isReservationClientParam(param) ? (
          <>
            <div className="text-sm font-medium text-slate-500 mb-2">
              <span className="hover:text-indigo-600 cursor-pointer transition-colors" onClick={() => onNavigate('customers')}>Clients & Prospects</span>
              <span className="mx-2">/</span>
              <span className="hover:text-indigo-600 cursor-pointer transition-colors" onClick={() => onNavigate('customer', param)}>{clients.find(c => c.id === param)?.name || "Client"}</span>
              <span className="mx-2">/</span>
              <span className="text-slate-800 font-bold">Nouvelle réservation</span>
            </div>
            <div className="flex items-center justify-between">
              <h2 className="text-2xl font-bold text-slate-800">Nouvelle réservation</h2>
              <button 
                onClick={() => onNavigate('customer', param)}
                className="text-slate-500 hover:text-slate-800 text-sm font-medium border border-slate-200 bg-white px-3 py-1.5 rounded-lg hover:bg-slate-50 transition-colors"
              >
                <i className="fa-solid fa-arrow-left mr-2"></i> Retour à la fiche {clients.find(c => c.id === param)?.name || "client"}
              </button>
            </div>
          </>
        ) : (
          <>
            <h2 className="text-2xl font-bold text-slate-800">Assistant de Création</h2>
            <p className="text-sm text-slate-500">Parcours modulable, strictement séparé Hahitantsoa / Titan.</p>
          </>
        )}
      </div>

      <div className="rounded-xl border border-slate-200 bg-white p-4 text-sm">
        <p role="status" aria-live="polite">{checkingRecovery ? "Recherche des parcours privés enregistrés…" : recoveryStatus}</p>
        {!checkingRecovery && <button type="button" className="mt-2 min-h-11 underline text-indigo-700" disabled={restoringDraft} onClick={() => void persistRecovery().catch(() => undefined)}>Réessayer la sauvegarde serveur</button>}
        {recoveryConflict && <>
          <button type="button" className="block min-h-11 underline text-indigo-700" onClick={() => { void getWizardSessions().then(rows => { setServerSessions(rows); setShowDraftPrompt(true); }).catch(() => setDraftWarning("Impossible de charger les versions serveur. Le secours local est conservé.")); }}>Choisir une version serveur à reprendre</button>
          <button type="button" className="block min-h-11 underline text-indigo-700" onClick={() => { recoveryRef.current = new WizardServerRecovery(crypto.randomUUID()); setRecoveryConflict(false); void persistRecovery().catch(() => undefined); }}>Conserver mes saisies dans un nouveau parcours privé</button>
        </>}
      </div>

      {editingDraftContext.isEditing && (
        <div className="mb-6 rounded-2xl border border-amber-200 bg-amber-50/90 p-4 text-amber-900 shadow-xs flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-amber-100 text-amber-800 flex items-center justify-center shrink-0">
              <i className="fa-solid fa-pen-to-square text-lg"></i>
            </div>
            <div>
              <p className="font-bold text-sm">Mode modification du devis proforma</p>
              <p className="text-xs text-amber-800/80">
                Vous modifiez le contenu du devis proforma pour le dossier <strong>{editingDraftContext.publicReference || editingDraftContext.draftId}</strong>.
                Ajustez les détails, matériels ou remises, puis émettez la nouvelle révision à l'étape 7.
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {step < 7 && (
              <button
                type="button"
                data-testid="jump-to-proforma-step-btn"
                onClick={() => jumpTo(7)}
                className="px-3.5 py-2 bg-amber-600 hover:bg-amber-700 text-white rounded-xl text-xs font-bold shadow-xs transition flex items-center gap-1.5 cursor-pointer"
                title="Accéder directement au récapitulatif & proforma révisé"
              >
                <i className="fa-solid fa-bolt"></i>
                <span>Accéder directement au Proforma</span>
              </button>
            )}
            <button
              type="button"
              onClick={() => onNavigate('reservation-detail', editingDraftContext.domain === "hahitantsoa" ? `hahitantsoa:${editingDraftContext.draftId}` : editingDraftContext.draftId)}
              className="text-xs font-bold text-amber-900 hover:text-amber-950 underline px-2 py-1 cursor-pointer"
            >
              Abandonner
            </button>
          </div>
        </div>
      )}
      {draftWarning && <p role="alert" className="text-rose-700">{draftWarning}</p>}
      {editingDraftContext.loading && (
        <div className="bg-blue-50 text-blue-700 p-4 rounded-xl text-sm flex items-center gap-2 mb-6">
          <i className="fa-solid fa-spinner fa-spin"></i> Chargement des données du dossier à modifier...
        </div>
      )}
      {editingDraftContext.error && (
        <div className="bg-rose-50 text-rose-700 p-4 rounded-xl text-sm flex items-center gap-2 mb-6" role="alert">
          <i className="fa-solid fa-triangle-exclamation"></i> {editingDraftContext.error}
        </div>
      )}

      {/* Loading / Error banners for API data */}
      {loadingClients && <div className="bg-blue-50 text-blue-700 p-3 rounded-lg text-sm flex items-center gap-2"><i className="fa-solid fa-spinner fa-spin"></i> Chargement des clients...</div>}
      {errorClients && <div className="bg-rose-50 text-rose-700 p-3 rounded-lg text-sm flex items-center gap-2"><i className="fa-solid fa-triangle-exclamation"></i> {errorClients}</div>}
      {loadingVenues && <div className="bg-blue-50 text-blue-700 p-3 rounded-lg text-sm flex items-center gap-2"><i className="fa-solid fa-spinner fa-spin"></i> Chargement des locaux...</div>}
      {errorVenues && (
        <div className="bg-rose-50 text-rose-700 p-3 rounded-lg text-sm flex items-center justify-between" role="alert">
          <div className="flex items-center gap-2">
            <i className="fa-solid fa-triangle-exclamation"></i>
            <span>{errorVenues}</span>
          </div>
          <button
            type="button"
            onClick={() => fetchVenues()}
            className="text-xs font-semibold text-rose-800 underline hover:text-rose-950 ml-4 flex-shrink-0"
          >
            Réessayer
          </button>
        </div>
      )}
      {loadingCatalog && <div className="bg-blue-50 text-blue-700 p-3 rounded-lg text-sm flex items-center gap-2"><i className="fa-solid fa-spinner fa-spin"></i> Vérification de la disponibilité du catalogue...</div>}
      {errorCatalog && <div className="bg-rose-50 text-rose-700 p-3 rounded-lg text-sm flex items-center gap-2"><i className="fa-solid fa-triangle-exclamation"></i> {errorCatalog}</div>}
      {domain === "hahitantsoa" && errorHahitantsoaTerms && (
        <div className="bg-rose-50 border border-rose-200 text-rose-800 p-3 rounded-lg text-sm flex items-center justify-between" role="alert">
          <div className="flex items-center gap-2">
            <i className="fa-solid fa-circle-exclamation text-rose-600"></i>
            <span>Erreur tarifaire : {errorHahitantsoaTerms}. Les tarifs contractuels officiels du serveur sont obligatoires.</span>
          </div>
          <button
            type="button"
            onClick={() => fetchCommercialTerms()}
            className="text-xs font-semibold text-rose-800 underline hover:text-rose-950 ml-4 flex-shrink-0"
          >
            Réessayer
          </button>
        </div>
      )}
      {submitError && <div className="bg-rose-50 text-rose-700 p-3 rounded-lg text-sm flex items-center gap-2" role="alert" aria-live="assertive"><i className="fa-solid fa-triangle-exclamation"></i> Erreur de soumission : {submitError}</div>}
      {serverDraftSaving && <div className="bg-blue-50 text-blue-700 p-3 rounded-lg text-sm flex items-center gap-2" role="status" aria-live="polite"><i className="fa-solid fa-spinner fa-spin"></i> Enregistrement du dossier en cours...</div>}

      {step > 0 && renderStepper()}

      {renderCurrentStep()}
      
      {toast && (
        <div className={`fixed bottom-4 right-4 text-white px-4 py-3 rounded-lg shadow-xl z-50 flex items-center gap-3 animate-fade-in ${
          toast.type === 'success' ? 'bg-emerald-600' :
          toast.type === 'error' ? 'bg-rose-600' :
          toast.type === 'warning' ? 'bg-amber-600' :
          'bg-slate-800'
        }`}>
          <span>{toast.message}</span>
          <button className="text-white/80 hover:text-white" onClick={() => setToast(null)}><i className="fas fa-times"></i></button>
        </div>
      )}
    </div>
  );
}
