/**
 * Dynamic live-values loader and template resolver for the interactive tutorial
 * and User Manual. Strictly read-only (GET only) and capability-gated so
 * restricted roles never trigger 403 responses.
 */

import {
  getBankProfiles,
  getHahitantsoaCommercialTerms,
  getNumberingSequences,
  type SessionUser,
} from "../api";
import { capabilitiesForUser } from "../capabilities";
import { ROLE_PRESENTATION_CATALOG } from "../prototype/rolePresentation";
import type {
  BankProfile,
  BareRentalCompositionItem,
  HahitantsoaCommercialTerms,
  NumberingSequence,
} from "../types";
import type { TutorialDefinition, TutorialExerciseData, TutorialStep } from "./types";

export type TutorialLiveValuesSource = "default" | "live" | "partial" | "unavailable";

export const DEFAULT_BARE_RENTAL_COMPOSITION: readonly BareRentalCompositionItem[] = [
  { label: "Salle", quantity: 1 },
  { label: "Estrades", quantity: 1 },
  { label: "Table mariés", quantity: 1 },
  { label: "Table DJ", quantity: 1 },
  { label: "Chaises pliables", quantity: 10 },
];

export const REPORT_CATEGORY_LABELS: Record<string, string> = {
  reservations: "Réservations",
  sales_billing: "Ventes & Facturation",
  payments: "Paiements",
  prospects: "Prospects",
  logistics: "Logistique",
  inventory: "Inventaire",
  documents: "Documents",
};

export interface TutorialLiveTerms {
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
  bare_rental_composition: readonly BareRentalCompositionItem[];
  updated_at: string | null;
}

export interface TutorialLiveValues {
  source: TutorialLiveValuesSource;
  terms: TutorialLiveTerms;
  titanDepositPercent: number;
  titanPrefix: string;
  hahitantsoaPrefix: string;
  titanInvoiceExample: string;
  hahitantsoaInvoiceExample: string;
  defaultBanksSummary: string;
  userRolesSummary: string;
  userReportCategoriesSummary: string;
}

export const DEFAULT_TUTORIAL_LIVE_TERMS: TutorialLiveTerms = {
  base_space_rental_amount: "6500000.00",
  included_guest_count: 250,
  excess_guest_amount: "5000.00",
  bare_deposit_amount: "1000000.00",
  logistics_deposit_amount: "1500000.00",
  contract_validity_days: 15,
  night_option_1_amount: "300000.00",
  night_option_2_amount: "500000.00",
  night_security_amount: "150000.00",
  caution_amount: "500000.00",
  bare_rental_composition: DEFAULT_BARE_RENTAL_COMPOSITION,
  updated_at: null,
};

const DEFAULT_YEAR = new Date().getFullYear();

export const DEFAULT_TUTORIAL_LIVE_VALUES: TutorialLiveValues = {
  source: "default",
  terms: DEFAULT_TUTORIAL_LIVE_TERMS,
  titanDepositPercent: 25,
  titanPrefix: "T-",
  hahitantsoaPrefix: "H-",
  titanInvoiceExample: `T-001/${DEFAULT_YEAR}-FA`,
  hahitantsoaInvoiceExample: `H-001/${DEFAULT_YEAR}-FA`,
  defaultBanksSummary: "profils bancaires configurés par marque",
  userRolesSummary: "vos rôles attribués par le serveur",
  userReportCategoriesSummary:
    "Réservations, Ventes & Facturation, Paiements, Prospects, Logistique, Inventaire et Documents (selon vos droits)",
};

export function formatAriary(raw: string | number): string {
  const numeric = typeof raw === "number" ? raw : Number(String(raw).replace(/\s+/g, ""));
  if (!Number.isFinite(numeric)) {
    return `${raw} Ar`;
  }
  const rounded = Math.round(numeric);
  const grouped = String(Math.abs(rounded)).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  return `${rounded < 0 ? "-" : ""}${grouped} Ar`;
}

export function formatBareRentalCompositionItem(item: BareRentalCompositionItem): string {
  return item.quantity > 1 ? `${item.quantity} ${item.label}` : item.label;
}

export function formatBareRentalComposition(
  items: readonly BareRentalCompositionItem[],
): string {
  const valid = items.filter((item) => item.label.trim().length > 0 && item.quantity > 0);
  if (valid.length === 0) {
    return DEFAULT_BARE_RENTAL_COMPOSITION.map(formatBareRentalCompositionItem).join(", ");
  }
  return valid.map(formatBareRentalCompositionItem).join(", ");
}

function isValidNumberField(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function isValidMoneyField(value: unknown): value is string | number {
  if (typeof value === "number") return Number.isFinite(value) && value >= 0;
  if (typeof value === "string" && value.trim().length > 0) {
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed >= 0;
  }
  return false;
}

function parseLiveTerms(raw: unknown): TutorialLiveTerms | null {
  if (!raw || typeof raw !== "object") return null;
  const candidate = raw as Partial<HahitantsoaCommercialTerms>;
  if (
    !isValidMoneyField(candidate.base_space_rental_amount) ||
    !isValidNumberField(candidate.included_guest_count) ||
    !isValidMoneyField(candidate.excess_guest_amount) ||
    !isValidMoneyField(candidate.bare_deposit_amount) ||
    !isValidMoneyField(candidate.logistics_deposit_amount) ||
    !isValidNumberField(candidate.contract_validity_days) ||
    !isValidMoneyField(candidate.night_option_1_amount) ||
    !isValidMoneyField(candidate.night_option_2_amount) ||
    !isValidMoneyField(candidate.night_security_amount) ||
    !isValidMoneyField(candidate.caution_amount)
  ) {
    return null;
  }

  const composition = Array.isArray(candidate.bare_rental_composition)
    ? candidate.bare_rental_composition.filter(
        (item): item is BareRentalCompositionItem =>
          Boolean(item) &&
          typeof item === "object" &&
          typeof item.label === "string" &&
          item.label.trim().length > 0 &&
          typeof item.quantity === "number" &&
          Number.isFinite(item.quantity) &&
          item.quantity > 0,
      )
    : [];

  return {
    base_space_rental_amount: String(candidate.base_space_rental_amount),
    included_guest_count: candidate.included_guest_count,
    excess_guest_amount: String(candidate.excess_guest_amount),
    bare_deposit_amount: String(candidate.bare_deposit_amount),
    logistics_deposit_amount: String(candidate.logistics_deposit_amount),
    contract_validity_days: candidate.contract_validity_days,
    night_option_1_amount: String(candidate.night_option_1_amount),
    night_option_2_amount: String(candidate.night_option_2_amount),
    night_security_amount: String(candidate.night_security_amount),
    caution_amount: String(candidate.caution_amount),
    bare_rental_composition:
      composition.length > 0 ? composition : DEFAULT_BARE_RENTAL_COMPOSITION,
    updated_at: typeof candidate.updated_at === "string" ? candidate.updated_at : null,
  };
}

export function buildUserSessionSummaries(
  user: SessionUser | null | undefined,
): Pick<TutorialLiveValues, "userRolesSummary" | "userReportCategoriesSummary"> {
  if (!user) {
    return {
      userRolesSummary: DEFAULT_TUTORIAL_LIVE_VALUES.userRolesSummary,
      userReportCategoriesSummary: DEFAULT_TUTORIAL_LIVE_VALUES.userReportCategoriesSummary,
    };
  }

  const rawRoles = Array.isArray(user.roles) ? user.roles : [];
  const roleLabels = rawRoles.map((code) => {
    const entry = ROLE_PRESENTATION_CATALOG[code];
    return entry ? entry.shortLabel : code;
  });
  const userRolesSummary =
    roleLabels.length > 0
      ? roleLabels.join(", ")
      : user.is_staff
      ? "Statut technique (is_staff) sans rôle métier explicite"
      : "Aucun rôle métier attribué";

  const rawCategories = Array.isArray(user.reportCategories) ? user.reportCategories : [];
  const categoryLabels = rawCategories.map(
    (code) => REPORT_CATEGORY_LABELS[code] ?? code,
  );
  const userReportCategoriesSummary =
    categoryLabels.length > 0
      ? categoryLabels.join(", ")
      : DEFAULT_TUTORIAL_LIVE_VALUES.userReportCategoriesSummary;

  return { userRolesSummary, userReportCategoriesSummary };
}

function summarizeDefaultBanks(profiles: unknown): string | null {
  if (!Array.isArray(profiles) || profiles.length === 0) return null;
  const valid = profiles.filter(
    (p): p is BankProfile =>
      Boolean(p) &&
      typeof p === "object" &&
      typeof (p as BankProfile).bank_name === "string" &&
      (p as BankProfile).bank_name.trim().length > 0,
  );
  if (valid.length === 0) return null;
  const defaults = valid.filter((p) => p.is_default_for_documents);
  const list = defaults.length > 0 ? defaults : valid;
  const parts = list.map((p) => {
    const scopeLabel = p.business_scope === "titan" ? "Titan" : "Hahitantsoa";
    return `${scopeLabel} : ${p.bank_name.trim()}`;
  });
  return Array.from(new Set(parts)).join(" ; ");
}

function extractSequenceValues(sequences: unknown): Partial<
  Pick<
    TutorialLiveValues,
    "titanPrefix" | "hahitantsoaPrefix" | "titanInvoiceExample" | "hahitantsoaInvoiceExample"
  >
> {
  if (!Array.isArray(sequences) || sequences.length === 0) return {};
  const valid = sequences.filter(
    (s): s is NumberingSequence =>
      Boolean(s) &&
      typeof s === "object" &&
      typeof (s as NumberingSequence).brand === "string" &&
      typeof (s as NumberingSequence).prefix === "string",
  );
  if (valid.length === 0) return {};

  const currentYear = new Date().getFullYear();
  const pickSeq = (brand: string, seqType: string) =>
    valid.find(
      (s) =>
        s.brand === brand &&
        (s.sequence_type ?? "proforma") === seqType &&
        s.year === currentYear,
    ) ??
    valid.find((s) => s.brand === brand && (s.sequence_type ?? "proforma") === seqType);

  const result: Partial<
    Pick<
      TutorialLiveValues,
      "titanPrefix" | "hahitantsoaPrefix" | "titanInvoiceExample" | "hahitantsoaInvoiceExample"
    >
  > = {};

  const titanProforma = pickSeq("titan", "proforma");
  if (titanProforma?.prefix) result.titanPrefix = titanProforma.prefix;

  const hahProforma = pickSeq("hahitantsoa", "proforma");
  if (hahProforma?.prefix) result.hahitantsoaPrefix = hahProforma.prefix;

  const titanInvoice = pickSeq("titan", "invoice");
  if (titanInvoice?.preview_next) result.titanInvoiceExample = titanInvoice.preview_next;

  const hahInvoice = pickSeq("hahitantsoa", "invoice");
  if (hahInvoice?.preview_next) result.hahitantsoaInvoiceExample = hahInvoice.preview_next;

  return result;
}

export async function loadTutorialLiveValues(
  user: SessionUser | null | undefined,
  signal?: AbortSignal,
): Promise<TutorialLiveValues> {
  const sessionSummaries = buildUserSessionSummaries(user);
  if (!user) {
    return {
      ...DEFAULT_TUTORIAL_LIVE_VALUES,
      ...sessionSummaries,
      source: "default",
    };
  }

  const caps = capabilitiesForUser(user);
  const canReadSequences = caps.canSensitiveWrite === true;
  const canReadBanks = caps.canSensitiveWrite === true || caps.canManageFinance === true;

  const [termsResult, seqResult, banksResult] = await Promise.allSettled([
    getHahitantsoaCommercialTerms(signal),
    canReadSequences
      ? getNumberingSequences(undefined, undefined, undefined, signal)
      : Promise.resolve(null),
    canReadBanks ? getBankProfiles(undefined, signal) : Promise.resolve(null),
  ]);

  let terms = DEFAULT_TUTORIAL_LIVE_TERMS;
  let termsLoaded = false;
  let hadFailure = false;

  if (termsResult.status === "fulfilled") {
    const parsed = parseLiveTerms(termsResult.value);
    if (parsed) {
      terms = parsed;
      termsLoaded = true;
    } else {
      hadFailure = true;
    }
  } else {
    hadFailure = true;
  }

  let sequenceValues: ReturnType<typeof extractSequenceValues> = {};
  if (canReadSequences) {
    if (seqResult.status === "fulfilled" && seqResult.value !== null) {
      sequenceValues = extractSequenceValues(seqResult.value);
    } else if (seqResult.status === "rejected") {
      hadFailure = true;
    }
  }

  let defaultBanksSummary = DEFAULT_TUTORIAL_LIVE_VALUES.defaultBanksSummary;
  if (canReadBanks) {
    if (banksResult.status === "fulfilled" && banksResult.value !== null) {
      const summary = summarizeDefaultBanks(banksResult.value);
      if (summary) defaultBanksSummary = summary;
    } else if (banksResult.status === "rejected") {
      hadFailure = true;
    }
  }

  const source: TutorialLiveValuesSource = termsLoaded
    ? hadFailure
      ? "partial"
      : "live"
    : "unavailable";

  return {
    ...DEFAULT_TUTORIAL_LIVE_VALUES,
    ...sessionSummaries,
    ...sequenceValues,
    terms,
    defaultBanksSummary,
    source,
  };
}

function buildTokenMap(values: TutorialLiveValues): Record<string, string> {
  const { terms } = values;
  return {
    base_space_rental_amount: formatAriary(terms.base_space_rental_amount),
    included_guest_count: String(terms.included_guest_count),
    excess_guest_amount: formatAriary(terms.excess_guest_amount),
    bare_deposit_amount: formatAriary(terms.bare_deposit_amount),
    logistics_deposit_amount: formatAriary(terms.logistics_deposit_amount),
    contract_validity_days: String(terms.contract_validity_days),
    night_option_1_amount: formatAriary(terms.night_option_1_amount),
    night_option_2_amount: formatAriary(terms.night_option_2_amount),
    night_security_amount: formatAriary(terms.night_security_amount),
    caution_amount: formatAriary(terms.caution_amount),
    bare_rental_composition_count: String(terms.bare_rental_composition.length),
    bare_rental_composition_summary: formatBareRentalComposition(terms.bare_rental_composition),
    titan_deposit_percent: `${values.titanDepositPercent}%`,
    titan_prefix: values.titanPrefix,
    hahitantsoa_prefix: values.hahitantsoaPrefix,
    titan_invoice_example: values.titanInvoiceExample,
    hahitantsoa_invoice_example: values.hahitantsoaInvoiceExample,
    default_banks_summary: values.defaultBanksSummary,
    user_roles_summary: values.userRolesSummary,
    user_report_categories_summary: values.userReportCategoriesSummary,
  };
}

export function resolveTutorialText(
  text: string,
  values: TutorialLiveValues = DEFAULT_TUTORIAL_LIVE_VALUES,
): string {
  if (!text.includes("{{")) return text;
  const tokens = buildTokenMap(values);
  return text.replace(/\{\{([a-z0-9_]+)\}\}/g, (match, key: string) =>
    Object.prototype.hasOwnProperty.call(tokens, key) ? tokens[key] : match,
  );
}

function resolveExercise(
  exercise: TutorialExerciseData,
  values: TutorialLiveValues,
): TutorialExerciseData {
  return {
    ...exercise,
    question: resolveTutorialText(exercise.question, values),
    choices: exercise.choices.map((choice) => ({
      ...choice,
      label: resolveTutorialText(choice.label, values),
      explanation: resolveTutorialText(choice.explanation, values),
    })),
  };
}

function resolveStep(step: TutorialStep, values: TutorialLiveValues): TutorialStep {
  return {
    ...step,
    title: resolveTutorialText(step.title, values),
    body: resolveTutorialText(step.body, values),
    whyExplanation: step.whyExplanation
      ? resolveTutorialText(step.whyExplanation, values)
      : undefined,
    exercise: step.exercise ? resolveExercise(step.exercise, values) : undefined,
  };
}

export function resolveTutorialDefinition(
  tutorial: TutorialDefinition,
  values: TutorialLiveValues = DEFAULT_TUTORIAL_LIVE_VALUES,
): TutorialDefinition {
  return {
    ...tutorial,
    title: resolveTutorialText(tutorial.title, values),
    shortDescription: resolveTutorialText(tutorial.shortDescription, values),
    steps: tutorial.steps.map((step) => resolveStep(step, values)),
  };
}
