import { useCallback, useEffect, useRef, useState } from "react";
import type { ErrorInfo } from "react";
import { formatHash, isAppScope, parseHash, type AppRoute, type AppScope } from "./app-routes";
import { useAuth } from "./AuthContext";
import LoginPanel from "./LoginPanel";
import AppShell from "./prototype/AppShell";
import DashboardPage from "./prototype/DashboardPage";
import PlanningPage from "./prototype/PlanningPage";

import NotificationsPage from "./prototype/NotificationsPage";
import ImportExcelPage from "./prototype/ImportExcelPage";
import HahitantsoaPage from "./prototype/HahitantsoaPage";
import TitanPage from "./prototype/TitanPage";
import CommercialOpsPage from "./prototype/CommercialOpsPage";
import CustomersPage from "./prototype/CustomersPage";
import CashboxPage from "./prototype/CashboxPage";
import CautionPage from "./prototype/CautionPage";
import ReservationNewPage from "./prototype/ReservationNewPage";
import ReservationDetailPage from "./prototype/ReservationDetailPage";
import HahitantsoaEventDraftDetailPage from "./prototype/HahitantsoaEventDraftDetailPage";
import CustomerDetailPage from "./prototype/CustomerDetailPage";
import PackageBuilderPage from "./prototype/PackageBuilderPage";
import AuditPage from "./prototype/AuditPage";
import ReportsPage from "./prototype/ReportsPage";
import HelpPage from "./prototype/HelpPage";
import UserManualPage from "./prototype/UserManualPage";
import { TutorialProvider } from "./tutorial";
import ServicesPage from "./prototype/ServicesPage";
import BlacklistPage from "./prototype/BlacklistPage";
import InventoryPage from "./prototype/InventoryPage";
import InventoryManagementPage from "./prototype/InventoryManagementPage";
import InventoryItemPage from "./prototype/InventoryItemPage";
import StockMovementsPage from "./prototype/StockMovementsPage";
import StockPreparationPage from "./prototype/StockPreparationPage";
import LogisticsDispatchPage from "./prototype/LogisticsDispatchPage";
import LogisticsReturnsPage from "./prototype/LogisticsReturnsPage";
import BreakageLossPage from "./prototype/BreakageLossPage";
import ReservationsPage from "./prototype/ReservationsPage";
import VenuesPage from "./prototype/VenuesPage";
import AdminPage from "./prototype/AdminPage";
import DocumentsPage from "./prototype/DocumentsPage";
import AgendaVisitorsPage from "./prototype/AgendaVisitorsPage";
import DesiredDatesPage from "./prototype/DesiredDatesPage";
import ProcurementPage from "./prototype/ProcurementPage";
import ProfilePage from "./prototype/ProfilePage";
import HRPage from "./prototype/HRPage";
import HRPayrollPage from "./prototype/HRPayrollPage";
import MobileTabletPage from "./prototype/MobileTabletPage";
import BankSettingsPage from "./prototype/BankSettingsPage";
import HahitantsoaCommercialTermsPage from "./prototype/HahitantsoaCommercialTermsPage";
import { RouteNotFoundPage } from "./prototype/RouteNotFoundPage";
import { createBugReport } from "./api";
import { capabilitiesForUser, reportCategoriesForUser } from "./capabilities";
import ErrorBoundary from "./ErrorBoundary";

export type { AppScope } from "./app-routes";

type ReturnContext = { from: AppScope; param?: string };

function returnContextFromHistoryState(value: unknown): ReturnContext | null {
  if (typeof value !== "object" || value === null || !("erpReturnContext" in value)) return null;
  const context = value.erpReturnContext;
  if (typeof context !== "object" || context === null || !("from" in context) || !isAppScope(context.from)) return null;
  return {
    from: context.from,
    ...("param" in context && typeof context.param === "string" ? { param: context.param } : {}),
  };
}

function App() {
  const { state, isSubmitting, isOnline, refreshSession, logout } = useAuth();
  const [route, setRoute] = useState<AppRoute>(() => parseHash(window.location.hash));
  const [returnContext, setReturnContext] = useState<ReturnContext | null>(() =>
    returnContextFromHistoryState(window.history.state),
  );
  const routeContentRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!window.location.hash) {
      window.history.replaceState(null, "", formatHash("dashboard"));
    }
  }, []);

  useEffect(() => {
    function syncRouteFromLocation() {
      setRoute(parseHash(window.location.hash));
      setReturnContext(returnContextFromHistoryState(window.history.state));
    }
    window.addEventListener("hashchange", syncRouteFromLocation);
    window.addEventListener("popstate", syncRouteFromLocation);
    return () => {
      window.removeEventListener("hashchange", syncRouteFromLocation);
      window.removeEventListener("popstate", syncRouteFromLocation);
    };
  }, []);

  const authenticatedLoginRoute = state.status === "authenticated" && route.kind === "known" && route.scope === "login";
  useEffect(() => {
    if (authenticatedLoginRoute) {
      const dashboardRoute: AppRoute = { kind: "known", scope: "dashboard" };
      window.history.replaceState(null, "", formatHash("dashboard"));
      setRoute(dashboardRoute);
      setReturnContext(null);
    }
  }, [authenticatedLoginRoute]);

  const effectiveRoute: AppRoute = authenticatedLoginRoute ? { kind: "known", scope: "dashboard" } : route;
  const activeScope = effectiveRoute.kind === "known" ? effectiveRoute.scope : "dashboard";
  const activeParam = effectiveRoute.kind === "known" ? effectiveRoute.param : undefined;
  const capabilities = state.status === "authenticated" ? capabilitiesForUser(state.user) : undefined;
  const reportFrontendError = (error: unknown, info: ErrorInfo) => {
    const message = error instanceof Error ? error.message : "Erreur d’affichage inattendue";
    void createBugReport({
      title: "Erreur d’affichage frontend",
      description: message,
      severity: "high",
      page_url: window.location.href,
      user_agent: navigator.userAgent,
      error_message: info.componentStack || undefined,
      correlation_id: crypto.randomUUID(),
    }).catch(() => undefined);
  };
  const routeFocusKey = effectiveRoute.kind === "known"
    ? `${effectiveRoute.scope}/${effectiveRoute.param ?? ""}`
    : effectiveRoute.requestedHash;
  const [routeHeader, setRouteHeader] = useState<{ key: string; title: string; breadcrumbLabel?: string } | null>(null);
  const activeRouteHeader = routeHeader && routeHeader.key === routeFocusKey
    ? { title: routeHeader.title, breadcrumbLabel: routeHeader.breadcrumbLabel }
    : null;
  const handleResolveRouteHeader = useCallback(
    (header: { title: string; breadcrumbLabel?: string } | null) => {
      if (!header) {
        setRouteHeader((prev) => (prev && prev.key === routeFocusKey ? null : prev));
        return;
      }
      setRouteHeader((prev) =>
        prev &&
        prev.key === routeFocusKey &&
        prev.title === header.title &&
        prev.breadcrumbLabel === header.breadcrumbLabel
          ? prev
          : { key: routeFocusKey, title: header.title, breadcrumbLabel: header.breadcrumbLabel },
      );
    },
    [routeFocusKey],
  );

  useEffect(() => {
    if (state.status === "authenticated") routeContentRef.current?.focus({ preventScroll: true });
  }, [routeFocusKey, state.status]);

  const navigate = (scope: AppScope, param?: string) => {
    const nextReturnContext =
      (scope === "customer" || scope === "reservation-detail" || scope === "inventory-item") && effectiveRoute.kind === "known"
        ? { from: effectiveRoute.scope, ...(effectiveRoute.param ? { param: effectiveRoute.param } : {}) }
        : null;
    window.history.pushState(
      nextReturnContext ? { erpReturnContext: nextReturnContext } : null,
      "",
      formatHash(scope, param),
    );
    setRoute({ kind: "known", scope, ...(param ? { param } : {}) });
    setReturnContext(nextReturnContext);
  };

  const navigateBack = () => {
    if (returnContext) {
      window.history.back();
    } else {
      navigate("dashboard");
    }
  };

  if (state.status === "loading") {
    return (
      <main className="min-h-screen bg-slate-100 flex items-center justify-center p-6" role="status" aria-live="polite">
        <p className="rounded-xl bg-white px-6 py-4 shadow">Vérification de la session…</p>
      </main>
    );
  }

  if (state.status === "error") {
    return (
      <main className="min-h-screen bg-slate-100 flex items-center justify-center p-6">
        <section className="w-full max-w-lg rounded-2xl bg-white p-6 shadow-xl" role="alert">
          <h1 className="text-xl font-semibold text-slate-900">Session indisponible</h1>
          <p className="mt-2 text-slate-600">{state.error}</p>
          <button
            className="mt-5 rounded-lg bg-slate-900 px-4 py-3 font-semibold text-white"
            type="button"
            onClick={() => void refreshSession().catch(() => undefined)}
          >
            Réessayer
          </button>
        </section>
      </main>
    );
  }

  if (state.status === "unauthenticated") {
    return <LoginPanel />;
  }

  if (effectiveRoute.kind === "not-found") {
    return (
      <main
        ref={routeContentRef}
        tabIndex={-1}
        className="min-h-screen bg-slate-50 outline-none dark:bg-slate-900"
      >
        <RouteNotFoundPage requestedHash={effectiveRoute.requestedHash} onNavigateHome={() => navigate("dashboard")} />
      </main>
    );
  }

  const userReportCategories = state.status === "authenticated" ? reportCategoriesForUser(state.user) : [];
  const isOwnerManager = state.status === "authenticated" && state.user.roles.includes("owner_manager");
  const isStaff = state.status === "authenticated" && state.user.is_staff;
  const canAccessCommercialTerms = isOwnerManager || isStaff;
  const canAccessBankSettings = (capabilities?.canSensitiveWrite ?? false) || (capabilities?.canManageFinance ?? false);
  const canViewReports = userReportCategories.length > 0 || (capabilities?.canSensitiveWrite ?? false) || isStaff;

  const deniedRoute = effectiveRoute.kind === "known" && (
    (effectiveRoute.scope === "admin" && capabilities && !capabilities.canManageIdentity) ||
    (effectiveRoute.scope === "audit" && capabilities && !capabilities.canViewAudit) ||
    (effectiveRoute.scope === "reservation-new" && capabilities && !capabilities.canSensitiveWrite) ||
    (effectiveRoute.scope === "bank-settings" && capabilities && !canAccessBankSettings) ||
    (effectiveRoute.scope === "hahitantsoa-settings" && capabilities && !canAccessCommercialTerms)
  );

  const renderKnownRoute = (scope: AppScope) => {
    switch (scope) {
      case "dashboard": return <DashboardPage onNavigate={navigate} canSensitiveWrite={capabilities?.canSensitiveWrite ?? false} />;
      case "planning": return <PlanningPage onNavigate={navigate} />;
      case "hahitantsoa": return <HahitantsoaPage onNavigate={navigate} canSensitiveWrite={capabilities?.canSensitiveWrite ?? false} canSuperAdminDelete={capabilities?.canSuperAdminDelete ?? false} />;
      case "titan": return <TitanPage onNavigate={navigate} canSensitiveWrite={capabilities?.canSensitiveWrite ?? false} canSuperAdminDelete={capabilities?.canSuperAdminDelete ?? false} />;
      case "commercial-ops": return <CommercialOpsPage onNavigate={navigate} />;
      case "customers": return <CustomersPage currentUserId={state.user.id} onNavigate={navigate} canSensitiveWrite={capabilities?.canSensitiveWrite ?? false} canSuperAdminDelete={capabilities?.canSuperAdminDelete ?? false} />;
      case "cashbox": return <CashboxPage onNavigate={navigate} />;
      case "caution": return <CautionPage onNavigate={navigate} param={activeParam} />;
      case "help": return <HelpPage onNavigate={navigate} canManageSupport={capabilities?.canManageIdentity ?? false} />;
      case "user-manual": return <UserManualPage onNavigate={navigate} />;
      case "reservation-new": return <ReservationNewPage currentUserId={state.user.id} onNavigate={navigate} param={activeParam} />;
      case "reservation-detail":
        return activeParam?.startsWith("hahitantsoa:") ? (
          <HahitantsoaEventDraftDetailPage
            key={activeParam}
            onNavigate={navigate}
            param={activeParam.slice("hahitantsoa:".length)}
            onBack={navigateBack}
            onResolveRouteHeader={handleResolveRouteHeader}
          />
        ) : (
          <ReservationDetailPage
            key={activeParam}
            onNavigate={navigate}
            param={activeParam?.startsWith("titan:") ? activeParam.slice("titan:".length) : activeParam}
            onBack={navigateBack}
            returnContext={returnContext}
            domain="Titan"
            onResolveRouteHeader={handleResolveRouteHeader}
          />
        );
      case "reservations": return <ReservationsPage onNavigate={navigate} canSensitiveWrite={capabilities?.canSensitiveWrite ?? false} canSuperAdminDelete={capabilities?.canSuperAdminDelete ?? false} />;
      case "customer": return <CustomerDetailPage onNavigate={navigate} param={activeParam} onBack={navigateBack} returnContext={returnContext} canSensitiveWrite={capabilities?.canSensitiveWrite ?? false} canSuperAdminDelete={capabilities?.canSuperAdminDelete ?? false} onResolveRouteHeader={handleResolveRouteHeader} />;
      case "packages": return <PackageBuilderPage />;
      case "services": return <ServicesPage />;
      case "blacklist-intervenants":
        return capabilities?.canSensitiveWrite ? (
          <BlacklistPage />
        ) : (
          <div className="p-8 text-center max-w-lg mx-auto mt-12 bg-white dark:bg-slate-800 rounded-2xl shadow-sm border border-slate-200 dark:border-slate-700">
            <div className="w-12 h-12 mx-auto rounded-full bg-rose-100 dark:bg-rose-900/50 flex items-center justify-center text-rose-600 mb-4 text-xl">
              <i className="fa-solid fa-lock"></i>
            </div>
            <h2 className="text-lg font-bold text-slate-900 dark:text-white mb-2">Accès restreint</h2>
            <p className="text-sm text-slate-600 dark:text-slate-400 mb-6">
              La gestion de la liste noire des intervenants est réservée aux utilisateurs disposant des permissions sensibles.
            </p>
            <button onClick={() => navigate("dashboard")} className="px-4 py-2 bg-slate-900 text-white rounded-xl text-sm font-semibold hover:bg-slate-800">
              Retour au tableau de bord
            </button>
          </div>
        );
      case "inventory": return <InventoryPage onNavigate={navigate} canSensitiveWrite={capabilities?.canSensitiveWrite ?? false} />;
      case "inventory-management": return <InventoryManagementPage onNavigate={navigate} />;
      case "inventory-item": return <InventoryItemPage onNavigate={navigate} param={activeParam} onBack={navigateBack} returnContext={returnContext} />;
      case "stock-movements": return <StockMovementsPage onNavigate={navigate} />;
      case "stock-preparation": return <StockPreparationPage onNavigate={navigate} />;
      case "logistics-dispatch": return <LogisticsDispatchPage onNavigate={navigate} />;
      case "logistics-returns": return <LogisticsReturnsPage onNavigate={navigate} param={activeParam} />;
      case "breakage-loss": return <BreakageLossPage onNavigate={navigate} param={activeParam} />;
      case "audit": return <AuditPage onNavigate={navigate} />;
      case "reports":
        return canViewReports ? (
          <ReportsPage onNavigate={navigate} />
        ) : (
          <div className="p-8 text-center max-w-lg mx-auto mt-12 bg-white dark:bg-slate-800 rounded-2xl shadow-sm border border-slate-200 dark:border-slate-700">
            <div className="w-12 h-12 mx-auto rounded-full bg-rose-100 dark:bg-rose-900/50 flex items-center justify-center text-rose-600 mb-4 text-xl">
              <i className="fa-solid fa-lock"></i>
            </div>
            <h2 className="text-lg font-bold text-slate-900 dark:text-white mb-2">Accès restreint</h2>
            <p className="text-sm text-slate-600 dark:text-slate-400 mb-6">
              L'accès aux rapports financiers et journaux de gestion est réservé aux utilisateurs habilités.
            </p>
            <button onClick={() => navigate("dashboard")} className="px-4 py-2 bg-slate-900 text-white rounded-xl text-sm font-semibold hover:bg-slate-800">
              Retour au tableau de bord
            </button>
          </div>
        );
      case "venues": return <VenuesPage />;
      case "admin": return <AdminPage onNavigate={navigate} />;
      case "documents": return <DocumentsPage onNavigate={navigate} param={activeParam} />;
      case "agenda-visitors": return <AgendaVisitorsPage onNavigate={navigate} />;
      case "desired-dates": return <DesiredDatesPage onNavigate={navigate} canSensitiveWrite={capabilities?.canSensitiveWrite ?? false} currentUserId={state.user.id} />;
      case "profile": return <ProfilePage user={state.user} />;
      case "login": return <DashboardPage onNavigate={navigate} />;
      case "notifications": return <NotificationsPage onNavigate={navigate} param={activeParam} />;
      case "import-excel": return <ImportExcelPage onNavigate={navigate} />;
      case "hr": return <HRPage onNavigate={navigate} user={state.user} />;
      case "hr-payroll": return <HRPayrollPage onNavigate={navigate} user={state.user} />;
      case "purchasing":
      case "procurement": return <ProcurementPage onNavigate={navigate} />;
      case "mobile-tablet": return <MobileTabletPage onNavigate={navigate} />;
      case "bank-settings": return <BankSettingsPage />;
      case "hahitantsoa-settings": return <HahitantsoaCommercialTermsPage canEdit={canAccessCommercialTerms} />;
    }
  };

  return (
    <TutorialProvider user={state.user} activeScope={activeScope} onNavigate={navigate}>
      <AppShell
        key={state.user.id}
        activeScope={activeScope}
        activeParam={activeParam}
        routeHeaderOverride={activeRouteHeader}
        onNavigate={navigate}
        returnContext={returnContext}
        user={state.user}
        capabilities={capabilities}
        isOnline={isOnline}
        isLoggingOut={isSubmitting}
        sessionError={state.error}
        onLogout={logout}
      >
        <section ref={routeContentRef} tabIndex={-1} className="min-w-0 outline-none" data-testid="route-content">
          <ErrorBoundary onError={reportFrontendError}>
            {deniedRoute ? (
              <section className="mx-auto max-w-2xl rounded-2xl border border-amber-200 bg-amber-50 p-6 text-amber-950 shadow-sm" role="alert">
                <h1 className="text-xl font-bold">Accès non autorisé</h1>
                <p className="mt-2">Votre session ne dispose pas de la capacité nécessaire pour ouvrir cette page.</p>
                <button
                  type="button"
                  className="mt-4 rounded-lg bg-slate-900 px-4 py-3 font-semibold text-white"
                  onClick={() => navigate("dashboard")}
                >
                  Retour au tableau de bord
                </button>
              </section>
            ) : renderKnownRoute(effectiveRoute.scope)}
          </ErrorBoundary>
        </section>
      </AppShell>
    </TutorialProvider>
  );
}

export default App;
