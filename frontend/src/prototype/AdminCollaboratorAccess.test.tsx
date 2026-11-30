import React from "react";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { describe, beforeEach, afterEach, it, expect, vi } from "vitest";
import AdminPage from "./AdminPage";
import { ApiError } from "../api";
import type { ApplicationRole, User } from "../types";
import {
  computeRightsDelta,
  groupAndSortRoles,
  resolveEffectiveRights,
  verifySavedUserRights,
} from "./rolePresentation";
import { getAccountProtection } from "./CollaboratorAccessComponents";

const fullCatalogRoles: ApplicationRole[] = [
  {
    id: "r-identity",
    name: "Administrateur des accès",
    slug: "identity_admin",
    description: "Gestion des comptes",
    is_system_managed: true,
    is_active: true,
    assignable: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    capabilities: { canManageIdentity: true },
  },
  {
    id: "r-cleaner",
    name: "Agent d'entretien",
    slug: "cleaner",
    description: "Nettoyage",
    is_system_managed: false,
    is_active: true,
    assignable: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    capabilities: {},
  },
  {
    id: "r-accountant",
    name: "Comptable",
    slug: "accountant",
    description: "Comptabilité",
    is_system_managed: false,
    is_active: true,
    assignable: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    capabilities: { canManageFinance: true, canViewPayroll: true, canActivatePayroll: true },
  },
  {
    id: "r-storekeeper",
    name: "Magasinier",
    slug: "storekeeper",
    description: "Stock",
    is_system_managed: false,
    is_active: true,
    assignable: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    capabilities: { canManageInventory: true, canOperateLogistics: true },
  },
  {
    id: "r-logistics",
    name: "Responsable logistique",
    slug: "logistics_manager",
    description: "Logistique",
    is_system_managed: false,
    is_active: true,
    assignable: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    capabilities: { canManageInventory: true, canOperateLogistics: true },
  },
  {
    id: "r-commercial",
    name: "Commercial",
    slug: "reservation_sensitive_operator",
    description: "Ventes",
    is_system_managed: true,
    is_active: true,
    assignable: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    capabilities: {
      canSensitiveWrite: true,
      canViewAudit: true,
      canOperateLogistics: true,
      canOperateCashbox: true,
    },
  },
  {
    id: "r-owner",
    name: "Gérant Métier",
    slug: "owner_manager",
    description: "Direction",
    is_system_managed: false,
    is_active: true,
    assignable: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    capabilities: {
      canManageIdentity: true,
      canViewPayroll: true,
      canEditPayroll: true,
      canActivatePayroll: true,
      canSensitiveWrite: true,
      canViewAudit: true,
      canManageInventory: true,
      canManageFinance: true,
      canOperateLogistics: true,
      canOperateCashbox: true,
      canSuperviseCashbox: true,
      canOverrideLogistics: true,
    },
  },
  {
    id: "r-custom",
    name: "Coordinateur Mariages",
    slug: "coordinateur_mariages",
    description: "Profil personnalisé",
    is_system_managed: false,
    is_active: true,
    assignable: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    capabilities: {},
  },
];

const baseUsers: User[] = [
  {
    id: "u-multi",
    username: "nina.stock",
    first_name: "Nina",
    last_name: "Stock",
    display_name: "Nina Stock",
    email: "nina@example.com",
    role_names: ["Magasinier", "Responsable logistique"],
    role_slugs: ["storekeeper", "logistics_manager"],
    assigned_role_slugs: ["storekeeper", "logistics_manager"],
    group_role_slugs: [],
    capabilities: { canManageInventory: true, canOperateLogistics: true },
    base_capabilities: {},
    is_active: true,
    is_staff: false,
    last_login: null,
    date_joined: "2026-01-01T00:00:00Z",
  },
];

const mockGetUsers = vi.fn();
const mockCreateUser = vi.fn();
const mockUpdateUser = vi.fn();
const mockResetUserPassword = vi.fn();
const mockGetRoles = vi.fn();
const mockCreateApplicationRole = vi.fn();
const mockGetNumberingSequences = vi.fn();
const mockConfigureNumberingSequence = vi.fn();
const mockGetIdentitySessions = vi.fn();
const mockRevokeDeviceSession = vi.fn();

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    getUsers: (...args: unknown[]) => mockGetUsers(...args),
    createUser: (...args: unknown[]) => mockCreateUser(...args),
    updateUser: (...args: unknown[]) => mockUpdateUser(...args),
    resetUserPassword: (...args: unknown[]) => mockResetUserPassword(...args),
    getApplicationRoles: (...args: unknown[]) => mockGetRoles(...args),
    createApplicationRole: (...args: unknown[]) => mockCreateApplicationRole(...args),
    getNumberingSequences: (...args: unknown[]) => mockGetNumberingSequences(...args),
    configureNumberingSequence: (...args: unknown[]) => mockConfigureNumberingSequence(...args),
    getIdentitySessions: (...args: unknown[]) => mockGetIdentitySessions(...args),
    revokeDeviceSession: (...args: unknown[]) => mockRevokeDeviceSession(...args),
  };
});

describe("Lot 1 — Pure server-truth rights resolution, separation & multi-source preservation", () => {
  it("sépare strictement identity_admin seul, is_staff seul, owner_manager et privilèges plateforme", () => {
    // 1. identity_admin alone (is_staff=false)
    const idAdminOnly = resolveEffectiveRights({
      selectedRoleSlugs: ["identity_admin"],
      catalog: fullCatalogRoles,
      isStaff: false,
      isActive: true,
    });
    expect(idAdminOnly.capabilities.canManageIdentity).toBe(true);
    expect(idAdminOnly.capabilities.canSensitiveWrite).toBe(false);
    expect(idAdminOnly.capabilities.canSuperAdminDelete).toBe(false);
    expect(idAdminOnly.governance.isTechnicalStaff).toBe(false);
    expect(idAdminOnly.governance.hasBusinessManagement).toBe(false);
    expect(idAdminOnly.governance.hasCollaboratorManagement).toBe(true);
    expect(idAdminOnly.governance.canAssignProtectedRoles).toBe(false);

    // 2. is_staff=true alone (no roles, 11 staff capabilities from backend base_capabilities)
    const staffOnly = resolveEffectiveRights({
      selectedRoleSlugs: [],
      catalog: fullCatalogRoles,
      baseCapabilities: {
        canManageIdentity: true,
        canViewPayroll: true,
        canEditPayroll: true,
        canActivatePayroll: true,
        canSensitiveWrite: true,
        canViewAudit: true,
        canManageInventory: true,
        canManageFinance: true,
        canOperateLogistics: true,
        canOperateCashbox: true,
        canSuperAdminDelete: true,
      },
      isStaff: true,
      isActive: true,
    });
    expect(staffOnly.governance.isTechnicalStaff).toBe(true);
    expect(staffOnly.governance.hasPlatformBasePrivileges).toBe(false);
    expect(staffOnly.capabilities.canSuperAdminDelete).toBe(true);
    expect(staffOnly.capabilities.canSuperviseCashbox).toBe(false);
    expect(staffOnly.capabilities.canOverrideLogistics).toBe(false);
    expect(staffOnly.sourcesByCapability.canSensitiveWrite[0]?.kind).toBe("technical_staff");

    // 3. Superuser detected via platform base_capabilities beyond is_staff
    const superuser = resolveEffectiveRights({
      selectedRoleSlugs: [],
      catalog: fullCatalogRoles,
      baseCapabilities: {
        canManageIdentity: true,
        canSuperviseCashbox: true,
        canOverrideLogistics: true,
        canSuperAdminDelete: true,
      },
      isStaff: true,
      isActive: true,
    });
    expect(superuser.governance.hasPlatformBasePrivileges).toBe(true);
    expect(superuser.sourcesByCapability.canSuperviseCashbox[0]?.kind).toBe("platform_base");
  });

  it("conserve un droit acquis par deux sources après le retrait d’une seule et le signale dans le delta", () => {
    const before = resolveEffectiveRights({
      selectedRoleSlugs: ["storekeeper", "logistics_manager"],
      catalog: fullCatalogRoles,
      isStaff: false,
      isActive: true,
    });
    const after = resolveEffectiveRights({
      selectedRoleSlugs: ["storekeeper"],
      catalog: fullCatalogRoles,
      isStaff: false,
      isActive: true,
    });
    const delta = computeRightsDelta(before, after);
    expect(delta.removed).toHaveLength(0);
    expect(delta.retainedViaOtherSource.map((d) => d.def.key)).toEqual([
      "canManageInventory",
      "canOperateLogistics",
    ]);
    expect(delta.retainedViaOtherSource[0].remainingSources[0].label).toBe("Magasinier");
    expect(after.capabilities.canOperateLogistics).toBe(true);
  });

  it("détecte un écart entre l’aperçu et les droits réellement enregistrés côté serveur", () => {
    const expected = resolveEffectiveRights({
      selectedRoleSlugs: ["accountant"],
      catalog: fullCatalogRoles,
      isStaff: false,
      isActive: true,
    });
    const savedMismatch: User = {
      ...baseUsers[0],
      role_slugs: ["accountant"],
      capabilities: { canManageFinance: false },
    };
    const verification = verifySavedUserRights(["accountant"], expected, savedMismatch);
    expect(verification.status).toBe("mismatch");
    expect(verification.missingCapabilities.map((c) => c.key)).toContain("canManageFinance");
  });

  it("ordonne les profils fréquents avant les complémentaires et les profils techniques", () => {
    const grouped = groupAndSortRoles(fullCatalogRoles);
    expect(grouped.map((g) => g.group)).toEqual(["frequent", "complementary", "technical"]);
    expect(grouped[0].roles[0].slug).toBe("reservation_sensitive_operator");
    expect(grouped[0].roles[1].slug).toBe("accountant");
    expect(grouped[2].roles[0].slug).toBe("identity_admin");
  });

  it("reproduit les protections auto-suspension et compte technique is_staff", () => {
    const ownerActor = {
      id: "u-owner",
      username: "gerant",
      display_name: "Gérant",
      email: "g@e.com",
      is_staff: false,
      roles: ["owner_manager"],
    };
    const selfTarget: User = { ...baseUsers[0], id: "u-owner", username: "gerant", is_staff: false };
    const staffTarget: User = { ...baseUsers[0], id: "u-staff", username: "root", is_staff: true };

    const selfProt = getAccountProtection(ownerActor, selfTarget);
    expect(selfProt.canSuspend).toBe(false);
    expect(selfProt.selfAdminLockReason).toContain("propre accès d’administration");

    const staffProt = getAccountProtection(ownerActor, staffTarget);
    expect(staffProt.canEdit).toBe(false);
    expect(staffProt.canResetPassword).toBe(false);
    expect(staffProt.canSuspend).toBe(false);
  });
});

describe("Lots 2, 3 & 4 — Parcours guidé, fiche collaborateur, delta, erreurs champ et récupération", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetUsers.mockResolvedValue(baseUsers);
    mockGetRoles.mockResolvedValue(fullCatalogRoles);
    mockGetNumberingSequences.mockResolvedValue([]);
    mockGetIdentitySessions.mockResolvedValue({
      total_active_sessions: 0,
      users_with_concurrent_sessions: [],
      results: [],
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("Lot 2: affiche la limite Comptable, les rôles indisponibles et ouvre la fiche vérifiée après création", async () => {
    const createdUser: User = {
      id: "u-new-compta",
      username: "paul.compta",
      first_name: "Paul",
      last_name: "Compta",
      display_name: "Paul Compta",
      email: "paul@example.com",
      role_names: ["Comptable"],
      role_slugs: ["accountant"],
      assigned_role_slugs: ["accountant"],
      group_role_slugs: [],
      capabilities: { canManageFinance: true, canViewPayroll: true, canActivatePayroll: true },
      base_capabilities: {},
      is_active: true,
      is_staff: false,
      last_login: null,
      date_joined: "2026-06-01T10:00:00Z",
    };
    mockCreateUser.mockResolvedValue(createdUser);

    render(<AdminPage onNavigate={vi.fn()} />);
    await screen.findByText("Nina Stock");

    fireEvent.click(screen.getByRole("button", { name: /Nouveau Collaborateur/i }));
    const dialog = screen.getByRole("dialog");

    // Unavailable protected role is disabled and explains why
    const identityCheckbox = within(dialog).getByRole("checkbox", { name: /Administrateur des Accès/i });
    expect(identityCheckbox).toBeDisabled();
    expect(dialog).toHaveTextContent("profil protégé réservé à un Gérant Métier");

    // Select Accountant
    fireEvent.change(within(dialog).getByPlaceholderText("Ex: Jean"), { target: { value: "Paul" } });
    fireEvent.change(within(dialog).getByPlaceholderText("Ex: Dupont"), { target: { value: "Compta" } });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Comptable/i }));

    const summary = within(dialog).getByLabelText("Résumé des droits");
    expect(summary).toHaveTextContent("Aperçu avant enregistrement");
    expect(summary).toHaveTextContent("Limite clé du profil Comptable : peut facturer et valider la paie, mais ne peut ni signer un contrat");
    expect(summary).toHaveTextContent("Non autorisé : Confirmer les réservations, signer les contrats");

    fireEvent.click(within(dialog).getByRole("button", { name: /Créer le collaborateur/i }));

    // Confirmation banner with direct access to CollaboratorDetailSheet
    const openSheetBtn = await screen.findByRole("button", { name: /Ouvrir la fiche du collaborateur/i });
    fireEvent.click(openSheetBtn);

    const sheet = screen.getByRole("dialog");
    expect(sheet).toHaveTextContent("Fiche collaborateur — Paul Compta");
    expect(sheet).toHaveTextContent("Droits vérifiés après enregistrement");
    expect(sheet).toHaveTextContent("Vérification serveur réussie");
  });

  it("Lot 3: montre les droits conservés via une autre source à l’édition et signale le retrait du dernier rôle", async () => {
    render(<AdminPage onNavigate={vi.fn()} />);
    await screen.findByText("Nina Stock");

    fireEvent.click(screen.getByRole("button", { name: /Profil & droits/i }));
    const dialog = screen.getByRole("dialog");

    // Uncheck logistics_manager while keeping storekeeper -> capabilities retained via storekeeper
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Responsable Logistique/i }));
    const deltaBox = within(dialog).getByLabelText("Impact des changements de rôles");
    expect(deltaBox).toHaveTextContent("Droits conservés via une autre source");
    expect(deltaBox).toHaveTextContent("conservé via Magasinier");

    // Now uncheck storekeeper too -> warning about removing last role
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Magasinier/i }));
    expect(dialog).toHaveTextContent("Retrait du dernier profil : le compte restera actif avec les accès de base");
  });

  it("Lot 4: rattache l’erreur identifiant déjà pris au champ, place le focus dessus et conserve le reste de la saisie", async () => {
    mockCreateUser.mockRejectedValueOnce(
      new ApiError("username: Cet identifiant est déjà utilisé.", 400, {
        username: ["Cet identifiant est déjà utilisé."],
      }),
    );

    render(<AdminPage onNavigate={vi.fn()} />);
    await screen.findByText("Nina Stock");

    fireEvent.click(screen.getByRole("button", { name: /Nouveau Collaborateur/i }));
    const dialog = screen.getByRole("dialog");

    fireEvent.change(within(dialog).getByPlaceholderText("Ex: Jean"), { target: { value: "Marc" } });
    fireEvent.change(within(dialog).getByPlaceholderText("Ex: Dupont"), { target: { value: "Test" } });
    fireEvent.change(within(dialog).getByPlaceholderText("jean.dupont@entreprise.com"), { target: { value: "marc@example.com" } });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Comptable/i }));

    fireEvent.click(within(dialog).getByRole("button", { name: /Créer le collaborateur/i }));

    const usernameInput = within(dialog).getByPlaceholderText("ex: jean.dupont");
    await waitFor(() => {
      expect(usernameInput).toHaveAttribute("aria-invalid", "true");
      expect(usernameInput).toHaveFocus();
    });
    expect(within(dialog).getByText("Cet identifiant est déjà utilisé.")).toBeInTheDocument();
    // Preserved inputs
    expect(within(dialog).getByPlaceholderText("Ex: Jean")).toHaveValue("Marc");
    expect(within(dialog).getByPlaceholderText("jean.dupont@entreprise.com")).toHaveValue("marc@example.com");
    expect(within(dialog).getByRole("checkbox", { name: /Comptable/i })).toBeChecked();
  });

  it("Lot 4: empêche le double-clic et permet de vérifier si le compte existe après une erreur réseau incertaine", async () => {
    let rejectCreate!: (err: Error) => void;
    mockCreateUser.mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          rejectCreate = reject;
        }),
    );

    render(<AdminPage onNavigate={vi.fn()} />);
    await screen.findByText("Nina Stock");

    fireEvent.click(screen.getByRole("button", { name: /Nouveau Collaborateur/i }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByPlaceholderText("ex: jean.dupont"), { target: { value: "reseau.test" } });

    const submitBtn = within(dialog).getByRole("button", { name: /Créer le collaborateur/i });
    fireEvent.click(submitBtn);
    fireEvent.click(submitBtn);
    expect(mockCreateUser).toHaveBeenCalledTimes(1);

    // Simulate lost network response after server already persisted the user
    mockGetUsers.mockResolvedValueOnce([
      ...baseUsers,
      {
        ...baseUsers[0],
        id: "u-reseau",
        username: "reseau.test",
        display_name: "Réseau Test",
        role_names: [],
        role_slugs: [],
        assigned_role_slugs: [],
        capabilities: {},
      },
    ]);
    rejectCreate(new TypeError("Failed to fetch"));

    const checkBtn = await within(dialog).findByRole("button", {
      name: /Vérifier si le compte existe déjà/i,
    });
    fireEvent.click(checkBtn);

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(screen.getByText(/Le compte @reseau\.test a bien été créé/i)).toBeInTheDocument();
  });

  it("Lot 4: affiche un refus serveur 403 et rafraîchit le catalogue des profils", async () => {
    mockCreateUser.mockRejectedValueOnce(
      new ApiError("Vous n'êtes pas autorisé à attribuer ce rôle protégé.", 403),
    );

    render(<AdminPage onNavigate={vi.fn()} />);
    await screen.findByText("Nina Stock");
    const rolesCallsBefore = mockGetRoles.mock.calls.length;

    fireEvent.click(screen.getByRole("button", { name: /Nouveau Collaborateur/i }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByPlaceholderText("ex: jean.dupont"), { target: { value: "refus.test" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /Créer le collaborateur/i }));

    await waitFor(() => {
      expect(dialog).toHaveTextContent("Refus du serveur selon vos droits actuels");
      expect(mockGetRoles.mock.calls.length).toBeGreaterThan(rolesCallsBefore);
    });
  });

  it("Lot 4: rattache une erreur de similarité mot de passe (et new_password) au champ mot de passe sans détourner vers username", async () => {
    mockCreateUser.mockRejectedValueOnce(
      new ApiError("Le mot de passe est trop similaire au nom d'utilisateur.", 400),
    );

    render(<AdminPage onNavigate={vi.fn()} />);
    await screen.findByText("Nina Stock");

    fireEvent.click(screen.getByRole("button", { name: /Nouveau Collaborateur/i }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByPlaceholderText("ex: jean.dupont"), { target: { value: "sim.test" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /Créer le collaborateur/i }));

    const pwInput = within(dialog).getByLabelText(/Mot de passe initial/i);
    const usernameInput = within(dialog).getByPlaceholderText("ex: jean.dupont");
    await waitFor(() => {
      expect(pwInput).toHaveAttribute("aria-invalid", "true");
      expect(pwInput).toHaveFocus();
    });
    expect(usernameInput).toHaveAttribute("aria-invalid", "false");
    fireEvent.click(within(dialog).getByRole("button", { name: /Annuler/i }));

    // Also test Reset Password with backend `new_password` field error
    mockResetUserPassword.mockRejectedValueOnce(
      new ApiError("new_password: Ce mot de passe est trop courant.", 400, {
        new_password: ["Ce mot de passe est trop courant."],
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: /Mot de passe/i }));
    const resetDlg = screen.getByRole("dialog");
    fireEvent.click(within(resetDlg).getByRole("button", { name: /Mettre à jour le mot de passe/i }));
    const resetInput = within(resetDlg).getByLabelText(/Nouveau mot de passe/i);
    await waitFor(() => {
      expect(resetInput).toHaveAttribute("aria-invalid", "true");
      expect(resetInput).toHaveFocus();
    });
    expect(within(resetDlg).getByText("Ce mot de passe est trop courant.")).toBeInTheDocument();
  });

  it("Lot 4: sur session expirée 401, ne relance pas fetchRoles/fetchUsers redondants", async () => {
    mockCreateUser.mockRejectedValueOnce(new ApiError("Authentication credentials were not provided.", 401));

    render(<AdminPage onNavigate={vi.fn()} />);
    await screen.findByText("Nina Stock");
    const rolesCallsBefore = mockGetRoles.mock.calls.length;
    const usersCallsBefore = mockGetUsers.mock.calls.length;

    fireEvent.click(screen.getByRole("button", { name: /Nouveau Collaborateur/i }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByPlaceholderText("ex: jean.dupont"), { target: { value: "exp.test" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /Créer le collaborateur/i }));

    await waitFor(() => {
      expect(dialog).toHaveTextContent("Votre session a expiré");
    });
    expect(mockGetRoles.mock.calls.length).toBe(rolesCallsBefore);
    expect(mockGetUsers.mock.calls.length).toBe(usersCallsBefore);
  });

  it("Lot 3: n’affiche aucun faux delta à l’ouverture de l’édition pour un compte ayant un rôle hérité par groupe", async () => {
    mockGetUsers.mockResolvedValue([
      {
        ...baseUsers[0],
        id: "u-group",
        username: "groupe.user",
        display_name: "Groupe User",
        role_names: ["Magasinier"],
        role_slugs: ["storekeeper"],
        assigned_role_slugs: [],
        group_role_slugs: ["storekeeper"],
        capabilities: { canManageInventory: true, canOperateLogistics: true },
      },
    ]);

    render(<AdminPage onNavigate={vi.fn()} />);
    await screen.findByText("Groupe User");

    fireEvent.click(screen.getByRole("button", { name: /Profil & droits/i }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).queryByLabelText("Impact des changements de rôles")).not.toBeInTheDocument();
  });

  it("Lot 4: empêche les doubles clics sur Suspendre tant que la requête est en cours", async () => {
    let resolveToggle!: (u: User) => void;
    mockUpdateUser.mockImplementationOnce(
      () =>
        new Promise<User>((resolve) => {
          resolveToggle = resolve;
        }),
    );

    render(<AdminPage onNavigate={vi.fn()} />);
    await screen.findByText("Nina Stock");

    const suspendBtn = screen.getByRole("button", { name: /Suspendre/i });
    fireEvent.click(suspendBtn);
    fireEvent.click(suspendBtn);
    expect(mockUpdateUser).toHaveBeenCalledTimes(1);

    resolveToggle({ ...baseUsers[0], is_active: false });
    await waitFor(() => expect(suspendBtn).toBeEnabled());
  });

  it("Lot 1 (rendu): affiche clairement Capacités de plateforme (observées vs non observées) et l’impossibilité de vérifier le statut super-administrateur", async () => {
    const superUserRecord: User = {
      ...baseUsers[0],
      id: "u-super",
      username: "root.super",
      display_name: "Root Super",
      role_names: [],
      role_slugs: [],
      assigned_role_slugs: [],
      group_role_slugs: [],
      is_staff: true,
      is_active: true,
      base_capabilities: {
        canManageIdentity: true,
        canSensitiveWrite: true,
        canSuperAdminDelete: true,
        canSuperviseCashbox: true,
        canOverrideLogistics: true,
      },
      capabilities: {
        canManageIdentity: true,
        canSensitiveWrite: true,
        canSuperAdminDelete: true,
        canSuperviseCashbox: true,
        canOverrideLogistics: true,
      },
    };
    const staffOnlyRecord: User = {
      ...baseUsers[0],
      id: "u-staff",
      username: "tech.staff",
      display_name: "Tech Staff",
      role_names: [],
      role_slugs: [],
      assigned_role_slugs: [],
      group_role_slugs: [],
      is_staff: true,
      is_active: true,
      base_capabilities: {
        canManageIdentity: true,
        canSensitiveWrite: true,
        canSuperAdminDelete: true,
      },
      capabilities: {
        canManageIdentity: true,
        canSensitiveWrite: true,
        canSuperAdminDelete: true,
      },
    };
    mockGetUsers.mockResolvedValue([superUserRecord, staffOnlyRecord]);

    render(<AdminPage onNavigate={vi.fn()} />);
    await screen.findByText("Root Super");

    // 1. Open verified sheet for account with extra platform base capabilities
    const superRow = screen.getByText("Root Super").closest("tr")!;
    fireEvent.click(within(superRow).getByRole("button", { name: /^Fiche$/i }));
    const superSheet = screen.getByRole("dialog");
    expect(superSheet).toHaveTextContent("Droits vérifiés après enregistrement");
    const superPlatformCard = within(superSheet)
      .getByText("Capacités de plateforme")
      .closest("div")?.parentElement;
    expect(superPlatformCard).toHaveTextContent("Capacités supplémentaires observées");
    expect(superPlatformCard).toHaveTextContent("Le statut exact de super-administrateur ne peut pas être vérifié depuis cette fiche");
    expect(superSheet).toHaveTextContent("Source : Capacités de plateforme (capacités supplémentaires observées)");
    expect(superSheet).toHaveTextContent("Source : Statut technique (is_staff)");
    fireEvent.click(within(superSheet).getByRole("button", { name: /Fermer la fiche/i }));

    // 2. Open verified sheet for is_staff only (no extra platform capabilities observed)
    const staffRow = screen.getByText("Tech Staff").closest("tr")!;
    fireEvent.click(within(staffRow).getByRole("button", { name: /^Fiche$/i }));
    const staffSheet = screen.getByRole("dialog");
    const staffPlatformCard = within(staffSheet)
      .getByText("Capacités de plateforme")
      .closest("div")?.parentElement;
    expect(staffPlatformCard).toHaveTextContent("Aucune observée");
    expect(staffPlatformCard).toHaveTextContent("Le statut exact de super-administrateur ne peut pas être vérifié depuis cette fiche");
  });
});
