import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { SessionUser } from "../api";
import type { AppScope } from "../app-routes";
import { capabilitiesForUser, type FrontendCapabilities } from "../capabilities";
import { DATA_CHANGED_EVENT } from "../liveDataEvents";
import { getRawTutorialById } from "./catalog";
import {
  buildUserSessionSummaries,
  DEFAULT_TUTORIAL_LIVE_VALUES,
  loadTutorialLiveValues,
  resolveTutorialDefinition,
  type TutorialLiveValues,
} from "./liveValues";
import {
  clearUserTutorialProgress,
  dismissInvitation as saveDismissInvitation,
  loadUserTutorialProgress,
  isTutorialStorageUnavailable,
  updateModuleProgress,
} from "./progress";
import { TutorialContext } from "./TutorialContext";
import { TutorialPanel } from "./TutorialPanel";
import type {
  ModuleProgressRecord,
  TutorialContextValue,
  TutorialDefinition,
  TutorialLifecycleState,
  TutorialStep,
  UserTutorialStorage,
} from "./types";
import "./tutorial.css";

interface TutorialProviderProps {
  user?: SessionUser | null;
  activeScope?: AppScope;
  onNavigate?: (scope: any, param?: string) => void;
  children: React.ReactNode;
}

export function TutorialProvider({
  user,
  activeScope,
  onNavigate,
  children,
}: TutorialProviderProps) {
  const userId = user?.id !== undefined && user?.id !== null ? String(user.id) : "";

  // Capabilities are provided by the session; absent capabilities fail closed.
  const canAccessTutorial = useCallback((id: string) => {
    if (!user) return false;
    const caps = capabilitiesForUser(user);

    if (id === "REPORT") {
      return (
        caps.canSensitiveWrite ||
        caps.canManageFinance ||
        Boolean(user.is_staff) ||
        Boolean(user.reportCategories && user.reportCategories.length > 0)
      );
    }

    if (id === "ADMIN") {
      return caps.canManageIdentity || Boolean(user.is_staff);
    }

    if (id === "SETTINGS") {
      return (
        caps.canSensitiveWrite ||
        caps.canManageFinance ||
        caps.canManageIdentity ||
        Boolean(user.is_staff)
      );
    }

    const required: Record<string, (keyof FrontendCapabilities)[]> = {
      HR: ["canViewPayroll", "canEditPayroll", "canActivatePayroll"],
      PAYMENT: ["canManageFinance", "canSensitiveWrite"],
      CASH: ["canOperateCashbox", "canSuperviseCashbox"],
      PREP: ["canOperateLogistics", "canOverrideLogistics"],
      DELIVERY: ["canOperateLogistics", "canOverrideLogistics"],
      RETURN: ["canOperateLogistics", "canOverrideLogistics"],
      SETS: ["canManageInventory"],
      IMPORT: ["canManageInventory"],
      BUY: ["canManageFinance"],
      "HAH-NEW": ["canSensitiveWrite"],
      "TIT-NEW": ["canSensitiveWrite"],
      AMEND: ["canSensitiveWrite"],
      CLOSE: ["canSensitiveWrite"],
    };
    const capabilityKeys = required[id];
    if (!capabilityKeys) return true;
    return capabilityKeys.some((cap) => caps[cap] === true);
  }, [user]);

  const [progress, setProgress] = useState<UserTutorialStorage>(() =>
    loadUserTutorialProgress(userId),
  );

  const [lifecycleState, setLifecycleState] =
    useState<TutorialLifecycleState>("idle");
  const [activeTutorialId, setActiveTutorialId] = useState<string | null>(null);
  const [currentStepIndex, setCurrentStepIndex] = useState<number>(0);
  const [targetElement, setTargetElement] = useState<HTMLElement | null>(null);
  const [isTargetSearching, setIsTargetSearching] = useState<boolean>(false);
  const [missingTargetMessage, setMissingTargetMessage] = useState<string | null>(
    null,
  );

  const [sessionDismissedInvitation, setSessionDismissedInvitation] = useState<boolean>(false);
  const [liveValues, setLiveValues] = useState<TutorialLiveValues>(() => ({
    ...DEFAULT_TUTORIAL_LIVE_VALUES,
    ...buildUserSessionSummaries(user),
  }));
  const [liveValuesRefreshNonce, setLiveValuesRefreshNonce] = useState<number>(0);

  const refreshLiveValues = useCallback(() => {
    setLiveValuesRefreshNonce((n) => n + 1);
  }, []);

  // Refresh live values when navigating into Help or User Manual so recently edited settings appear immediately.
  const prevScopeRef = useRef<AppScope | undefined>(activeScope);
  useEffect(() => {
    const prevScope = prevScopeRef.current;
    prevScopeRef.current = activeScope;
    if (
      user &&
      prevScope !== activeScope &&
      (activeScope === "help" || activeScope === "user-manual")
    ) {
      setLiveValuesRefreshNonce((n) => n + 1);
    }
  }, [user, activeScope]);

  // Load live backend values (GET-only, capability-gated) for dynamic tutorial & manual content.
  useEffect(() => {
    const summaries = buildUserSessionSummaries(user);
    if (!user) {
      setLiveValues({
        ...DEFAULT_TUTORIAL_LIVE_VALUES,
        ...summaries,
        source: "default",
      });
      return;
    }

    setLiveValues((prev) => ({
      ...prev,
      ...summaries,
    }));

    const controller = new AbortController();
    void loadTutorialLiveValues(user, controller.signal).then((loaded) => {
      if (!controller.signal.aborted) {
        setLiveValues(loaded);
      }
    });

    return () => {
      controller.abort();
    };
  }, [user, liveValuesRefreshNonce]);

  // Reload progress when user identity changes
  useEffect(() => {
    setProgress(loadUserTutorialProgress(userId));
    setActiveTutorialId(null);
    setCurrentStepIndex(0);
    setLifecycleState("idle");
    setTargetElement(null);
    setSessionDismissedInvitation(false);
  }, [userId]);

  const activeTutorial: TutorialDefinition | null = useMemo(() => {
    if (!activeTutorialId) return null;
    const raw = getRawTutorialById(activeTutorialId);
    return raw ? resolveTutorialDefinition(raw, liveValues) : null;
  }, [activeTutorialId, liveValues]);

  const currentStep: TutorialStep | null =
    activeTutorial && activeTutorial.steps[currentStepIndex]
      ? activeTutorial.steps[currentStepIndex]
      : null;

  const isOpen = Boolean(activeTutorial && lifecycleState !== "idle" && lifecycleState !== "paused");

  useEffect(() => {
    if (!user) return;
    const handleDataChanged = () => {
      if (isOpen || activeScope === "help" || activeScope === "user-manual") {
        setLiveValuesRefreshNonce((n) => n + 1);
      }
    };
    window.addEventListener(DATA_CHANGED_EVENT, handleDataChanged);
    return () => {
      window.removeEventListener(DATA_CHANGED_EVENT, handleDataChanged);
    };
  }, [user, isOpen, activeScope]);

  useEffect(() => {
    if (activeTutorialId && !canAccessTutorial(activeTutorialId)) {
      setActiveTutorialId(null);
      setLifecycleState("idle");
    }
  }, [activeTutorialId, canAccessTutorial]);

  // Highlight management
  const previousTargetRef = useRef<HTMLElement | null>(null);

  const clearHighlight = useCallback(() => {
    if (previousTargetRef.current) {
      previousTargetRef.current.classList.remove(
        "erp-tutorial-highlight",
        "erp-tutorial-highlight--titan",
        "erp-tutorial-highlight--hahitantsoa",
      );
      previousTargetRef.current = null;
    }
    setTargetElement(null);
  }, []);

  const applyHighlight = useCallback(
    (el: HTMLElement, scope: TutorialDefinition["scope"]) => {
      clearHighlight();
      el.classList.add("erp-tutorial-highlight");
      if (scope === "titan") {
        el.classList.add("erp-tutorial-highlight--titan");
      } else if (scope === "hahitantsoa") {
        el.classList.add("erp-tutorial-highlight--hahitantsoa");
      }
      previousTargetRef.current = el;
      setTargetElement(el);
    },
    [clearHighlight],
  );

  const activeTutorialScope = activeTutorial?.scope;
  const currentStepId = currentStep?.id;
  const currentStepTarget = currentStep?.target;
  const currentStepRoute = currentStep?.route;
  const currentStepMissingTarget = currentStep?.missingTarget;

  // Search and bind DOM target element for current step.
  // Depend only on primitive identity/targeting metadata so liveValues refreshes never restart polling.
  useEffect(() => {
    if (!isOpen || !currentStepId || !activeTutorialId || !activeTutorialScope) {
      clearHighlight();
      return;
    }

    setMissingTargetMessage(null);

    // If step has no DOM target (e.g. exercise or conceptual step), no highlight needed
    if (!currentStepTarget) {
      clearHighlight();
      setLifecycleState("showing");
      return;
    }

    if (currentStepRoute && activeScope !== currentStepRoute) {
      clearHighlight();
      setIsTargetSearching(false);
      const labels: Partial<Record<AppScope, string>> = {
        dashboard: "Tableau de bord", help: "Aide", customers: "Clients", customer: "Fiche client",
        planning: "Planning", reservations: "Réservations", "reservation-new": "Nouvelle réservation",
        "reservation-detail": "Détail de réservation", hahitantsoa: "Hahitantsoa", titan: "Titan",
        "commercial-ops": "Opérations commerciales", documents: "Documents", cashbox: "Caisse",
        inventory: "Inventaire", "inventory-management": "Gestion de l’inventaire", packages: "Ensembles",
        "stock-preparation": "Préparation", "logistics-dispatch": "Expéditions",
        "logistics-returns": "Retours", "breakage-loss": "Casse et perte",
        "bank-settings": "Paramètres bancaires", "hahitantsoa-settings": "Conditions Hahitantsoa",
        "agenda-visitors": "Agenda visiteurs", "desired-dates": "Dates souhaitées",
        "blacklist-intervenants": "Intervenants bloqués", "import-excel": "Import Excel",
        "hr-payroll": "RH et paie", hr: "RH", purchasing: "Achats", procurement: "Achats",
        services: "Services", venues: "Espaces", admin: "Administration", reports: "Rapports",
        notifications: "Notifications", profile: "Profil", "user-manual": "Manuel utilisateur",
      };
      setMissingTargetMessage(`Pour voir cet élément, ouvrez « ${labels[currentStepRoute] ?? currentStepRoute} » depuis le menu. Votre page actuelle reste ouverte.`);
      setLifecycleState("showing");
      return;
    }
    const targetKey = currentStepTarget;
    setIsTargetSearching(true);
    setLifecycleState("waiting-target");

    let isCancelled = false;
    let timeoutId: ReturnType<typeof setTimeout> | null = null;
    let attempts = 0;
    const maxAttempts = 20; // 20 * 200ms = 4 seconds timeout

    const checkTarget = () => {
      if (isCancelled) return;

      const el = document.querySelector<HTMLElement>(
        `[data-tutorial="${targetKey}"]`,
      );

      if (el && document.querySelectorAll(`[data-tutorial="${targetKey}"]`).length === 1 && (el.offsetWidth > 0 || el.offsetHeight > 0 || el.getClientRects().length > 0)) {
        setIsTargetSearching(false);
        applyHighlight(el, activeTutorialScope);
        setLifecycleState("showing");
        return;
      }

      attempts += 1;
      if (attempts >= maxAttempts) {
        setIsTargetSearching(false);
        clearHighlight();
        setLifecycleState("showing");
        if (currentStepMissingTarget === "pause") {
          setMissingTargetMessage("Cet élément est indisponible. Fermez le guide et réessayez lorsque la page est prête.");
        } else {
          setMissingTargetMessage(
            "Cet élément n'est pas affiché sur l'écran actuel (droits ou vue différente). Lisez l'explication et poursuivez.",
          );
        }
      } else {
        timeoutId = setTimeout(checkTarget, 200);
      }
    };

    checkTarget();

    return () => {
      isCancelled = true;
      if (timeoutId !== null) {
        clearTimeout(timeoutId);
      }
    };
  }, [
    isOpen,
    activeTutorialId,
    activeTutorialScope,
    currentStepId,
    currentStepTarget,
    currentStepRoute,
    currentStepMissingTarget,
    activeScope,
    applyHighlight,
    clearHighlight,
  ]);

  // Clean highlight on unmount
  useEffect(() => {
    return () => {
      clearHighlight();
    };
  }, [clearHighlight]);

  // Actions
  const startTutorial = useCallback(
    (tutorialId: string, fromStepIndex = 0) => {
      const tut = getRawTutorialById(tutorialId);
      if (!tut || !canAccessTutorial(tutorialId)) return;

      setActiveTutorialId(tutorialId);
      const safeIndex =
        fromStepIndex >= 0 && fromStepIndex < tut.steps.length
          ? fromStepIndex
          : 0;
      setCurrentStepIndex(safeIndex);
      setLifecycleState("navigating");
      refreshLiveValues();

      // Check if first step requires route navigation
      const firstStep = tut.steps[safeIndex];
      // Navigation remains under the user's control so in-progress forms are not abandoned.

      const updated = updateModuleProgress(
        userId,
        tutorialId,
        tut.version,
        firstStep?.id || "step-0",
        safeIndex,
        "in_progress",
      );
      setProgress(updated);
    },
    [userId, canAccessTutorial, refreshLiveValues],
  );

  const nextStep = useCallback(() => {
    if (!activeTutorial) return;

    const nextIndex = currentStepIndex + 1;
    if (nextIndex < activeTutorial.steps.length) {
      const nextStepDef = activeTutorial.steps[nextIndex];
      setCurrentStepIndex(nextIndex);
      setLifecycleState("navigating");



      const updated = updateModuleProgress(
        userId,
        activeTutorial.id,
        activeTutorial.version,
        nextStepDef.id,
        nextIndex,
        "in_progress",
      );
      setProgress(updated);
    } else {
      // Completed last step
      const updated = updateModuleProgress(
        userId,
        activeTutorial.id,
        activeTutorial.version,
        currentStep?.id || "complete",
        currentStepIndex,
        "viewed",
      );
      setProgress(updated);
      clearHighlight();
      setActiveTutorialId(null);
      setCurrentStepIndex(0);
      setLifecycleState("completed");
    }
  }, [
    activeTutorial,
    currentStepIndex,
    currentStep,
    userId,
    onNavigate,
    activeScope,
    clearHighlight,
  ]);

  const previousStep = useCallback(() => {
    if (!activeTutorial || currentStepIndex <= 0) return;

    const prevIndex = currentStepIndex - 1;
    const prevStepDef = activeTutorial.steps[prevIndex];
    setCurrentStepIndex(prevIndex);
    setLifecycleState("navigating");



    const updated = updateModuleProgress(
      userId,
      activeTutorial.id,
      activeTutorial.version,
      prevStepDef.id,
      prevIndex,
      "in_progress",
    );
    setProgress(updated);
  }, [activeTutorial, currentStepIndex, userId, onNavigate, activeScope]);

  const closeTutorial = useCallback(() => {
    clearHighlight();
    setActiveTutorialId(null);
    setCurrentStepIndex(0);
    setLifecycleState("idle");
  }, [clearHighlight]);

  const pauseTutorial = useCallback(() => {
    clearHighlight();
    setLifecycleState("paused");
  }, [clearHighlight]);

  const resumeTutorial = useCallback(() => {
    if (activeTutorial) {
      setLifecycleState("waiting-target");
    }
  }, [activeTutorial]);

  const dismissInvitationAction = useCallback(
    (neverAgain = false) => {
      setSessionDismissedInvitation(true);
      if (neverAgain) {
        const updated = saveDismissInvitation(userId, true);
        setProgress(updated);
      }
    },
    [userId],
  );

  const getModuleProgress = useCallback(
    (tutorialId: string): ModuleProgressRecord | undefined => {
      return progress.modules[tutorialId];
    },
    [progress],
  );

  const resetAllProgress = useCallback(() => {
    clearUserTutorialProgress(userId);
    setSessionDismissedInvitation(false);
    setProgress(loadUserTutorialProgress(userId));
    closeTutorial();
  }, [userId, closeTutorial]);

  const isInvitationVisible = Boolean(
    user &&
      !sessionDismissedInvitation &&
      !progress.neverShowInvitation &&
      !isOpen,
  );

  const contextValue: TutorialContextValue = {
    lifecycleState,
    canAccessTutorial,
    storageUnavailable: Boolean(userId && isTutorialStorageUnavailable(userId)),
    liveValues,
    refreshLiveValues,
    isOpen,
    activeTutorial,
    currentStepIndex,
    currentStep,
    isInvitationVisible,
    targetElement,
    isTargetSearching,
    missingTargetMessage,
    startTutorial,
    nextStep,
    previousStep,
    closeTutorial,
    pauseTutorial,
    resumeTutorial,
    dismissInvitation: dismissInvitationAction,
    getModuleProgress,
    resetAllProgress,
  };

  return (
    <TutorialContext.Provider value={contextValue}>
      {children}
      {(() => {
        const panel = <TutorialPanel key={`${activeTutorialId ?? "closed"}:${currentStepIndex}`} />;
        const slot = document.getElementById("tutorial-panel-slot");
        return slot ? createPortal(panel, slot) : panel;
      })()}
    </TutorialContext.Provider>
  );
}
