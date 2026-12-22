import { useLiveRefresh, useLiveDataStale } from "../useLiveRefresh";
import { DATA_CHANGED_EVENT } from "../liveDataEvents";
import React from "react";
import type { AppScope } from "../App";
import { getNotifications, type SessionUser } from "../api";
import BrandIdentity, { type BrandScope } from "./BrandIdentity";
import { useTutorial, getTutorialsForScope } from "../tutorial";
import SecuritySessionsModal from "./SecuritySessionsModal";

import { type FrontendCapabilities, reportCategoriesForUser } from "../capabilities";

interface AppShellProps {
  activeScope: AppScope;
  activeParam?: string;
  routeHeaderOverride?: { title: string; breadcrumbLabel?: string } | null;
  onNavigate: (scope: any, param?: string) => void;
  returnContext?: { from: string; param?: string } | null;
  user?: SessionUser;
  capabilities?: FrontendCapabilities;
  isOnline?: boolean;
  isLoggingOut?: boolean;
  sessionError?: string | null;
  onLogout?: () => Promise<void>;
  children: React.ReactNode;
}

type StaticAppScope = Exclude<AppScope, "reservation-new" | "reservation-detail">;

const brandScopeByAppScope = {
  dashboard: "ergon",
  planning: "ergon",
  customers: "ergon",
  hahitantsoa: "hahitantsoa",
  titan: "titan",
  "commercial-ops": "ergon",
  cashbox: "ergon",
  caution: "titan",
  audit: "ergon",
  reports: "ergon",
  help: "ergon",
  "user-manual": "ergon",
  reservations: "ergon",
  customer: "ergon",
  login: "ergon",
  packages: "hahitantsoa",
  services: "hahitantsoa",
  "blacklist-intervenants": "hahitantsoa",
  inventory: "titan",
  "inventory-management": "titan",
  "inventory-item": "titan",
  "stock-movements": "titan",
  "stock-preparation": "titan",
  "logistics-dispatch": "titan",
  "logistics-returns": "titan",
  "breakage-loss": "titan",
  venues: "hahitantsoa",
  "agenda-visitors": "hahitantsoa",
  "desired-dates": "ergon",
  "import-excel": "titan",
  documents: "ergon",
  "hr-payroll": "ergon",
  hr: "ergon",
  purchasing: "ergon",
  procurement: "ergon",
  notifications: "ergon",
  admin: "ergon",
  "mobile-tablet": "ergon",
  profile: "ergon",
  "bank-settings": "ergon",
  "hahitantsoa-settings": "hahitantsoa",
} satisfies Record<StaticAppScope, BrandScope>;

export function resolveBrandScope(activeScope: AppScope, activeParam?: string): BrandScope {
  if (activeScope === "reservation-detail") {
    if (activeParam?.startsWith("titan:")) return "titan";
    if (activeParam?.startsWith("hahitantsoa:")) return "hahitantsoa";
    if (activeParam?.startsWith("LOC-")) return "titan";
    if (activeParam?.startsWith("RES-")) return "hahitantsoa";
    return "ergon";
  }

  if (activeScope === "reservation-new") {
    if (
      activeParam === "titan" ||
      activeParam?.startsWith("catalog-prep|") ||
      activeParam?.startsWith("prospect-proforma-t")
    ) return "titan";
    if (activeParam === "hahitantsoa" || activeParam?.startsWith("prospect-proforma-h")) {
      return "hahitantsoa";
    }
    return "ergon";
  }

  return brandScopeByAppScope[activeScope];
}

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default function AppShell({
  activeScope,
  activeParam,
  routeHeaderOverride = null,
  onNavigate,
  returnContext,
  user,
  capabilities,
  isOnline = true,
  isLoggingOut = false,
  sessionError = null,
  onLogout,
  children,
}: AppShellProps) {
  const activeBrand = resolveBrandScope(activeScope, activeParam);
  const { isInvitationVisible, dismissInvitation, startTutorial, canAccessTutorial } = useTutorial();
  const [showGuides, setShowGuides] = React.useState(false);
  const [showSecuritySessionsModal, setShowSecuritySessionsModal] = React.useState(false);
  const matchingGuides = getTutorialsForScope(activeScope).filter((item) => canAccessTutorial(item.id));
  const hasAuthenticatedUser = Boolean(user);
  const canManageIdentity = capabilities?.canManageIdentity ?? !hasAuthenticatedUser;
  const canViewAudit = capabilities?.canViewAudit ?? !hasAuthenticatedUser;
  const canSensitiveWrite = capabilities?.canSensitiveWrite ?? !hasAuthenticatedUser;
  const userReportCategories = user ? reportCategoriesForUser(user) : [];
  const canViewReports = userReportCategories.length > 0 || canSensitiveWrite || Boolean(user?.is_staff);
  const scopeHeading: Record<string, string> = {
    dashboard: "Tableau de bord",
    planning: "Planning",
    customers: "Clients & Prospects",
    "desired-dates": "Dates souhaitées",
    hahitantsoa: "Hahitantsoa",
    titan: "Titan",
    reservations: "Toutes les réservations",
    "commercial-ops": "Opérations Commerciales",
    cashbox: "Caisse",
    caution: "Caution",
    audit: "Audit & Sécurité",
    reports: "Reporting",
    help: "Aide & Onboarding",
    "user-manual": "Manuel utilisateur",
    "reservation-new": "Nouvelle réservation",
    profile: "Profil utilisateur",
    "bank-settings": "Paramètres bancaires",
    "hahitantsoa-settings": "Conditions commerciales",
    hr: "Ressources humaines",
    "hr-payroll": "Paie & Congés",
  };

  const [darkMode, setDarkMode] = React.useState(() => {
    const saved = localStorage.getItem("theme");
    if (saved) return saved === "dark";
    if (typeof window !== 'undefined' && window.matchMedia) {
      return window.matchMedia("(prefers-color-scheme: dark)").matches;
    }
    return false;
  });

  const [isUserMenuOpen, setIsUserMenuOpen] = React.useState(false);
  const [isMobileMenuOpen, setIsMobileMenuOpen] = React.useState(false);
  const [unreadNotificationsCount, setUnreadNotificationsCount] = React.useState(0);

  const liveDataStale = useLiveDataStale();
  React.useEffect(() => { setUnreadNotificationsCount(0); }, [user?.id]);
  useLiveRefresh(async (signal) => {
    const items = await getNotifications(true, signal);
    if (!signal.aborted) setUnreadNotificationsCount(items.filter((n) => !n.is_read).length);
  }, `${user?.id ?? ""}:${activeScope}`, hasAuthenticatedUser);

  const userMenuRef = React.useRef<HTMLDivElement>(null);
  const userMenuButtonRef = React.useRef<HTMLButtonElement>(null);
  const displayName = user?.display_name || user?.username || "Utilisateur";
  const roleLabel = user?.roles.length ? user.roles.join(" · ") : "Utilisateur";
  const initials = displayName
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase())
    .join("") || "U";

  React.useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (userMenuRef.current && !userMenuRef.current.contains(event.target as Node)) {
        setIsUserMenuOpen(false);
      }
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setIsUserMenuOpen(false);
        userMenuButtonRef.current?.focus();
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, []);

  React.useEffect(() => {
    if (darkMode) {
      document.documentElement.classList.add("dark", "theme-dark");
      localStorage.setItem("theme", "dark");
    } else {
      document.documentElement.classList.remove("dark", "theme-dark");
      localStorage.setItem("theme", "light");
    }
  }, [darkMode]);

  let pageTitle = scopeHeading[activeScope] || "Tableau de bord";
  let breadcrumbs: Array<{label: string, scope: string, param: string | undefined}> = [
    { label: "Tableau de bord", scope: "dashboard", param: undefined }
  ];

  if (
    [
      "inventory-management", "inventory-item", "stock-movements", "stock-preparation",
      "logistics-dispatch", "logistics-returns", "breakage-loss", "blacklist-intervenants"
    ].includes(activeScope)
  ) {
    breadcrumbs = [
      { label: "Inventaire & Logistique", scope: "inventory-management", param: undefined }
    ];
    
    if (activeScope === "inventory-management") {
      pageTitle = "Inventaire";
      breadcrumbs.push({ label: "Inventaire", scope: "inventory-management", param: undefined });
    } else if (activeScope === "inventory-item") {
      pageTitle = "Fiche article";
      if (returnContext?.from === 'inventory') {
        breadcrumbs = [
          { label: "Offres", scope: "inventory", param: undefined },
          { label: "Catalogue", scope: "inventory", param: undefined },
          { label: "Fiche article", scope: "inventory-item", param: activeParam }
        ];
      } else {
        breadcrumbs.push({ label: "Fiche article", scope: "inventory-item", param: activeParam });
      }
    } else if (activeScope === "stock-movements") {
      pageTitle = "Mouvements de stock";
      breadcrumbs.push({ label: "Mouvements", scope: "stock-movements", param: undefined });
    } else if (activeScope === "stock-preparation") {
      pageTitle = "Préparation";
      breadcrumbs.push({ label: "Préparation", scope: "stock-preparation", param: undefined });
    } else if (activeScope === "logistics-dispatch") {
      pageTitle = "Sortie & Livraison";
      breadcrumbs.push({ label: "Sortie / Livraison", scope: "logistics-dispatch", param: undefined });
    } else if (activeScope === "logistics-returns") {
      pageTitle = "Retour & Restitution";
      breadcrumbs.push({ label: "Retour / Restit.", scope: "logistics-returns", param: undefined });
    } else if (activeScope === "breakage-loss") {
      pageTitle = "Casse & Perte";
      breadcrumbs.push({ label: "Casse & Perte", scope: "breakage-loss", param: undefined });
    } else if (activeScope === "blacklist-intervenants") {
      pageTitle = "Liste noire";
      breadcrumbs.push({ label: "Liste noire", scope: "blacklist-intervenants", param: undefined });
    }
  } else if (
    [
      "inventory", "packages", "services", "venues"
    ].includes(activeScope)
  ) {
    breadcrumbs = [
      { label: "Offres", scope: "inventory", param: undefined }
    ];

    if (activeScope === "inventory") {
      pageTitle = "Catalogue";
      breadcrumbs.push({ label: "Catalogue", scope: "inventory", param: undefined });
    } else if (activeScope === "packages") {
      pageTitle = "Sets";
      breadcrumbs.push({ label: "Sets", scope: "packages", param: undefined });
    } else if (activeScope === "services") {
      pageTitle = "Services";
      breadcrumbs.push({ label: "Services", scope: "services", param: undefined });
    } else if (activeScope === "venues") {
      pageTitle = "Locaux & Dépôts";
      breadcrumbs.push({ label: "Locaux & Dépôts", scope: "venues", param: undefined });
    }
  } else if (activeScope === "customer") {
    const fallbackClientLabel =
      activeParam && !UUID_PATTERN.test(activeParam) ? activeParam : "Chargement du client…";
    const clientName = routeHeaderOverride?.breadcrumbLabel || routeHeaderOverride?.title || fallbackClientLabel;
    pageTitle = "Fiche client";
    breadcrumbs = [
      { label: "Clients & Prospects", scope: "customers", param: undefined },
      { label: clientName, scope: "customer", param: activeParam }
    ];
  } else if (activeScope === "customers") {
    pageTitle = "Clients & Prospects";
    breadcrumbs = [
      { label: "Clients & Prospects", scope: "customers", param: undefined }
    ];
  } else if (activeScope === "reservations") {
    pageTitle = "Toutes les réservations";
    breadcrumbs = [
      { label: "Réservations", scope: "reservations", param: undefined },
      { label: "Toutes les réservations", scope: "reservations", param: undefined }
    ];
  } else if (activeScope === "reservation-new") {
    pageTitle = "Nouvelle Réservation";
    breadcrumbs = [];
    if (activeParam && (activeParam.startsWith('CUST-') || activeParam.startsWith('PROS-'))) {
      breadcrumbs.push({ label: "Clients & Prospects", scope: "customers", param: undefined });
      breadcrumbs.push({ label: activeParam, scope: "customer", param: activeParam });
      breadcrumbs.push({ label: "Nouvelle réservation", scope: "reservation-new", param: activeParam });
    } else {
      breadcrumbs = [
        { label: "Réservations", scope: "reservations", param: undefined },
        { label: "Nouvelle Réservation", scope: "reservation-new", param: activeParam }
      ];
    }
  } else if (activeScope === "reservation-detail") {
    const brand = resolveBrandScope(activeScope, activeParam);
    const isTitan = brand === "titan" || (!activeParam?.startsWith("hahitantsoa:") && !activeParam?.startsWith("RES-") && !activeParam?.startsWith("HE-"));
    const parentLabel = isTitan ? "Titan" : "Hahitantsoa";
    const parentScope = isTitan ? "titan" : "hahitantsoa";
    const cleanRef = activeParam
      ? activeParam.startsWith("titan:")
        ? activeParam.slice("titan:".length)
        : activeParam.startsWith("hahitantsoa:")
          ? activeParam.slice("hahitantsoa:".length)
          : activeParam
      : "";
    const fallbackTitle = cleanRef && !UUID_PATTERN.test(cleanRef)
      ? cleanRef
      : `Dossier ${parentLabel} en cours de chargement…`;
    pageTitle = routeHeaderOverride?.title || fallbackTitle;
    breadcrumbs = [
      { label: "Réservations", scope: parentScope, param: undefined },
      { label: parentLabel, scope: parentScope, param: undefined },
      { label: routeHeaderOverride?.breadcrumbLabel || pageTitle, scope: "reservation-detail", param: activeParam }
    ];
  } else if (activeScope === "help") {
    pageTitle = "Aide & Onboarding";
    breadcrumbs = [
      { label: "Pilotage", scope: "dashboard", param: undefined },
      { label: "Aide & Onboarding", scope: "help", param: undefined }
    ];
  } else if (activeScope !== "dashboard") {
    pageTitle = scopeHeading[activeScope] || "Page";
    if (pageTitle === "Page") {
      pageTitle = activeScope.charAt(0).toUpperCase() + activeScope.slice(1);
    }
    breadcrumbs.push({ label: pageTitle, scope: activeScope, param: activeParam });
  }

  return (
    <div className="flex h-screen overflow-y-hidden app-frame bg-slate-50 text-slate-800 font-sans">
      {/* Mobile Sidebar Overlay */}
      {isMobileMenuOpen && (
        <div 
          className="fixed inset-0 bg-slate-900/50 z-40 md:hidden"
          onClick={() => setIsMobileMenuOpen(false)}
        ></div>
      )}

      {/* Sidebar */}
      <aside className={`fixed inset-y-0 left-0 z-50 w-72 bg-slate-900 text-slate-300 flex flex-col flex-shrink-0 overflow-y-auto transform transition-transform duration-200 ease-in-out md:relative md:translate-x-0 ${isMobileMenuOpen ? 'translate-x-0' : '-translate-x-full'}`}>
        <div data-tutorial="sidebar-brand-switch" className="p-5 flex items-center gap-3 border-b border-slate-800">
          <BrandIdentity brand="ergon" compact className="sidebar-brand" />
          <div>
            <h1 className="text-white font-extrabold text-sm leading-tight tracking-wide">ERGON ERP</h1>
            <p className="text-xs text-slate-400">Hahitantsoa · Titan Rental <span className="text-[10px] bg-slate-800 px-1.5 py-0.5 rounded ml-1">v3.4</span></p>
          </div>
        </div>

        <nav className="flex-1 py-3 space-y-0.5">
          {/* ACCUEIL */}
          <div className="px-6 pt-3 pb-1 text-[10px] font-extrabold text-slate-400 uppercase tracking-widest">Accueil</div>
          <a href="#dashboard" onClick={(e) => { e.preventDefault(); onNavigate("dashboard"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "dashboard" ? "active" : ""}`}>
            <i className="fas fa-chart-pie w-5 text-center"></i><span>Tableau de bord</span>
          </a>

          {/* COMMERCIAL */}
          <div className="px-6 pt-3 pb-1 text-[10px] font-extrabold text-slate-400 uppercase tracking-widest">Commercial</div>
          <a href="#planning" onClick={(e) => { e.preventDefault(); onNavigate("planning"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "planning" ? "active" : ""}`}>
            <i className="fas fa-calendar-days w-5 text-center"></i><span>Planning</span>
          </a>
          <a href="#customers" onClick={(e) => { e.preventDefault(); onNavigate("customers"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "customers" ? "active" : ""}`}>
            <i className="fas fa-users w-5 text-center"></i><span>Clients & Prospects</span>
          </a>

          {/* RÉSERVATIONS */}
          <div className="px-6 pt-3 pb-1 text-[10px] font-extrabold text-slate-400 uppercase tracking-widest">Réservations</div>
          <a data-tutorial="sidebar-nav-reservations" href="#reservations" onClick={(e) => { e.preventDefault(); onNavigate("reservations"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "reservations" ? "active" : ""}`}>
            <i className="fas fa-list w-5 text-center"></i><span>Toutes les réservations</span>
          </a>
          <a href="#hahitantsoa" onClick={(e) => { e.preventDefault(); onNavigate("hahitantsoa"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "hahitantsoa" ? "active" : ""}`}>
            <i className="fas fa-building w-5 text-center"></i><span>Hahitantsoa</span>
            <span className="ml-auto bg-hah-900 text-hah-100 nav-badge">Événement</span>
          </a>
          <a href="#titan" onClick={(e) => { e.preventDefault(); onNavigate("titan"); setIsMobileMenuOpen(false); }} className={`sidebar-link titan flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "titan" ? "active" : ""}`}>
            <i className="fas fa-box w-5 text-center"></i><span>Titan</span>
            <span className="ml-auto bg-tit-900 text-tit-100 nav-badge">Matériel</span>
          </a>

          {/* OFFRES */}
          <div className="px-6 pt-3 pb-1 text-[10px] font-extrabold text-slate-400 uppercase tracking-widest">Offres</div>
          <a href="#inventory" onClick={(e) => { e.preventDefault(); onNavigate("inventory"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "inventory" ? "active" : ""}`}>
            <i className="fas fa-box-open w-5 text-center"></i><span>Catalogue</span>
          </a>
          <a href="#packages" onClick={(e) => { e.preventDefault(); onNavigate("packages"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "packages" ? "active" : ""}`}>
            <i className="fas fa-boxes-stacked w-5 text-center"></i><span>Sets</span>
          </a>
          <a href="#services" onClick={(e) => { e.preventDefault(); onNavigate("services"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "services" ? "active" : ""}`}>
            <i className="fas fa-concierge-bell w-5 text-center"></i><span>Services</span>
          </a>
          <a href="#venues" onClick={(e) => { e.preventDefault(); onNavigate("venues"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "venues" ? "active" : ""}`}>
            <i className="fas fa-map-location-dot w-5 text-center"></i><span>Locaux & Dépôts</span>
          </a>

          {/* INVENTAIRE & LOGISTIQUE */}
          <div className="px-6 pt-3 pb-1 text-[10px] font-extrabold text-slate-400 uppercase tracking-widest">Inventaire & Logistique</div>
          <a href="#inventory-management" onClick={(e) => { e.preventDefault(); onNavigate("inventory-management"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "inventory-management" ? "active" : ""}`}>
            <i className="fas fa-boxes w-5 text-center"></i><span>Inventaire</span>
          </a>
          <a href="#stock-movements" onClick={(e) => { e.preventDefault(); onNavigate("stock-movements"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "stock-movements" ? "active" : ""}`}>
            <i className="fas fa-exchange-alt w-5 text-center"></i><span>Mouvements</span>
          </a>
          <a href="#stock-preparation" onClick={(e) => { e.preventDefault(); onNavigate("stock-preparation"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "stock-preparation" ? "active" : ""}`}>
            <i className="fas fa-clipboard-list w-5 text-center"></i><span>Préparation</span>
          </a>
          <a href="#logistics-dispatch" onClick={(e) => { e.preventDefault(); onNavigate("logistics-dispatch"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "logistics-dispatch" ? "active" : ""}`}>
            <i className="fas fa-truck-loading w-5 text-center"></i><span>Sortie / Livraison</span>
          </a>
          <a href="#logistics-returns" onClick={(e) => { e.preventDefault(); onNavigate("logistics-returns"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "logistics-returns" ? "active" : ""}`}>
            <i className="fas fa-undo-alt w-5 text-center"></i><span>Retour / Restitution</span>
          </a>
          <a href="#breakage-loss" onClick={(e) => { e.preventDefault(); onNavigate("breakage-loss"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "breakage-loss" ? "active" : ""}`}>
            <i className="fas fa-heart-broken w-5 text-center"></i><span>Casse & Perte</span>
          </a>
          <a href="#blacklist-intervenants" onClick={(e) => { e.preventDefault(); onNavigate("blacklist-intervenants"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "blacklist-intervenants" ? "active" : ""}`}>
            <i className="fas fa-ban w-5 text-center"></i><span>Liste noire</span>
          </a>
          <a href="#import-excel" onClick={(e) => { e.preventDefault(); onNavigate("import-excel"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "import-excel" ? "active" : ""}`}>
            <i className="fas fa-file-excel w-5 text-center"></i><span>Import Excel</span>
          </a>

          {/* FINANCE & OPÉRATIONS */}
          <div className="px-6 pt-3 pb-1 text-[10px] font-extrabold text-slate-400 uppercase tracking-widest">Finance & Opérations</div>
          <a href="#commercial-ops" onClick={(e) => { e.preventDefault(); onNavigate("commercial-ops"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "commercial-ops" ? "active" : ""}`}>
            <i className="fas fa-file-invoice-dollar w-5 text-center"></i><span>Facturation & Paiements</span>
          </a>
          <a href="#documents" onClick={(e) => { e.preventDefault(); onNavigate("documents"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "documents" ? "active" : ""}`}>
            <i className="fas fa-file-alt w-5 text-center"></i><span>Documents & Modèles</span>
          </a>
          <a href="#cashbox" onClick={(e) => { e.preventDefault(); onNavigate("cashbox"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "cashbox" ? "active" : ""}`}>
            <i className="fas fa-cash-register w-5 text-center"></i><span>Caisse</span>
          </a>
          <a href="#bank-settings" onClick={(e) => { e.preventDefault(); onNavigate("bank-settings"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "bank-settings" ? "active" : ""}`}>
            <i className="fas fa-building-columns w-5 text-center"></i><span>Coordonnées bancaires</span>
          </a>
          <a href="#hahitantsoa-settings" onClick={(e) => { e.preventDefault(); onNavigate("hahitantsoa-settings"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "hahitantsoa-settings" ? "active" : ""}`}>
            <i className="fas fa-sliders w-5 text-center"></i><span>Tarifs Hahitantsoa</span>
          </a>
          <a href="#caution" onClick={(e) => { e.preventDefault(); onNavigate("caution"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "caution" ? "active" : ""}`}>
            <i className="fas fa-undo w-5 text-center"></i><span>Caution</span>
          </a>
          <a href="#hr-payroll" onClick={(e) => { e.preventDefault(); onNavigate("hr-payroll"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "hr-payroll" ? "active" : ""}`}>
            <i className="fas fa-user-tie w-5 text-center"></i><span>Personnel & Paie</span>
          </a>
          <a href="#purchasing" onClick={(e) => { e.preventDefault(); onNavigate("purchasing"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "purchasing" ? "active" : ""}`}>
            <i className="fas fa-shopping-cart w-5 text-center"></i><span>Achats & Fournisseurs</span>
          </a>

          {/* PILOTAGE */}
          <div className="px-6 pt-3 pb-1 text-[10px] font-extrabold text-slate-400 uppercase tracking-widest">Pilotage</div>
          <a href="#notifications" onClick={(e) => { e.preventDefault(); onNavigate("notifications"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "notifications" ? "active" : ""}`}>
            <i className="fas fa-bell w-5 text-center"></i><span>Notifications</span>
          </a>
          {canViewReports && (
            <a href="#reports" onClick={(e) => { e.preventDefault(); onNavigate("reports"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "reports" ? "active" : ""}`}>
              <i className="fas fa-chart-bar w-5 text-center"></i><span>Reporting</span>
            </a>
          )}
          {canManageIdentity && (
            <a href="#admin" onClick={(e) => { e.preventDefault(); onNavigate("admin"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "admin" ? "active" : ""}`}>
              <i className="fas fa-cogs w-5 text-center"></i><span>Administration</span>
            </a>
          )}
          {canViewAudit && (
            <a href="#audit" onClick={(e) => { e.preventDefault(); onNavigate("audit"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "audit" ? "active" : ""}`}>
              <i className="fas fa-shield-alt w-5 text-center"></i><span>Audit & Sécurité</span>
            </a>
          )}
          <a href="#help" onClick={(e) => { e.preventDefault(); onNavigate("help"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "help" ? "active" : ""}`}>
            <i className="fas fa-question-circle w-5 text-center"></i><span>Aide & Onboarding</span>
          </a>
          <a href="#user-manual" onClick={(e) => { e.preventDefault(); onNavigate("user-manual"); setIsMobileMenuOpen(false); }} className={`sidebar-link flex items-center gap-3 px-6 py-2.5 text-sm font-medium ${activeScope === "user-manual" ? "active" : ""}`}>
            <i className="fas fa-book-open w-5 text-center"></i><span>Manuel utilisateur</span>
          </a>
        </nav>

        <div className="p-4 border-t border-slate-800 mt-auto relative" ref={userMenuRef}>
          <button 
            ref={userMenuButtonRef}
            data-tutorial="header-user-menu"
            type="button"
            aria-label="Menu utilisateur"
            aria-haspopup="menu"
            aria-expanded={isUserMenuOpen}
            onClick={() => setIsUserMenuOpen(!isUserMenuOpen)}
            className="flex items-center gap-3 w-full text-left focus:outline-none focus:ring-2 focus:ring-hah-500 rounded p-1 hover:bg-slate-800 transition-colors"
          >
            <span
              role="img"
              aria-label={`Avatar ${displayName}`}
              className="w-9 h-9 rounded-full bg-teal-600 text-white flex items-center justify-center text-xs font-bold"
            >
              {initials}
            </span>
            <div className="flex-1 min-w-0">
              <p className="text-sm font-medium text-white truncate">{displayName}</p>
              <p className="text-xs text-slate-400 truncate">{roleLabel} · {isOnline ? "En ligne" : "Hors ligne"}</p>
            </div>
          </button>

          {isUserMenuOpen && (
            <div className="absolute bottom-full mb-2 left-4 right-4 bg-slate-800 border border-slate-700 rounded-lg shadow-xl py-1 z-50">
              <a href="#profile" onClick={(e) => { e.preventDefault(); setIsUserMenuOpen(false); onNavigate("profile"); }} className="block px-4 py-2 text-sm text-slate-300 hover:bg-slate-700 hover:text-white transition-colors">Profil utilisateur</a>
              <button
                type="button"
                onClick={() => {
                  setIsUserMenuOpen(false);
                  setShowSecuritySessionsModal(true);
                }}
                className="w-full px-4 py-2 text-left text-sm text-slate-300 hover:bg-slate-700 hover:text-white transition-colors flex items-center justify-between cursor-pointer"
              >
                <span className="flex items-center gap-2">
                  <i className="fa-solid fa-shield-halved text-xs text-indigo-400"></i>
                  Sécurité & Sessions
                </span>
                <span className="text-[10px] bg-slate-700 text-slate-300 px-1.5 py-0.5 rounded font-medium">Appareils</span>
              </button>
              <button type="button" disabled className="block w-full cursor-not-allowed px-4 py-2 text-left text-sm text-slate-500" title="Disponible dans un prochain lot">Préférences</button>
              <a href="#help" onClick={(e) => { e.preventDefault(); setIsUserMenuOpen(false); onNavigate("help"); }} className="block px-4 py-2 text-sm text-slate-300 hover:bg-slate-700 hover:text-white transition-colors">Aide / support</a>
              <div className="my-1 border-t border-slate-700"></div>
              <button
                type="button"
                disabled={isLoggingOut || !onLogout}
                onClick={() => {
                  setIsUserMenuOpen(false);
                  void onLogout?.().catch(() => userMenuButtonRef.current?.focus());
                }}
                className="block w-full px-4 py-2 text-left text-sm text-red-400 hover:bg-slate-700 hover:text-red-300 transition-colors disabled:cursor-wait disabled:opacity-60"
              >
                {isLoggingOut ? "Déconnexion…" : "Déconnexion"}
              </button>
            </div>
          )}
          {sessionError ? (
            <p className="mt-2 rounded bg-red-950/60 px-3 py-2 text-xs text-red-200" role="alert">
              {sessionError}
            </p>
          ) : null}
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 min-w-0 flex flex-col overflow-y-hidden main-shell dark:bg-slate-900">
        {/* Topbar */}
        <header className="h-16 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between px-4 sm:px-6 flex-shrink-0 topbar-responsive">
          <div className="flex items-center gap-3 min-w-0">
            <button 
              type="button"
              aria-label="Ouvrir le menu de navigation"
              className="md:hidden p-2 -ml-2 text-slate-500 hover:text-slate-700 dark:text-slate-400 dark:hover:text-slate-200"
              onClick={() => setIsMobileMenuOpen(true)}
            >
              <i className="fas fa-bars text-xl"></i>
            </button>
            <div className="flex flex-col min-w-0">
            <div className="flex items-center gap-2 text-xs font-medium text-slate-500 dark:text-slate-400 mb-0.5">
              {breadcrumbs.map((crumb, idx) => (
                <React.Fragment key={idx}>
                  <span 
                    className={`transition ${idx === breadcrumbs.length - 1 ? "text-slate-800 dark:text-slate-200 font-semibold" : "cursor-pointer hover:text-slate-800 dark:hover:text-slate-200"}`} 
                    onClick={() => idx < breadcrumbs.length - 1 && onNavigate(crumb.scope, crumb.param)}
                    aria-current={idx === breadcrumbs.length - 1 ? "page" : undefined}
                  >
                    {crumb.label}
                  </span>
                  {idx < breadcrumbs.length - 1 && <i className="fas fa-chevron-right text-[10px] text-slate-400 dark:text-slate-600"></i>}
                </React.Fragment>
              ))}
            </div>
            <div className="flex items-center gap-2 min-w-0">
              <h2 className="min-w-0 text-xl font-extrabold text-slate-800 dark:text-white truncate">{pageTitle}</h2>
              <BrandIdentity brand={activeBrand} compact className="topbar-brand-scope" />
            </div>
            </div>
          </div>
          <div className="flex items-center gap-4">
            <button
              data-tutorial="topbar-guide-btn"
              type="button"
              onClick={() => setShowGuides((open) => !open)}
              aria-expanded={showGuides}
              aria-controls="tutorial-contextual-guides"
              className="relative p-2 text-indigo-600 hover:text-indigo-800 dark:text-indigo-400 dark:hover:text-indigo-200 transition focus-ring"
              title="Guide interactif et aide contextuelle"
              aria-label="Guide interactif de cette page"
            >
              <i className="fas fa-compass text-lg"></i>
            </button>
            <button
              data-tutorial="topbar-theme-btn"
              type="button"
              onClick={() => setDarkMode(!darkMode)}
              className="relative p-2 text-slate-600 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200 transition focus-ring"
              title="Changer le thème"
              aria-label={darkMode ? "Activer le thème clair" : "Activer le thème sombre"}
            >
              {darkMode ? <i className="fas fa-sun text-lg" aria-hidden="true"></i> : <i className="fas fa-moon text-lg" aria-hidden="true"></i>}
            </button>
            <button
              data-tutorial="topbar-notifications-btn"
              type="button"
              onClick={() => onNavigate("notifications")}
              className="relative p-2 text-slate-600 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200 transition focus-ring"
              title="Notifications"
              aria-label={unreadNotificationsCount > 0 ? `Notifications (${unreadNotificationsCount} non lue(s))` : "Notifications"}
            >
              <i className="fas fa-bell text-lg" aria-hidden="true"></i>
              {unreadNotificationsCount > 0 && (
                <span className="absolute top-1 right-1 w-2.5 h-2.5 bg-red-500 rounded-full border-2 border-white dark:border-slate-900" aria-hidden="true"></span>
              )}
            </button>
            <div className="h-8 w-px bg-slate-200 dark:bg-slate-700 hidden sm:block"></div>
            {activeScope === 'dashboard'
              ? canSensitiveWrite && (
                <button
                  type="button"
                  className="px-3 py-1.5 rounded-full bg-hah-50 dark:bg-hah-900/30 text-hah-600 dark:text-hah-400 font-medium text-sm hover:bg-hah-100 dark:hover:bg-hah-900/50 transition focus-ring"
                  onClick={() => onNavigate("reservation-new")}
                >
                  <i className="fas fa-plus-circle mr-1" aria-hidden="true"></i> Nouvelle réservation
                </button>
              )
              : canSensitiveWrite && (
                <button
                  type="button"
                  disabled
                  aria-disabled="true"
                  className="px-3 py-1.5 rounded-full bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 font-medium text-sm cursor-not-allowed hidden lg:inline-flex"
                  title="Raccourci d’en-tête disponible uniquement depuis le Tableau de bord (utilisez le bouton Nouvelle réservation de l’écran actif si présent)"
                >
                  <i className="fas fa-plus-circle mr-1" aria-hidden="true"></i> Nouvelle réservation
                </button>
              )}
            <button type="button" className="px-3 py-1.5 rounded-full bg-tit-50 dark:bg-tit-900/30 text-tit-600 dark:text-tit-400 font-medium text-sm hover:bg-tit-100 dark:hover:bg-tit-900/50 transition focus-ring hidden lg:inline-flex" onClick={() => onNavigate("planning")}>
              <i className="fas fa-calendar-alt mr-1" aria-hidden="true"></i> Planning
            </button>
          </div>
        </header>

        {/* Content Scroll Area */}
        {liveDataStale && hasAuthenticatedUser && (
          <div role="status" className="flex items-center justify-between gap-3 bg-amber-50 px-4 py-2 text-sm text-amber-900">
            <span>Actualisation interrompue. Les données affichées peuvent être anciennes.</span>
            <button type="button" className="underline font-semibold" onClick={() => window.dispatchEvent(new Event(DATA_CHANGED_EVENT))}>Réessayer</button>
          </div>
        )}
        <main className="flex-1 min-w-0 overflow-y-auto p-4 md:p-6 bg-slate-50 dark:bg-slate-900 relative">
          {/* First-time invitation banner */}
          {isInvitationVisible && (
            <aside className="erp-tutorial-invitation" role="region" aria-label="Invitation au tutoriel interactif">
              <div className="flex items-center gap-3">
                <div className="flex h-10 w-10 flex-shrink-0 items-center justify-center rounded-xl bg-indigo-600 text-white text-lg">
                  <i className="fa-solid fa-graduation-cap" aria-hidden="true"></i>
                </div>
                <div>
                  <h3 className="text-sm font-bold text-slate-900 dark:text-white">
                    Découvrez l'ERP Hahitantsoa / Titan
                  </h3>
                  <p className="text-xs text-slate-600 dark:text-slate-300">
                    Explorez les parcours clés en quelques étapes guidées sans impact sur vos données réelles.
                  </p>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => startTutorial("START")}
                  className="rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 transition"
                >
                  Découvrir l&apos;ERP
                </button>
                <button
                  type="button"
                  onClick={() => dismissInvitation(false)}
                  className="rounded-lg border border-slate-300 dark:border-slate-600 bg-white dark:bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-700 transition"
                >
                  Plus tard
                </button>
                <button
                  type="button"
                  onClick={() => dismissInvitation(true)}
                  className="text-xs text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 underline ml-2"
                >
                  Ne plus proposer sur cet appareil
                </button>
              </div>
            </aside>
          )}
          {showGuides && (
            <section id="tutorial-contextual-guides" aria-label="Guides de cette page" className="mb-4 rounded-xl border border-slate-300 bg-white p-4 dark:bg-slate-800 dark:text-white">
              <h3 className="font-bold">Guides de cette page</h3>
              {matchingGuides.length ? matchingGuides.map((guide) => (
                <button key={guide.id} type="button" className="mr-3 mt-2 rounded-lg border px-3 py-2 text-sm" onClick={() => { startTutorial(guide.id); setShowGuides(false); }}>{guide.title}</button>
              )) : <p className="mt-2 text-sm">Aucun guide disponible pour cette page avec vos accès.</p>}
              <button type="button" className="ml-3 mt-2 underline text-sm" onClick={() => setShowGuides(false)}>Fermer</button>
            </section>
          )}
          <div id="tutorial-panel-slot" />
          {children}
        </main>
      </div>

      <SecuritySessionsModal
        isOpen={showSecuritySessionsModal}
        onClose={() => setShowSecuritySessionsModal(false)}
      />
    </div>
  );
}
