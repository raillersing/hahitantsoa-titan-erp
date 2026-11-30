import type { ApplicationRole, User } from "../types";

export type CapabilityKey =
  | "canSensitiveWrite"
  | "canManageFinance"
  | "canOperateCashbox"
  | "canSuperviseCashbox"
  | "canManageInventory"
  | "canOperateLogistics"
  | "canOverrideLogistics"
  | "canViewPayroll"
  | "canEditPayroll"
  | "canActivatePayroll"
  | "canViewAudit"
  | "canManageIdentity"
  | "canSuperAdminDelete";

export interface CapabilityDefinition {
  key: CapabilityKey;
  label: string;
  scopeNote: string;
  sensitive: boolean;
}

export const CAPABILITY_DEFINITIONS: readonly CapabilityDefinition[] = [
  {
    key: "canSensitiveWrite",
    label: "Confirmer les réservations, signer les contrats et enregistrer les paiements",
    scopeNote: "Soumis au contrat signé, à l’acompte et à la disponibilité ; ouvre les documents contractuels privés.",
    sensitive: true,
  },
  {
    key: "canManageFinance",
    label: "Gérer la facturation, les achats et les dépenses",
    scopeNote: "Factures, proformas, achats, dépenses et documents financiers ; ne permet pas de signer un contrat ni de confirmer une réservation.",
    sensitive: true,
  },
  {
    key: "canOperateCashbox",
    label: "Utiliser une caisse et encaisser au guichet",
    scopeNote: "Ouverture/clôture de session de caisse, mouvements et reçus.",
    sensitive: true,
  },
  {
    key: "canSuperviseCashbox",
    label: "Superviser les caisses des collègues et valider les écarts",
    scopeNote: "Validation contradictoire et réouverture exceptionnelle tracée.",
    sensitive: true,
  },
  {
    key: "canManageInventory",
    label: "Gérer les articles et ensembles de l’inventaire",
    scopeNote: "Catalogue matériel Titan, seuils et ajustements d’inventaire.",
    sensitive: false,
  },
  {
    key: "canOperateLogistics",
    label: "Préparer les locations et enregistrer sorties et retours",
    scopeNote: "Passations, bons de livraison, retours et constats de casse/perte.",
    sensitive: false,
  },
  {
    key: "canOverrideLogistics",
    label: "Autoriser les dérogations logistiques",
    scopeNote: "Dérogation tracée sur les contrôles logistiques.",
    sensitive: true,
  },
  {
    key: "canViewPayroll",
    label: "Consulter les dossiers RH et la paie",
    scopeNote: "Lecture des fiches employés et périodes de paie.",
    sensitive: false,
  },
  {
    key: "canEditPayroll",
    label: "Modifier les dossiers RH et préparer la paie",
    scopeNote: "Édition des variables RH et brouillons de paie.",
    sensitive: false,
  },
  {
    key: "canActivatePayroll",
    label: "Valider la paie et activer ses règles",
    scopeNote: "Validation finale et activation des règles de calcul de paie.",
    sensitive: true,
  },
  {
    key: "canViewAudit",
    label: "Consulter la piste d’audit métier",
    scopeNote: "Lecture des événements tracés sur les opérations.",
    sensitive: false,
  },
  {
    key: "canManageIdentity",
    label: "Gérer les collaborateurs et leurs rôles",
    scopeNote: "Sans rôle Gérant ni statut technique (is_staff), l’attribution est limitée aux profils standards non protégés.",
    sensitive: true,
  },
  {
    key: "canSuperAdminDelete",
    label: "Supprimer les données métier (suppression technique)",
    scopeNote: "Réservé au statut technique (is_staff) ; jamais accordé par un rôle applicatif seul.",
    sensitive: true,
  },
] as const;

/** Exact capabilities granted by technical Django is_staff=True alone on the server. */
export const STAFF_BASE_CAPABILITY_KEYS: ReadonlySet<CapabilityKey> = new Set<CapabilityKey>([
  "canManageIdentity",
  "canViewPayroll",
  "canEditPayroll",
  "canActivatePayroll",
  "canSensitiveWrite",
  "canViewAudit",
  "canManageInventory",
  "canManageFinance",
  "canOperateLogistics",
  "canOperateCashbox",
  "canSuperAdminDelete",
]);

export type RoleDisplayGroup = "frequent" | "complementary" | "technical";

export const ROLE_GROUP_METADATA: Record<
  RoleDisplayGroup,
  { label: string; description: string; order: number }
> = {
  frequent: {
    label: "Profils métier fréquents",
    description: "Profils opérationnels les plus attribués au quotidien.",
    order: 1,
  },
  complementary: {
    label: "Profils complémentaires & personnalisés",
    description: "Fonctions RH, supervision caisse, terrain ou rôles créés pour l’agence.",
    order: 2,
  },
  technical: {
    label: "Profils d’administration & dérogations",
    description: "Habilitations dédiées à la gestion des accès ou aux dérogations ciblées.",
    order: 3,
  },
};

export interface PermissionMatrixItem {
  domain: string;
  icon: string;
  allowed: boolean | null;
  actionText: string;
}

export interface RolePresentationInfo {
  slug: string;
  title: string;
  shortLabel: string;
  subtitle: string;
  category: "direction" | "commercial" | "caisse" | "logistique" | "comptabilite" | "rh" | "personnalise";
  categoryLabel: string;
  displayGroup: RoleDisplayGroup;
  displayOrder: number;
  badgeClass: string;
  iconClass: string;
  iconBgClass: string;
  targetAudience: string;
  summary: string;
  actionExamples: string[];
  keyLimit: string;
  keyRights: string[];
  restrictions: string[];
  matrix: PermissionMatrixItem[];
  memberCount: number;
  memberNames: string[];
}

type CatalogEntry = Omit<RolePresentationInfo, "slug" | "memberCount" | "memberNames">;

export const ROLE_PRESENTATION_CATALOG: Record<string, CatalogEntry> = {
  // 1. Profils métier fréquents
  reservation_sensitive_operator: {
    title: "Chargé d'Affaires & Confirmation Commerciale",
    shortLabel: "Commercial",
    subtitle: "Gestion du cycle client, signature contractuelle et confirmation formelle",
    category: "commercial",
    categoryLabel: "Commerce & Vente",
    displayGroup: "frequent",
    displayOrder: 10,
    badgeClass: "border-indigo-200 bg-indigo-50 text-indigo-700 dark:bg-indigo-950/40 dark:text-indigo-300 dark:border-indigo-800",
    iconClass: "fa-file-signature text-indigo-600 dark:text-indigo-400",
    iconBgClass: "bg-indigo-500/10 border-indigo-500/20",
    targetAudience: "Commerciaux, chefs de projets événementiels, chargés d'affaires Titan et Hahitantsoa.",
    summary: "Habilité aux engagements commerciaux (contrats, confirmation, avenants), à la caisse et aux opérations logistiques.",
    actionExamples: [
      "Signer les contrats et confirmer les réservations (sous prérequis)",
      "Enregistrer les paiements, encaisser en caisse et opérer sorties/retours",
    ],
    keyLimit: "Ne gère ni la facturation/achats, ni le catalogue stock, ni la paie, ni les comptes collaborateurs.",
    keyRights: [
      "Confirmation atomique des réservations (Titan & Hahitantsoa)",
      "Validation des prérequis obligatoires (contrat signé & acompte)",
      "Création et ajustement des devis, proformas et avenants",
      "Opérations caisse et logistique + consultation de l'audit",
    ],
    restrictions: [
      "Ne peut pas modifier les comptes utilisateurs ni les paramètres système",
      "Ne peut pas gérer la facturation définitive ni l'inventaire catalogue sans rôle dédié",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: true, actionText: "Création, modification et chiffrage des devis et avenants" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: true, actionText: "Signature, validation acompte et confirmation formelle" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: true, actionText: "Préparation, sorties et retours logistiques" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: true, actionText: "Tenue de caisse et encaissements" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: false, actionText: "Gestion facturation/achats dédiée au Comptable" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Accès restreint aux opérations commerciales" },
    ],
  },

  accountant: {
    title: "Comptable & Gestionnaire Financier",
    shortLabel: "Comptable",
    subtitle: "Facturation définitive, achats/dépenses, validation paie et exports comptables",
    category: "comptabilite",
    categoryLabel: "Comptabilité & Finance",
    displayGroup: "frequent",
    displayOrder: 20,
    badgeClass: "border-emerald-200 bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800",
    iconClass: "fa-file-invoice-dollar text-emerald-600 dark:text-emerald-400",
    iconBgClass: "bg-emerald-500/10 border-emerald-500/20",
    targetAudience: "Comptable d'agence, contrôleur de gestion, responsable de la facturation.",
    summary: "Gère la facturation définitive, les achats/dépenses, la consultation/validation de la paie et les exports ventes/paiements.",
    actionExamples: [
      "Émettre les factures définitives, suivre achats/dépenses et exports ventes/paiements",
      "Consulter et valider/activer les périodes de paie",
    ],
    keyLimit: "Ne peut ni signer un contrat, ni confirmer une réservation, ni ouvrir ou encaisser en caisse.",
    keyRights: [
      "Émission des factures définitives et suivi des achats/dépenses",
      "Consultation et validation/activation de la paie",
      "Téléchargement des exports ventes/facturation et paiements",
    ],
    restrictions: [
      "Ne peut pas signer un contrat ni confirmer une réservation (rôle Commercial ou Gérant requis)",
      "Ne peut pas ouvrir de session de caisse ni encaisser au guichet",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: true, actionText: "Consultation et documents financiers" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: false, actionText: "Ne peut pas signer un contrat ni confirmer une réservation" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: false, actionText: "Pas d'action logistique ni stock" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: false, actionText: "Pas de tenue de caisse directe" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: true, actionText: "Facturation, achats/dépenses et exports financiers" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Pas d'administration des comptes" },
    ],
  },

  storekeeper: {
    title: "Magasinier & Gestionnaire de Stock",
    shortLabel: "Magasinier",
    subtitle: "Gestion de l'inventaire matériel, préparation au dépôt et retours",
    category: "logistique",
    categoryLabel: "Entrepôt & Stock",
    displayGroup: "frequent",
    displayOrder: 30,
    badgeClass: "border-sky-200 bg-sky-50 text-sky-700 dark:bg-sky-950/40 dark:text-sky-300 dark:border-sky-800",
    iconClass: "fa-boxes-stacked text-sky-600 dark:text-sky-400",
    iconBgClass: "bg-sky-500/10 border-sky-500/20",
    targetAudience: "Magasiniers, préparateurs de commandes matérielles, agents de stock.",
    summary: "Gère le catalogue/stock matériel, prépare les sorties au dépôt et enregistre les retours et constats de casse.",
    actionExamples: [
      "Gérer les articles et ensembles de l’inventaire Titan",
      "Enregistrer les préparations, sorties, retours et constats de casse",
    ],
    keyLimit: "Ne peut ni signer/confirmer une réservation, ni accéder aux factures, à la caisse ou aux exports logistiques complets.",
    keyRights: [
      "Gestion des articles et ensembles de l'inventaire",
      "Préparation physique, sorties et réception des retours",
      "Consultation du rapport inventaire (lecture uniquement)",
    ],
    restrictions: [
      "Pas de modification contractuelle, financière ni de caisse",
      "Pas d'export CSV/PDF des rapports",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: true, actionText: "Lecture des matériels à préparer" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: false, actionText: "Ne peut pas confirmer une réservation" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: true, actionText: "Inventaire, préparation, sorties et retours" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: false, actionText: "Pas d'accès à la caisse" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: false, actionText: "Aucun accès comptable" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Pas d'accès aux paramètres" },
    ],
  },

  logistics_manager: {
    title: "Responsable Logistique & Chef de Parc",
    shortLabel: "Resp. Logistique",
    subtitle: "Pilotage du parc matériel, sorties, retours et rapports logistiques",
    category: "logistique",
    categoryLabel: "Logistique & Parc",
    displayGroup: "frequent",
    displayOrder: 40,
    badgeClass: "border-cyan-200 bg-cyan-50 text-cyan-700 dark:bg-cyan-950/40 dark:text-cyan-300 dark:border-cyan-800",
    iconClass: "fa-truck-ramp-box text-cyan-600 dark:text-cyan-400",
    iconBgClass: "bg-cyan-500/10 border-cyan-500/20",
    targetAudience: "Responsable d'entrepôt, coordinateur logistique, chef de parc matériel.",
    summary: "Pilote l'inventaire et la logistique complète (sorties, BL, retours, casse) avec exports des rapports logistique et inventaire.",
    actionExamples: [
      "Gérer le parc matériel, les bons de livraison, sorties et retours",
      "Consulter et exporter les rapports logistique et inventaire",
    ],
    keyLimit: "Ne peut ni signer un contrat, ni confirmer une réservation, ni accéder aux factures, à la caisse ou aux dérogations logistiques.",
    keyRights: [
      "Gestion de l'inventaire et des ensembles de matériel",
      "Émission des préparations, BL, passations et pointage des retours",
      "Consultation et export des rapports logistique et inventaire",
    ],
    restrictions: [
      "Ne peut pas confirmer de réservation ni modifier les tarifs/factures",
      "Ne dispose pas de dérogation logistique sans le rôle dédié",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: true, actionText: "Consultation des articles et quantités réservées" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: false, actionText: "Préparation conditionnée à la confirmation validée" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: true, actionText: "Gestion complète du stock, sorties, BL et retours" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: false, actionText: "Pas de manipulation de caisse" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: false, actionText: "Exports limités à la logistique et l'inventaire" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Pas d'accès aux configurations système" },
    ],
  },

  cashbox_operator: {
    title: "Caissier & Opérateur d'Encaissement",
    shortLabel: "Caissier",
    subtitle: "Tenue de caisse au guichet, encaissements et reçus 80 mm",
    category: "caisse",
    categoryLabel: "Caisse & Trésorerie",
    displayGroup: "frequent",
    displayOrder: 50,
    badgeClass: "border-emerald-200 bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800",
    iconClass: "fa-cash-register text-emerald-600 dark:text-emerald-400",
    iconBgClass: "bg-emerald-500/10 border-emerald-500/20",
    targetAudience: "Personnel d'accueil, caissiers d'agence.",
    summary: "Exploitation du poste de caisse : ouverture/clôture de sa session, encaissements guichet et émission des reçus.",
    actionExamples: [
      "Ouvrir et fermer sa propre session de caisse",
      "Enregistrer les encaissements et mouvements de caisse",
    ],
    keyLimit: "Ne supervise pas les caisses des collègues, ne confirme pas les réservations et n'accède pas aux exports financiers.",
    keyRights: [
      "Ouverture et clôture de sa session de caisse",
      "Enregistrement des mouvements et encaissements de caisse",
    ],
    restrictions: [
      "Ne peut pas valider les clôtures des collègues ni rouvrir une session",
      "Ne peut pas confirmer les réservations ni émettre de factures définitives",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: true, actionText: "Consultation des montants à percevoir" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: false, actionText: "Ne peut pas signer ni confirmer une réservation" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: false, actionText: "Non concerné par la manutention" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: true, actionText: "Tenue de sa caisse et encaissements" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: false, actionText: "Pas d'accès à la facturation ni aux exports" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Pas d'accès aux comptes utilisateurs" },
    ],
  },

  manager: {
    title: "Responsable Opérationnel / Manager",
    shortLabel: "Manager",
    subtitle: "Coordination quotidienne des ventes, finances, caisse, stock et logistique",
    category: "direction",
    categoryLabel: "Management & Opérations",
    displayGroup: "frequent",
    displayOrder: 60,
    badgeClass: "border-blue-200 bg-blue-50 text-blue-700 dark:bg-blue-950/40 dark:text-blue-300 dark:border-blue-800",
    iconClass: "fa-briefcase text-blue-600 dark:text-blue-400",
    iconBgClass: "bg-blue-500/10 border-blue-500/20",
    targetAudience: "Directeur adjoint, chef d'agence, manager des opérations.",
    summary: "Pilote les opérations commerciales, financières, caisse, inventaire et logistique ainsi que tous les rapports d'activité.",
    actionExamples: [
      "Confirmer les réservations, piloter facturation, caisse, stock et logistique",
      "Consulter l'audit et exporter l'ensemble des rapports d'activité",
    ],
    keyLimit: "Ne gère pas les comptes collaborateurs, la paie, la supervision caisse ni les dérogations logistiques.",
    keyRights: [
      "Confirmation commerciale, facturation, caisse, inventaire et logistique",
      "Consultation de l'audit et accès à tous les rapports",
    ],
    restrictions: [
      "Ne peut pas gérer les collaborateurs ni leurs rôles",
      "N'accède pas aux modules RH/paie, supervision caisse ni dérogations logistiques",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: true, actionText: "Validation et suivi des offres clients" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: true, actionText: "Signature, confirmation et arbitrages" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: true, actionText: "Gestion du stock, expéditions et retours" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: true, actionText: "Tenue de caisse et suivi des encaissements" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: true, actionText: "Facturation, finances et tous les rapports" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Pas de gestion des comptes collaborateurs" },
    ],
  },

  owner_manager: {
    title: "Gérant Métier & Direction Générale",
    shortLabel: "Gérant Métier",
    subtitle: "Autorité opérationnelle complète, gestion des collaborateurs et arbitrages",
    category: "direction",
    categoryLabel: "Gérant Métier",
    displayGroup: "frequent",
    displayOrder: 70,
    badgeClass: "border-amber-200 bg-amber-50 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800",
    iconClass: "fa-crown text-amber-600 dark:text-amber-400",
    iconBgClass: "bg-amber-500/10 border-amber-500/20",
    targetAudience: "Gérant, propriétaire de l'entreprise, direction générale opérationnelle.",
    summary: "Gérance métier complète (commerce, finances, caisse, supervision, logistique, dérogations, paie, audit et attribution de tous les rôles applicatifs).",
    actionExamples: [
      "Toutes les opérations métier, validations paie, supervision caisse et dérogations",
      "Créer les collaborateurs et attribuer tous les profils (y compris protégés)",
    ],
    keyLimit: "Distinct du statut technique (is_staff) : ne peut pas modifier un compte is_staff/superuser ni effectuer une suppression technique super-admin.",
    keyRights: [
      "12 capacités métier complètes (commercial, finances, caisse, logistique, paie, audit, identité)",
      "Attribution et révocation de tous les rôles applicatifs, y compris protégés",
      "Paramétrage des conditions commerciales et accès aux alertes de direction",
    ],
    restrictions: [
      "Ne confère pas le statut technique (is_staff) ni la suppression super-admin",
      "Ne peut pas modifier un compte technique protégé (is_staff ou superuser)",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: true, actionText: "Accès complet et conditions commerciales" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: true, actionText: "Confirmation, signature et arbitrages" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: true, actionText: "Inventaire, logistique et dérogations" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: true, actionText: "Caisse et supervision des caisses" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: true, actionText: "Facturation, finances et tous les rapports" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: true, actionText: "Gestion des collaborateurs et rôles (hors comptes techniques)" },
    ],
  },

  // 2. Profils complémentaires & opérationnels
  hr_manager: {
    title: "Responsable Ressources Humaines",
    shortLabel: "Resp. RH",
    subtitle: "Gestion des dossiers employés et préparation de la paie",
    category: "rh",
    categoryLabel: "Ressources Humaines",
    displayGroup: "complementary",
    displayOrder: 110,
    badgeClass: "border-pink-200 bg-pink-50 text-pink-700 dark:bg-pink-950/40 dark:text-pink-300 dark:border-pink-800",
    iconClass: "fa-users text-pink-600 dark:text-pink-400",
    iconBgClass: "bg-pink-500/10 border-pink-500/20",
    targetAudience: "Responsable RH, assistant administratif RH.",
    summary: "Consulte et modifie les dossiers RH et prépare les éléments de paie, sans validation/activation finale de la paie ni gestion des comptes ERP.",
    actionExamples: [
      "Consulter et mettre à jour les dossiers RH du personnel",
      "Préparer les brouillons et variables de paie",
    ],
    keyLimit: "Ne valide/n'active pas la paie finale (Comptable ou Gérant requis) et ne gère pas les comptes utilisateurs ERP.",
    keyRights: [
      "Consultation et édition des dossiers RH",
      "Préparation de la paie",
    ],
    restrictions: [
      "Ne peut pas activer/valider les règles ou périodes de paie",
      "Aucun accès à l'administration des comptes, aux finances ni aux réservations sensibles",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: false, actionText: "Non concerné par le cycle de vente" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: false, actionText: "Aucune action contractuelle client" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: false, actionText: "Pas d'action logistique" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: false, actionText: "Périmètre RH uniquement" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: false, actionText: "Pas d'accès aux factures commerciales" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Pas de gestion des comptes ni des rôles ERP" },
    ],
  },

  cashbox_supervisor: {
    title: "Superviseur Trésorerie & Contrôle Caisse",
    shortLabel: "Superviseur Caisse",
    subtitle: "Opérations de caisse, validation des arrêtés, arbitrage des écarts et réouvertures",
    category: "caisse",
    categoryLabel: "Contrôle Financier",
    displayGroup: "complementary",
    displayOrder: 120,
    badgeClass: "border-teal-200 bg-teal-50 text-teal-700 dark:bg-teal-950/40 dark:text-teal-300 dark:border-teal-800",
    iconClass: "fa-coins text-teal-600 dark:text-teal-400",
    iconBgClass: "bg-teal-500/10 border-teal-500/20",
    targetAudience: "Chef comptable, responsable trésorerie, superviseur d'agence.",
    summary: "Opère et supervise les caisses : contrôle des écarts, validation des clôtures, réouverture tracée et exports paiements/ventes.",
    actionExamples: [
      "Valider les clôtures de caisse des collègues et rouvrir une session",
      "Opérer en caisse et consulter/exporter les rapports paiements & ventes",
    ],
    keyLimit: "Ne confirme pas les réservations, ne modifie pas la facturation/achats et ne gère pas les comptes utilisateurs.",
    keyRights: [
      "Tenue de caisse et supervision des caisses des collègues",
      "Validation des écarts et réouverture tracée des sessions",
      "Rapports paiements et ventes/facturation",
    ],
    restrictions: [
      "Ne peut pas signer de contrat ni confirmer une réservation",
      "Pas d'accès aux comptes utilisateurs ni à la logistique",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: true, actionText: "Consultation des montants" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: false, actionText: "Ne peut pas signer ni confirmer une réservation" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: false, actionText: "Périmètre caisse uniquement" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: true, actionText: "Caisse, validation des arrêtés et réouvertures" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: false, actionText: "Exports paiements/ventes sans gestion factures/achats" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Séparation stricte avec l'administration des comptes" },
    ],
  },

  delivery_driver: {
    title: "Chauffeur / Livreur Matériel",
    shortLabel: "Livreur",
    subtitle: "Étiquette opérationnelle terrain — accès de base authentifiés uniquement",
    category: "logistique",
    categoryLabel: "Transport & Livraison",
    displayGroup: "complementary",
    displayOrder: 130,
    badgeClass: "border-amber-200 bg-amber-50 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800",
    iconClass: "fa-truck text-amber-600 dark:text-amber-400",
    iconBgClass: "bg-amber-500/10 border-amber-500/20",
    targetAudience: "Chauffeurs, livreurs, agents de transport événementiel.",
    summary: "Profil d'étiquette métier sans droit serveur sensible supplémentaire : seuls les accès de base authentifiés s'appliquent.",
    actionExamples: [
      "Identifier le poste de livreur sur la fiche collaborateur",
      "Conserver les accès de base (consultation clients, planning et brouillons partagés)",
    ],
    keyLimit: "N'accorde aucune capacité serveur supplémentaire (ni passation logistique, ni stock, ni caisse, ni confirmation).",
    keyRights: [
      "Accès de base d'un compte actif authentifié uniquement",
    ],
    restrictions: [
      "Aucune action logistique serveur (sorties/retours) sans rôle Magasinier ou Resp. Logistique",
      "Aucun accès caisse, facturation, paie, rapports ni administration",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: false, actionText: "Accès de base uniquement (aucune capacité dédiée)" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: false, actionText: "Non autorisé" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: false, actionText: "Aucune capacité logistique serveur accordée par ce seul rôle" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: false, actionText: "Non autorisé" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: false, actionText: "Non autorisé" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Non autorisé" },
    ],
  },

  cleaner: {
    title: "Agent d'Entretien & Nettoyage",
    shortLabel: "Entretien",
    subtitle: "Étiquette opérationnelle salle — accès de base authentifiés uniquement",
    category: "logistique",
    categoryLabel: "Entretien & Salle",
    displayGroup: "complementary",
    displayOrder: 140,
    badgeClass: "border-slate-200 bg-slate-50 text-slate-700 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700",
    iconClass: "fa-broom text-slate-600 dark:text-slate-400",
    iconBgClass: "bg-slate-500/10 border-slate-500/20",
    targetAudience: "Équipe d'entretien, agents de remise en état des salles Hahitantsoa.",
    summary: "Profil d'étiquette métier sans droit serveur sensible supplémentaire : seuls les accès de base authentifiés s'appliquent.",
    actionExamples: [
      "Identifier le poste d'entretien sur la fiche collaborateur",
      "Conserver uniquement les accès de base authentifiés (consultation planning/dossiers)",
    ],
    keyLimit: "N'accorde aucune capacité serveur supplémentaire (ni logistique, ni caisse, ni facturation, ni confirmation).",
    keyRights: [
      "Accès de base d'un compte actif authentifié uniquement",
    ],
    restrictions: [
      "Aucune écriture sensible sur les réservations, la logistique, la caisse ou l'administration",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: false, actionText: "Accès de base uniquement (aucune capacité dédiée)" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: false, actionText: "Non autorisé" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: false, actionText: "Aucune capacité logistique serveur accordée par ce seul rôle" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: false, actionText: "Non autorisé" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: false, actionText: "Non autorisé" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Non autorisé" },
    ],
  },

  // 3. Profils d'administration & dérogations
  identity_admin: {
    title: "Administrateur des Accès & Sécurité",
    shortLabel: "Admin Accès",
    subtitle: "Gestion des comptes collaborateurs et attribution des rôles standards",
    category: "direction",
    categoryLabel: "Gestion des collaborateurs",
    displayGroup: "technical",
    displayOrder: 210,
    badgeClass: "border-purple-200 bg-purple-50 text-purple-700 dark:bg-purple-950/40 dark:text-purple-300 dark:border-purple-800",
    iconClass: "fa-user-shield text-purple-600 dark:text-purple-400",
    iconBgClass: "bg-purple-500/10 border-purple-500/20",
    targetAudience: "Administrateur délégué des comptes collaborateurs.",
    summary: "Gère les comptes collaborateurs standards (création, édition, suspension, mot de passe) et accède aux rapports ; ne confère PAS le statut technique is_staff.",
    actionExamples: [
      "Créer, modifier, suspendre les comptes standards et réinitialiser les mots de passe",
      "Attribuer uniquement les rôles non protégés (Comptable, Magasinier, RH, Livreur…)",
    ],
    keyLimit: "Ne donne pas le statut technique (is_staff), ni les droits commerciaux/financiers/logistiques/paie ; ne peut pas attribuer les rôles protégés ni modifier un compte Gérant, pair Admin Accès ou is_staff.",
    keyRights: [
      "Gestion des comptes collaborateurs standards (canManageIdentity)",
      "Attribution et révocation des rôles applicatifs non protégés",
      "Consultation et export des rapports d'activité",
    ],
    restrictions: [
      "Ne confère PAS le statut technique (is_staff) ni la suppression super-admin",
      "Ne peut pas attribuer les rôles protégés (Gérant, Commercial, Caissier, Superviseur, Manager, Admin Accès, Dérogation)",
      "Aucun droit d'engagement commercial, financier, logistique ou paie sans autre profil",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: false, actionText: "Accès de base uniquement sans autre rôle métier" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: false, actionText: "Non autorisé sans rôle commercial ou Gérant" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: false, actionText: "Non autorisé" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: false, actionText: "Non autorisé" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: false, actionText: "Consultation/export des rapports sans gestion facturation/achats" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: true, actionText: "Gestion des collaborateurs standards (rôles non protégés uniquement)" },
    ],
  },

  logistics_override: {
    title: "Dérogation Logistique",
    shortLabel: "Dérogation Log.",
    subtitle: "Autorisation ciblée de dérogations sur les contrôles logistiques",
    category: "logistique",
    categoryLabel: "Dérogation ciblée",
    displayGroup: "technical",
    displayOrder: 220,
    badgeClass: "border-orange-200 bg-orange-50 text-orange-700 dark:bg-orange-950/40 dark:text-orange-300 dark:border-orange-800",
    iconClass: "fa-triangle-exclamation text-orange-600 dark:text-orange-400",
    iconBgClass: "bg-orange-500/10 border-orange-500/20",
    targetAudience: "Responsable habilité à lever un blocage logistique exceptionnel.",
    summary: "Autorise uniquement les dérogations logistiques tracées ; à cumuler si besoin avec un rôle logistique ou commercial.",
    actionExamples: [
      "Autoriser une dérogation logistique exceptionnelle et tracée",
    ],
    keyLimit: "N'accorde aucune autre capacité (ni sorties/retours standards, ni inventaire, ni confirmation commerciale, ni caisse).",
    keyRights: [
      "Autorisation des dérogations logistiques (canOverrideLogistics)",
    ],
    restrictions: [
      "Aucune autre habilitation métier ou administrative par ce seul rôle",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: false, actionText: "Non autorisé" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: false, actionText: "Non autorisé" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: false, actionText: "Dérogation uniquement (pas d'opérations logistiques courantes)" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: false, actionText: "Non autorisé" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: false, actionText: "Non autorisé" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: false, actionText: "Non autorisé" },
    ],
  },
};

export function groupAndSortRoles(roles: ApplicationRole[]): Array<{
  group: RoleDisplayGroup;
  label: string;
  description: string;
  roles: ApplicationRole[];
}> {
  const buckets: Record<RoleDisplayGroup, ApplicationRole[]> = {
    frequent: [],
    complementary: [],
    technical: [],
  };
  for (const role of roles) {
    const entry = ROLE_PRESENTATION_CATALOG[role.slug];
    const group: RoleDisplayGroup = entry ? entry.displayGroup : "complementary";
    buckets[group].push(role);
  }
  const sortBucket = (list: ApplicationRole[]) =>
    list.sort((a, b) => {
      const orderA = ROLE_PRESENTATION_CATALOG[a.slug]?.displayOrder ?? 190;
      const orderB = ROLE_PRESENTATION_CATALOG[b.slug]?.displayOrder ?? 190;
      if (orderA !== orderB) return orderA - orderB;
      return a.name.localeCompare(b.name, "fr");
    });

  return (["frequent", "complementary", "technical"] as RoleDisplayGroup[])
    .map((group) => ({
      group,
      label: ROLE_GROUP_METADATA[group].label,
      description: ROLE_GROUP_METADATA[group].description,
      roles: sortBucket(buckets[group]),
    }))
    .filter((section) => section.roles.length > 0);
}

export type RightSourceKind = "direct_role" | "group_role" | "technical_staff" | "platform_base";

export interface RightSource {
  kind: RightSourceKind;
  slug?: string;
  label: string;
}

export interface GovernanceStatus {
  /** Rôle métier owner_manager actif sur ce compte. */
  hasBusinessManagement: boolean;
  /** Capacité canManageIdentity active (via identity_admin, owner_manager, is_staff ou base plateforme). */
  hasCollaboratorManagement: boolean;
  /** Peut attribuer ou retirer des rôles protégés côté serveur (owner_manager, is_staff ou privilège plateforme). */
  canAssignProtectedRoles: boolean;
  /** Statut technique Django is_staff (strictement issu du serveur, jamais déduit de identity_admin). */
  isTechnicalStaff: boolean;
  /** Indique que base_capabilities accorde des droits plateforme au-delà de is_staff (ex. is_superuser). */
  hasPlatformBasePrivileges: boolean;
}

export interface EffectiveRightsResolution {
  isActive: boolean;
  isComplete: boolean;
  unknownCatalogSlugs: string[];
  capabilities: Record<CapabilityKey, boolean>;
  sourcesByCapability: Record<CapabilityKey, RightSource[]>;
  governance: GovernanceStatus;
  sensitiveGranted: CapabilityDefinition[];
  contributingRoles: Array<{ slug: string; label: string; kind: "direct_role" | "group_role" }>;
}

function emptyCapabilityMap(): Record<CapabilityKey, boolean> {
  return {
    canSensitiveWrite: false,
    canManageFinance: false,
    canOperateCashbox: false,
    canSuperviseCashbox: false,
    canManageInventory: false,
    canOperateLogistics: false,
    canOverrideLogistics: false,
    canViewPayroll: false,
    canEditPayroll: false,
    canActivatePayroll: false,
    canViewAudit: false,
    canManageIdentity: false,
    canSuperAdminDelete: false,
  };
}

function emptySourcesMap(): Record<CapabilityKey, RightSource[]> {
  return {
    canSensitiveWrite: [],
    canManageFinance: [],
    canOperateCashbox: [],
    canSuperviseCashbox: [],
    canManageInventory: [],
    canOperateLogistics: [],
    canOverrideLogistics: [],
    canViewPayroll: [],
    canEditPayroll: [],
    canActivatePayroll: [],
    canViewAudit: [],
    canManageIdentity: [],
    canSuperAdminDelete: [],
  };
}

function roleDisplayName(slug: string, catalog: ApplicationRole[]): string {
  const role = catalog.find((r) => r.slug === slug);
  if (role?.name) return role.name;
  return ROLE_PRESENTATION_CATALOG[slug]?.title ?? slug;
}

/**
 * Calcule l'aperçu ou l'état des droits strictement à partir des capacités fournies par le serveur
 * (role.capabilities + user.base_capabilities + user.is_staff + user.is_active).
 * N'invente jamais de capacité côté frontend.
 */
export function resolveEffectiveRights(params: {
  selectedRoleSlugs: string[];
  groupRoleSlugs?: string[];
  catalog: ApplicationRole[];
  baseCapabilities?: Record<string, boolean>;
  isStaff?: boolean;
  isActive?: boolean;
}): EffectiveRightsResolution {
  const {
    selectedRoleSlugs,
    groupRoleSlugs = [],
    catalog,
    baseCapabilities = {},
    isStaff = false,
    isActive = true,
  } = params;

  const capabilities = emptyCapabilityMap();
  const sourcesByCapability = emptySourcesMap();
  const unknownCatalogSlugs: string[] = [];
  const contributingRoles: Array<{ slug: string; label: string; kind: "direct_role" | "group_role" }> = [];

  const allEffectiveSlugs = Array.from(new Set([...selectedRoleSlugs, ...groupRoleSlugs]));

  const hasPlatformBasePrivileges = Boolean(
    isActive &&
      CAPABILITY_DEFINITIONS.some(
        ({ key }) =>
          Boolean(baseCapabilities[key]) &&
          (!isStaff || !STAFF_BASE_CAPABILITY_KEYS.has(key)),
      ),
  );

  // 1. Base capabilities (from is_staff / is_superuser on server when account is active)
  if (isActive) {
    for (const { key } of CAPABILITY_DEFINITIONS) {
      if (baseCapabilities[key]) {
        capabilities[key] = true;
        if (isStaff && STAFF_BASE_CAPABILITY_KEYS.has(key)) {
          sourcesByCapability[key].push({
            kind: "technical_staff",
            label: "Statut technique (is_staff)",
          });
        } else {
          sourcesByCapability[key].push({
            kind: "platform_base",
            label: "Privilèges de plateforme (super-administrateur serveur)",
          });
        }
      }
    }
  }

  // 2. Direct & group roles from live server catalog
  const addRoleContribution = (slug: string, kind: "direct_role" | "group_role") => {
    const role = catalog.find((r) => r.slug === slug);
    const label = roleDisplayName(slug, catalog);
    contributingRoles.push({ slug, label, kind });
    if (!role || role.capabilities === undefined) {
      if (!unknownCatalogSlugs.includes(slug)) {
        unknownCatalogSlugs.push(slug);
      }
      return;
    }
    if (!isActive) return;
    for (const { key } of CAPABILITY_DEFINITIONS) {
      if (role.capabilities[key]) {
        capabilities[key] = true;
        sourcesByCapability[key].push({ kind, slug, label });
      }
    }
  };

  for (const slug of selectedRoleSlugs) {
    addRoleContribution(slug, "direct_role");
  }
  for (const slug of groupRoleSlugs) {
    addRoleContribution(slug, "group_role");
  }

  const hasBusinessManagement = isActive && allEffectiveSlugs.includes("owner_manager");
  const hasCollaboratorManagement = isActive && capabilities.canManageIdentity;
  const canAssignProtectedRoles =
    isActive && (Boolean(isStaff) || allEffectiveSlugs.includes("owner_manager") || hasPlatformBasePrivileges);

  const sensitiveGranted = CAPABILITY_DEFINITIONS.filter(
    (def) => def.sensitive && capabilities[def.key],
  );

  return {
    isActive,
    isComplete: unknownCatalogSlugs.length === 0,
    unknownCatalogSlugs,
    capabilities,
    sourcesByCapability,
    governance: {
      hasBusinessManagement,
      hasCollaboratorManagement,
      canAssignProtectedRoles,
      isTechnicalStaff: Boolean(isStaff),
      hasPlatformBasePrivileges,
    },
    sensitiveGranted,
    contributingRoles,
  };
}

export interface RightsDelta {
  added: Array<{ def: CapabilityDefinition; sources: RightSource[] }>;
  removed: Array<{ def: CapabilityDefinition; previousSources: RightSource[] }>;
  retainedViaOtherSource: Array<{
    def: CapabilityDefinition;
    removedSources: RightSource[];
    remainingSources: RightSource[];
  }>;
}

function sourceKey(source: RightSource): string {
  return `${source.kind}:${source.slug ?? source.label}`;
}

export function computeRightsDelta(
  before: EffectiveRightsResolution,
  after: EffectiveRightsResolution,
): RightsDelta {
  const added: RightsDelta["added"] = [];
  const removed: RightsDelta["removed"] = [];
  const retainedViaOtherSource: RightsDelta["retainedViaOtherSource"] = [];

  for (const def of CAPABILITY_DEFINITIONS) {
    const had = before.capabilities[def.key];
    const has = after.capabilities[def.key];
    const prevSources = before.sourcesByCapability[def.key];
    const nextSources = after.sourcesByCapability[def.key];

    if (!had && has) {
      added.push({ def, sources: nextSources });
    } else if (had && !has) {
      removed.push({ def, previousSources: prevSources });
    } else if (had && has) {
      const nextKeys = new Set(nextSources.map(sourceKey));
      const lostSources = prevSources.filter((src) => !nextKeys.has(sourceKey(src)));
      if (lostSources.length > 0 && nextSources.length > 0) {
        retainedViaOtherSource.push({
          def,
          removedSources: lostSources,
          remainingSources: nextSources,
        });
      }
    }
  }

  return { added, removed, retainedViaOtherSource };
}

export interface SavedRightsVerification {
  status: "verified" | "mismatch" | "partial";
  missingCapabilities: CapabilityDefinition[];
  unexpectedCapabilities: CapabilityDefinition[];
  missingRoleSlugs: string[];
  unexpectedRoleSlugs: string[];
  unverifiedContractNotes: string[];
}

export function verifySavedUserRights(
  expectedRoleSlugs: string[],
  expectedRights: EffectiveRightsResolution,
  savedUser: User,
): SavedRightsVerification {
  const savedRoleSlugs = savedUser.role_slugs ?? savedUser.assigned_role_slugs ?? [];
  const expectedSet = new Set(expectedRoleSlugs);
  const savedSet = new Set(savedRoleSlugs);

  const missingRoleSlugs = expectedRoleSlugs.filter((slug) => !savedSet.has(slug));
  const unexpectedRoleSlugs = savedRoleSlugs.filter((slug) => !expectedSet.has(slug));

  const missingCapabilities: CapabilityDefinition[] = [];
  const unexpectedCapabilities: CapabilityDefinition[] = [];
  const unverifiedContractNotes: string[] = [
    "Le serveur n’expose pas séparément le statut super-administrateur (is_superuser) ni le détail des catégories de rapports sur la fiche utilisateur ; seuls les rôles effectifs et les 13 capacités serveur sont comparés ici.",
  ];

  if (!savedUser.capabilities) {
    unverifiedContractNotes.unshift(
      "La réponse utilisateur ne contient pas l’objet capabilities : seuls les profils enregistrés ont pu être vérifiés.",
    );
    return {
      status: missingRoleSlugs.length > 0 || unexpectedRoleSlugs.length > 0 ? "mismatch" : "partial",
      missingCapabilities,
      unexpectedCapabilities,
      missingRoleSlugs,
      unexpectedRoleSlugs,
      unverifiedContractNotes,
    };
  }

  if (expectedRights.isComplete) {
    for (const def of CAPABILITY_DEFINITIONS) {
      const exp = expectedRights.capabilities[def.key];
      const act = Boolean(savedUser.capabilities[def.key]);
      if (exp && !act) missingCapabilities.push(def);
      if (!exp && act) unexpectedCapabilities.push(def);
    }
  } else {
    unverifiedContractNotes.unshift(
      `Certains profils (${expectedRights.unknownCatalogSlugs.join(", ")}) n’avaient pas de détail de capacités dans le catalogue avant enregistrement.`,
    );
  }

  const hasMismatch =
    missingRoleSlugs.length > 0 ||
    unexpectedRoleSlugs.length > 0 ||
    missingCapabilities.length > 0 ||
    unexpectedCapabilities.length > 0;

  return {
    status: hasMismatch ? "mismatch" : expectedRights.isComplete ? "verified" : "partial",
    missingCapabilities,
    unexpectedCapabilities,
    missingRoleSlugs,
    unexpectedRoleSlugs,
    unverifiedContractNotes,
  };
}

/**
 * Retourne la fiche de présentation enrichie d'un rôle avec comptage des utilisateurs réels.
 */
export function getRolePresentation(role: ApplicationRole, users: User[] = []): RolePresentationInfo {
  const slug = role.slug;
  const catalogEntry = ROLE_PRESENTATION_CATALOG[slug];

  const matchingUsers = users.filter((u) =>
    (u.assigned_role_slugs ?? u.role_slugs ?? []).includes(role.slug),
  );

  const memberNames = matchingUsers.map((u) => u.display_name || u.username);
  const memberCount = matchingUsers.length;

  const domainCapabilityKey: Record<string, CapabilityKey> = {
    "Confirmation & Contrats": "canSensitiveWrite",
    "Logistique & Entrepôt": "canOperateLogistics",
    "Caisse & Règlements": "canOperateCashbox",
    "Factures & Exports": "canManageFinance",
    "Accès & Paramètres": "canManageIdentity",
  };

  if (catalogEntry) {
    return {
      slug,
      memberCount,
      memberNames,
      ...catalogEntry,
      title: catalogEntry.title,
      summary: catalogEntry.summary,
      keyRights: [
        ...catalogEntry.actionExamples,
        "Les droits effectifs dépendent des capacités serveur attribuées au compte.",
      ],
      restrictions: [
        catalogEntry.keyLimit,
        "La fiche métier ne remplace pas les autorisations vérifiées par le serveur.",
      ],
      matrix: catalogEntry.matrix.map((row) => {
        const key = domainCapabilityKey[row.domain];
        if (key && role.capabilities !== undefined) {
          const allowed = Boolean(role.capabilities[key]);
          return {
            ...row,
            allowed,
            actionText: allowed
              ? "Capacité accordée par ce rôle (vérifiée par le catalogue serveur)"
              : "Capacité non accordée par ce rôle",
          };
        }
        return {
          ...row,
          allowed: role.capabilities ? null : row.allowed,
          actionText:
            role.capabilities
              ? "Consultez le résumé des droits effectifs du collaborateur"
              : row.actionText,
        };
      }),
    };
  }

  // Rôle personnalisé (créé par l'utilisateur) ou non répertorié
  const grantedFromCustom = role.capabilities
    ? CAPABILITY_DEFINITIONS.filter((def) => Boolean(role.capabilities?.[def.key]))
    : [];

  return {
    slug,
    title: role.name,
    shortLabel: role.name,
    subtitle: role.is_system_managed ? "Habilitation système standard" : "Rôle d'agence personnalisé",
    category: "personnalise",
    categoryLabel: role.is_system_managed ? "Système" : "Personnalisé",
    displayGroup: "complementary",
    displayOrder: 190,
    badgeClass: "border-slate-200 bg-slate-50 text-slate-700 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700",
    iconClass: "fa-shield-halved text-slate-600 dark:text-slate-400",
    iconBgClass: "bg-slate-500/10 border-slate-500/20",
    targetAudience: "Collaborateurs désignés par la direction selon la fiche de poste.",
    summary: role.description || "Rôle applicatif personnalisé sans capacité serveur sensible prédéfinie.",
    actionExamples:
      grantedFromCustom.length > 0
        ? grantedFromCustom.map((def) => def.label)
        : ["Profil personnalisé sans capacité serveur sensible supplémentaire"],
    keyLimit:
      grantedFromCustom.length > 0
        ? "Limité aux seules capacités renvoyées par le serveur pour ce profil."
        : "Sans capacité serveur associée, seuls les accès de base authentifiés s’appliquent.",
    keyRights: [
      ...(grantedFromCustom.length > 0
        ? grantedFromCustom.map((def) => def.label)
        : ["Aucune capacité serveur sensible associée par défaut"]),
      "Les droits effectifs dépendent des capacités attribuées au compte.",
    ],
    restrictions: [
      "Ne peut effectuer que les actions expressément autorisées par le serveur",
    ],
    matrix: [
      { domain: "Devis & Proformas", icon: "fa-file-lines", allowed: false, actionText: "Accès de base authentifié uniquement" },
      { domain: "Confirmation & Contrats", icon: "fa-lock", allowed: Boolean(role.capabilities?.canSensitiveWrite), actionText: role.capabilities?.canSensitiveWrite ? "Capacité accordée par ce rôle" : "Non autorisé par ce rôle" },
      { domain: "Logistique & Entrepôt", icon: "fa-truck-ramp-box", allowed: Boolean(role.capabilities?.canOperateLogistics), actionText: role.capabilities?.canOperateLogistics ? "Capacité accordée par ce rôle" : "Non autorisé par ce rôle" },
      { domain: "Caisse & Règlements", icon: "fa-cash-register", allowed: Boolean(role.capabilities?.canOperateCashbox), actionText: role.capabilities?.canOperateCashbox ? "Capacité accordée par ce rôle" : "Non autorisé par ce rôle" },
      { domain: "Factures & Exports", icon: "fa-file-invoice-dollar", allowed: Boolean(role.capabilities?.canManageFinance), actionText: role.capabilities?.canManageFinance ? "Capacité accordée par ce rôle" : "Non autorisé par ce rôle" },
      { domain: "Accès & Paramètres", icon: "fa-sliders", allowed: Boolean(role.capabilities?.canManageIdentity), actionText: role.capabilities?.canManageIdentity ? "Capacité accordée par ce rôle" : "Non autorisé par ce rôle" },
    ],
    memberCount,
    memberNames,
  };
}
