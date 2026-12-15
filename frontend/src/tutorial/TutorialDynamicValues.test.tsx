import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import type { SessionUser } from "../api";
import type { BankProfile, NumberingSequence } from "../types";
import HelpPage from "../prototype/HelpPage";
import UserManualPage from "../prototype/UserManualPage";
import { DATA_CHANGED_EVENT } from "../liveDataEvents";
import {
  RAW_TUTORIAL_CATALOG,
  TUTORIAL_CATALOG,
  getTutorialById,
} from "./catalog";
import {
  DEFAULT_TUTORIAL_LIVE_VALUES,
  formatAriary,
  loadTutorialLiveValues,
  resolveTutorialDefinition,
  type TutorialLiveValues,
} from "./liveValues";
import { clearAllTutorialStorage } from "./progress";
import { TutorialCenter } from "./TutorialCenter";
import { useTutorial } from "./TutorialContext";
import { TutorialProvider } from "./TutorialProvider";

vi.mock("../api", async () => {
  const actual = await vi.importActual<typeof import("../api")>("../api");
  return {
    ...actual,
    getHahitantsoaCommercialTerms: vi.fn(),
    getNumberingSequences: vi.fn(),
    getBankProfiles: vi.fn(),
    getBugReports: vi.fn().mockResolvedValue([]),
  };
});

const mockedGetTerms = vi.mocked(api.getHahitantsoaCommercialTerms);
const mockedGetSequences = vi.mocked(api.getNumberingSequences);
const mockedGetBankProfiles = vi.mocked(api.getBankProfiles);

const CUSTOM_LIVE_TERMS = {
  base_space_rental_amount: "7200000.00",
  included_guest_count: 300,
  excess_guest_amount: "6500.00",
  bare_deposit_amount: "1250000.00",
  logistics_deposit_amount: "1800000.00",
  contract_validity_days: 21,
  night_option_1_amount: "350000.00",
  night_option_2_amount: "600000.00",
  night_security_amount: "175000.00",
  caution_amount: "650000.00",
  bare_rental_composition: [
    { label: "Grande Salle", quantity: 1 },
    { label: "Estrade principale", quantity: 2 },
    { label: "Chaises pliables", quantity: 12 },
  ],
  updated_at: "2026-12-01T10:00:00Z",
};

const CUSTOM_SEQUENCES: NumberingSequence[] = [
  {
    id: "seq-1",
    brand: "titan",
    sequence_type: "proforma",
    year: new Date().getFullYear(),
    prefix: "TT-",
    next_number: 42,
    padding: 3,
    suffix_template: "-PF",
    preview_next: "TT-042/2026-PF",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  },
  {
    id: "seq-2",
    brand: "titan",
    sequence_type: "invoice",
    year: new Date().getFullYear(),
    prefix: "TT-",
    next_number: 19,
    padding: 3,
    suffix_template: "-FA",
    preview_next: "TT-019/2026-FA",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  },
  {
    id: "seq-3",
    brand: "hahitantsoa",
    sequence_type: "proforma",
    year: new Date().getFullYear(),
    prefix: "HH-",
    next_number: 10,
    padding: 3,
    suffix_template: "-PF",
    preview_next: "HH-010/2026-PF",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  },
  {
    id: "seq-4",
    brand: "hahitantsoa",
    sequence_type: "invoice",
    year: new Date().getFullYear(),
    prefix: "HH-",
    next_number: 5,
    padding: 3,
    suffix_template: "-FA",
    preview_next: "HH-005/2026-FA",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  },
];

const CUSTOM_BANKS: BankProfile[] = [
  {
    id: "bank-10",
    account_id: "acc-10",
    business_scope: "titan",
    account_code: "TIT-01",
    bank_name: "BFV-SG Titan",
    branch: "Analakely",
    account_holder: "Titan",
    account_number: "0001",
    rib: "RIB-0001",
    iban: "",
    swift_bic: "",
    is_default_for_documents: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  },
  {
    id: "bank-11",
    account_id: "acc-11",
    business_scope: "hahitantsoa",
    account_code: "HAH-01",
    bank_name: "BNI Hahitantsoa",
    branch: "Analakely",
    account_holder: "Hahitantsoa",
    account_number: "0002",
    rib: "RIB-0002",
    iban: "",
    swift_bic: "",
    is_default_for_documents: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  },
];

function TutorialStarter({ tutorialId, stepIndex = 0 }: { tutorialId: string; stepIndex?: number }) {
  const { startTutorial, currentStep, liveValues, lifecycleState, missingTargetMessage } =
    useTutorial();
  return (
    <div>
      <button type="button" onClick={() => startTutorial(tutorialId, stepIndex)}>
        Lancer {tutorialId}
      </button>
      <div data-testid="live-source">{liveValues.source}</div>
      <div data-testid="lifecycle-state">{lifecycleState}</div>
      <div data-testid="missing-target">{missingTargetMessage ?? ""}</div>
      <div data-testid="step-body">{currentStep?.body ?? ""}</div>
    </div>
  );
}

describe("Tutorial dynamic live values & updated rules", () => {
  beforeEach(() => {
    clearAllTutorialStorage();
    vi.clearAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it("leaves zero unresolved {{...}} tokens across all 28 modules with default or custom values", () => {
    const customValues: TutorialLiveValues = {
      ...DEFAULT_TUTORIAL_LIVE_VALUES,
      source: "live",
      terms: CUSTOM_LIVE_TERMS,
      titanPrefix: "TT-",
      hahitantsoaPrefix: "HH-",
      titanInvoiceExample: "TT-019/2026-FA",
      hahitantsoaInvoiceExample: "HH-005/2026-FA",
      defaultBanksSummary: "Titan : BFV-SG Titan ; Hahitantsoa : BNI Hahitantsoa",
      userRolesSummary: "Commercial, Comptable",
      userReportCategoriesSummary: "Ventes & Facturation, Paiements",
    };

    const assertNoUnresolved = (catalog: readonly ReturnType<typeof resolveTutorialDefinition>[]) => {
      for (const mod of catalog) {
        expect(mod.title).not.toMatch(/\{\{/);
        expect(mod.shortDescription).not.toMatch(/\{\{/);
        for (const step of mod.steps) {
          expect(step.title).not.toMatch(/\{\{/);
          expect(step.body).not.toMatch(/\{\{/);
          if (step.whyExplanation) {
            expect(step.whyExplanation).not.toMatch(/\{\{/);
          }
          if (step.exercise) {
            expect(step.exercise.question).not.toMatch(/\{\{/);
            for (const c of step.exercise.choices) {
              expect(c.label).not.toMatch(/\{\{/);
              expect(c.explanation).not.toMatch(/\{\{/);
            }
          }
        }
      }
    };

    assertNoUnresolved(TUTORIAL_CATALOG);
    assertNoUnresolved(RAW_TUTORIAL_CATALOG.map((m) => resolveTutorialDefinition(m, customValues)));
  });

  it("gates backend API calls by capabilities so restricted roles never trigger 403 endpoints", async () => {
    mockedGetTerms.mockResolvedValue(CUSTOM_LIVE_TERMS);
    mockedGetSequences.mockResolvedValue(CUSTOM_SEQUENCES);
    mockedGetBankProfiles.mockResolvedValue(CUSTOM_BANKS);

    // 1. Restricted user (Magasinier): only commercial-terms (IsAuthenticated), NEVER sequences or banks
    const warehouseUser: SessionUser = {
      id: "u-mag",
      username: "magasinier",
      display_name: "Magasinier",
      is_staff: false,
      roles: ["storekeeper"],
      capabilities: { canOperateLogistics: true },
    };
    const magValues = await loadTutorialLiveValues(warehouseUser);
    expect(magValues.source).toBe("live");
    expect(mockedGetTerms).toHaveBeenCalledTimes(1);
    expect(mockedGetSequences).not.toHaveBeenCalled();
    expect(mockedGetBankProfiles).not.toHaveBeenCalled();
    expect(magValues.terms.base_space_rental_amount).toBe("7200000.00");
    expect(magValues.userRolesSummary).toBe("Magasinier");

    vi.clearAllMocks();
    mockedGetTerms.mockResolvedValue(CUSTOM_LIVE_TERMS);
    mockedGetSequences.mockResolvedValue(CUSTOM_SEQUENCES);
    mockedGetBankProfiles.mockResolvedValue(CUSTOM_BANKS);

    // 2. Accountant (canManageFinance only): terms + bank profiles, NEVER numbering sequences
    const accountantUser: SessionUser = {
      id: "u-compta",
      username: "comptable",
      display_name: "Comptable",
      is_staff: false,
      roles: ["accountant"],
      capabilities: { canManageFinance: true },
      reportCategories: ["sales_billing", "payments"],
    };
    const comptaValues = await loadTutorialLiveValues(accountantUser);
    expect(comptaValues.source).toBe("live");
    expect(mockedGetTerms).toHaveBeenCalledTimes(1);
    expect(mockedGetBankProfiles).toHaveBeenCalledTimes(1);
    expect(mockedGetSequences).not.toHaveBeenCalled();
    expect(comptaValues.defaultBanksSummary).toContain("BFV-SG Titan");
    expect(comptaValues.userReportCategoriesSummary).toBe("Ventes & Facturation, Paiements");

    vi.clearAllMocks();
    mockedGetTerms.mockResolvedValue(CUSTOM_LIVE_TERMS);
    mockedGetSequences.mockResolvedValue(CUSTOM_SEQUENCES);
    mockedGetBankProfiles.mockResolvedValue(CUSTOM_BANKS);

    // 3. Commercial / Manager (canSensitiveWrite): loads all 3 read-only endpoints
    const managerUser: SessionUser = {
      id: "u-gerant",
      username: "gerant",
      display_name: "Gérant",
      is_staff: false,
      roles: ["owner_manager"],
      capabilities: { canSensitiveWrite: true, canManageFinance: true },
    };
    const managerValues = await loadTutorialLiveValues(managerUser);
    expect(managerValues.source).toBe("live");
    expect(mockedGetTerms).toHaveBeenCalledTimes(1);
    expect(mockedGetSequences).toHaveBeenCalledTimes(1);
    expect(mockedGetBankProfiles).toHaveBeenCalledTimes(1);
    expect(managerValues.titanPrefix).toBe("TT-");
    expect(managerValues.hahitantsoaPrefix).toBe("HH-");
    expect(managerValues.titanInvoiceExample).toBe("TT-019/2026-FA");
    expect(managerValues.hahitantsoaInvoiceExample).toBe("HH-005/2026-FA");
  });

  it("propagates live backend commercial terms into TutorialProvider steps and UserManualPage", async () => {
    mockedGetTerms.mockResolvedValue(CUSTOM_LIVE_TERMS);
    mockedGetSequences.mockResolvedValue(CUSTOM_SEQUENCES);
    mockedGetBankProfiles.mockResolvedValue(CUSTOM_BANKS);

    const commercialUser: SessionUser = {
      id: "u-comm",
      username: "commercial",
      display_name: "Commercial",
      is_staff: false,
      roles: ["reservation_sensitive_operator"],
      capabilities: { canSensitiveWrite: true },
    };

    render(
      <TutorialProvider user={commercialUser} activeScope="hahitantsoa-settings">
        <TutorialStarter tutorialId="SETTINGS" stepIndex={1} />
        <UserManualPage onNavigate={vi.fn()} />
      </TutorialProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("live-source")).toHaveTextContent("live");
    });

    // Launch SETTINGS step 2 (barèmes contractuels)
    fireEvent.click(screen.getByRole("button", { name: /Lancer SETTINGS/i }));
    const stepBody = screen.getByTestId("step-body");
    expect(stepBody).toHaveTextContent(formatAriary("7200000.00"));
    expect(stepBody).toHaveTextContent("300 convives");
    expect(stepBody).toHaveTextContent(formatAriary("175000.00"));
    expect(stepBody).toHaveTextContent("21 jours");
    expect(stepBody).toHaveTextContent("3 éléments");
    expect(stepBody).toHaveTextContent("Grande Salle, 2 Estrade principale, 12 Chaises pliables");

    // Check UserManualPage section 3 renders live amounts, Option Nuit 2 rule, and live composition
    fireEvent.click(screen.getByRole("button", { name: /3\. Réservations Hahitantsoa/i }));
    expect(screen.getByText(/Paramètres synchronisés en direct/i)).toBeInTheDocument();
    const manualArticle = screen.getByRole("article");
    expect(within(manualArticle).getByText(/7 200 000 Ar/)).toBeInTheDocument();
    expect(within(manualArticle).getByText(/300 convives/)).toBeInTheDocument();
    expect(within(manualArticle).getByText(/175 000 Ar/)).toBeInTheDocument();
    expect(within(manualArticle).getByText(/Option Nuit 2 uniquement/i)).toBeInTheDocument();
    expect(within(manualArticle).getByText(/Grande Salle/)).toBeInTheDocument();
    expect(within(manualArticle).getByText(/2 Estrade principale/)).toBeInTheDocument();
    expect(within(manualArticle).getByText(/12 Chaises pliables/)).toBeInTheDocument();
  });

  it("refreshes live values automatically when DATA_CHANGED_EVENT fires", async () => {
    mockedGetTerms
      .mockResolvedValueOnce(CUSTOM_LIVE_TERMS)
      .mockResolvedValueOnce(CUSTOM_LIVE_TERMS)
      .mockResolvedValueOnce({
        ...CUSTOM_LIVE_TERMS,
        base_space_rental_amount: "8100000.00",
        contract_validity_days: 30,
      });

    const user: SessionUser = {
      id: "u-refresh",
      username: "refresh",
      display_name: "Refresh",
      is_staff: false,
      roles: ["reservation_sensitive_operator"],
      capabilities: {},
    };

    render(
      <TutorialProvider user={user} activeScope="dashboard">
        <TutorialStarter tutorialId="CONTRACT" stepIndex={1} />
      </TutorialProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("live-source")).toHaveTextContent("live");
    });

    fireEvent.click(screen.getByRole("button", { name: /Lancer CONTRACT/i }));
    await waitFor(() => {
      expect(mockedGetTerms).toHaveBeenCalledTimes(2);
    });
    expect(screen.getByTestId("step-body")).toHaveTextContent("21 jours");

    window.dispatchEvent(new Event(DATA_CHANGED_EVENT));

    await waitFor(() => {
      expect(screen.getByTestId("step-body")).toHaveTextContent("30 jours");
    });
    expect(mockedGetTerms).toHaveBeenCalledTimes(3);
  });

  it("updates live values without resetting target state or restarting DOM polling", async () => {
    mockedGetTerms
      .mockResolvedValueOnce(CUSTOM_LIVE_TERMS)
      .mockResolvedValueOnce(CUSTOM_LIVE_TERMS)
      .mockResolvedValueOnce({
        ...CUSTOM_LIVE_TERMS,
        base_space_rental_amount: "7900000.00",
      });
    mockedGetSequences.mockResolvedValue(CUSTOM_SEQUENCES);
    mockedGetBankProfiles.mockResolvedValue(CUSTOM_BANKS);

    const user: SessionUser = {
      id: "u-stable-target",
      username: "stable",
      display_name: "Stable",
      is_staff: false,
      roles: ["reservation_sensitive_operator"],
      capabilities: { canSensitiveWrite: true },
    };

    // Active scope is "dashboard" while SETTINGS step 2 targets route "hahitantsoa-settings"
    render(
      <TutorialProvider user={user} activeScope="dashboard">
        <TutorialStarter tutorialId="SETTINGS" stepIndex={1} />
      </TutorialProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("live-source")).toHaveTextContent("live");
    });

    fireEvent.click(screen.getByRole("button", { name: /Lancer SETTINGS/i }));
    await waitFor(() => {
      expect(mockedGetTerms).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId("lifecycle-state")).toHaveTextContent("showing");
    });
    expect(screen.getByTestId("missing-target")).toHaveTextContent("Conditions Hahitantsoa");

    // Dispatch DATA_CHANGED_EVENT while tutorial is open: text updates, lifecycle stays "showing"
    window.dispatchEvent(new Event(DATA_CHANGED_EVENT));
    await waitFor(() => {
      expect(screen.getByTestId("step-body")).toHaveTextContent("7 900 000 Ar");
    });
    expect(mockedGetTerms).toHaveBeenCalledTimes(3);
    expect(screen.getByTestId("lifecycle-state")).toHaveTextContent("showing");
    expect(screen.getByTestId("missing-target")).toHaveTextContent("Conditions Hahitantsoa");
  });

  it("falls back safely to canonical defaults and reports unavailable source if API fails", async () => {
    mockedGetTerms.mockRejectedValue(new Error("Network offline"));

    const user: SessionUser = {
      id: "u-offline",
      username: "offline",
      display_name: "Offline",
      is_staff: false,
      roles: [],
      capabilities: {},
    };

    render(
      <TutorialProvider user={user} activeScope="help">
        <TutorialCenter />
      </TutorialProvider>,
    );

    await waitFor(() => {
      expect(
        screen.getByText(/Valeurs de référence affichées/i),
      ).toBeInTheDocument();
    });

    const contract = getTutorialById("CONTRACT");
    expect(contract?.steps[1].body).toContain("15 jours");
    expect(contract?.steps[3].body).toContain("1 000 000 Ar");
    expect(contract?.steps[3].body).toContain("1 500 000 Ar");
    expect(contract?.steps[3].body).toContain("25%");
  });

  it("renders a single unique data-tutorial='help-tutorial-center' in HelpPage", () => {
    mockedGetTerms.mockResolvedValue(CUSTOM_LIVE_TERMS);
    const user: SessionUser = {
      id: "u-help",
      username: "help",
      display_name: "Help",
      is_staff: false,
      roles: [],
      capabilities: {},
    };

    const { container } = render(
      <TutorialProvider user={user} activeScope="help">
        <HelpPage onNavigate={vi.fn()} />
      </TutorialProvider>,
    );

    expect(container.querySelectorAll('[data-tutorial="help-tutorial-center"]')).toHaveLength(1);
  });

  it("reflects updated business facts in evolved tutorial modules", () => {
    expect(getTutorialById("STOCK")?.steps[3].body).toContain("« OK »");
    expect(getTutorialById("STOCK")?.steps[3].body).toContain("« Bas »");
    expect(getTutorialById("STOCK")?.steps[3].body).toContain("« Rupture »");
    expect(getTutorialById("STOCK")?.steps[3].body).toContain("« Inactif »");
    expect(getTutorialById("PAYMENT")?.steps[0].body).toContain(
      "Écart entre facturation et encaissements",
    );
    expect(getTutorialById("REPORT")?.steps[2].body).toContain("Facturier des Ventes");
    expect(getTutorialById("ADMIN")?.steps[1].body).toContain("is_staff");
    expect(getTutorialById("ADMIN")?.steps[1].body).toContain("identity_admin");
    expect(getTutorialById("PREP")?.steps[2].body).toContain("Bon de préparation indisponible");
    expect(getTutorialById("HAH-NEW")?.steps[2].body).toContain("15h30");
    expect(getTutorialById("HAH-NEW")?.steps[2].body).toContain("uniquement pour l'Option 2");
  });
});
