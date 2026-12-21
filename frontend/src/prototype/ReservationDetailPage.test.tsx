import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { describe, beforeEach, afterEach, it, expect, vi } from 'vitest';
import ReservationDetailPage from './ReservationDetailPage';
import type { ReservationDraft, Customer } from '../types';

/* ── mock data ──────────────────────────────────────────────────── */

const MOCK_DRAFT: ReservationDraft = {
  id: 'draft-loc-089',
  public_reference: 'LOC-2026-0089',
  status: 'draft',
  customer_id: 'CUST-001',
  customer_display_name: 'Rakoto Andry',
  start_at: '2026-06-14T09:00:00Z',
  end_at: '2026-06-16T12:00:00Z',
  notes: 'Location chaises pour mariage',
  subtotal_amount: '550000.00',
  delivery_fee: '50000.00',
  discount_amount: '20000.00',
  discount_reason: 'Remise commerciale validée',
  total_amount: '580000.00',
  contract_signed_at: null,
  contract_signed_by_id: null,
  required_deposit_received_at: null,
  required_deposit_received_by_id: null,
  confirmed_at: null,
  confirmed_by_id: null,
  cancelled_at: null,
  cancelled_by_id: null,
  lines: [
    { id: 'l1', inventory_item_id: 'ITEM-01', inventory_item_name: 'Chaise Napoleon', inventory_item_kind: 'article', quantity: 100, unit_rental_price: '5000.00', notes: '' },
    { id: 'l2', inventory_item_id: 'ITEM-02', inventory_item_name: 'Table rectangulaire', inventory_item_kind: 'article', quantity: 10, unit_rental_price: '5000.00', notes: '' },
  ],
  created_at: '2026-06-01T10:00:00Z',
  updated_at: '2026-06-01T10:00:00Z',
};

const MOCK_CUSTOMER: Customer = {
  id: 'CUST-001',
  display_name: 'Rakoto Andry',
  lifecycle_status: 'client',
  party_type: 'individual',
  email: 'rakoto@example.com',
  phone: '+261 34 000 0000',
  address: 'Antananarivo',
  notes: '',
  is_active: true,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  is_deleted: false,
  deleted_at: null,
  created_by: null,
  updated_by: null,
};

/* ── mock api module ────────────────────────────────────────────── */

const mockGetReservationDraft = vi.fn();
const mockGetCustomer = vi.fn();
const mockGetReservationDraftDocumentInstances = vi.fn();
const mockMarkReservationDraftContractSigned = vi.fn();
const mockConfirmReservationDraft = vi.fn();
const mockGetPayments = vi.fn();
const mockRecordConfirmedDeposit = vi.fn();
const mockGetLifecycle = vi.fn();
const mockCreateReservationDraftAmendment = vi.fn();
const mockGetInventoryItems = vi.fn();
const mockUpdateReservationDraftPublicReference = vi.fn();
const mockCreateReservationDraftDocumentInstance = vi.fn();
const mockGenerateReservationDraftDocumentInstance = vi.fn();
const mockGenerateReservationDraftDocumentInstancePdf = vi.fn();
const mockGetReturnOperations = vi.fn();
const mockCreateReturnOperation = vi.fn();
const mockValidateReturnOperation = vi.fn();
const mockGetDamageLossSettlements = vi.fn();
const mockGetDamageLossSettlementExecutions = vi.fn();
const mockCreateDamageLossSettlement = vi.fn();
const mockValidateDamageLossSettlement = vi.fn();

const versionedAmendments = vi.hoisted(() => ({
  mode: "legacy",
  prepare: vi.fn(),
}));

vi.mock('../api', () => ({
  getPreconfirmationRevision: async () => ({ eligible: false, previous_document_id: null, lines: [], proposals: [] }),
  getContractWorkflow: async () => ({ amendment_mode: versionedAmendments.mode, initial_proposal_enabled: false }),
  prepareContractAmendment: versionedAmendments.prepare,
  getReservationDraft: (...args: any[]) => mockGetReservationDraft(...args),
  getCustomer: (...args: any[]) => mockGetCustomer(...args),
  getReservationDraftDocumentInstances: (...args: any[]) => mockGetReservationDraftDocumentInstances(...args),
  markReservationDraftContractSigned: (...args: any[]) => mockMarkReservationDraftContractSigned(...args),
  confirmReservationDraft: (...args: any[]) => mockConfirmReservationDraft(...args),
  getPayments: (...args: any[]) => mockGetPayments(...args),
  recordConfirmedDeposit: (...args: any[]) => mockRecordConfirmedDeposit(...args),
  getReservationDraftLifecycle: (...args: any[]) => mockGetLifecycle(...args),
  createReservationDraftAmendment: (...args: any[]) => mockCreateReservationDraftAmendment(...args),
  getInventoryItems: (...args: any[]) => mockGetInventoryItems(...args),
  updateReservationDraftPublicReference: (...args: any[]) => mockUpdateReservationDraftPublicReference(...args),
  createReservationDraftDocumentInstance: (...args: any[]) => mockCreateReservationDraftDocumentInstance(...args),
  generateReservationDraftDocumentInstance: (...args: any[]) => mockGenerateReservationDraftDocumentInstance(...args),
  generateReservationDraftDocumentInstancePdf: (...args: any[]) => mockGenerateReservationDraftDocumentInstancePdf(...args),
  getReturnOperations: (...args: any[]) => mockGetReturnOperations(...args),
  createReturnOperation: (...args: any[]) => mockCreateReturnOperation(...args),
  validateReturnOperation: (...args: any[]) => mockValidateReturnOperation(...args),
  getDamageLossSettlements: (...args: any[]) => mockGetDamageLossSettlements(...args),
  getDamageLossSettlementExecutions: (...args: any[]) => mockGetDamageLossSettlementExecutions(...args),
  createDamageLossSettlement: (...args: any[]) => mockCreateDamageLossSettlement(...args),
  validateDamageLossSettlement: (...args: any[]) => mockValidateDamageLossSettlement(...args),
}));

vi.mock('../DocumentArtifactPreviewPanel', () => ({
  default: () => <div data-testid="artifact-preview">Preview Panel</div>,
}));

vi.mock('../DocumentLiveEditorModal', () => ({
  default: ({ isOpen, onClose, title, templateKey, documentInstanceId }: any) =>
    isOpen ? (
      <div data-testid="live-editor-modal" data-doc-id={documentInstanceId} data-template={templateKey}>
        <h3>{title}</h3>
        <button onClick={onClose}>Fermer éditeur</button>
      </div>
    ) : null,
}));

/* ── helper: wait for the draft page to load ────────────────────── */

async function waitForDraftLoad() {
  await waitFor(() => {
    expect(screen.getByText('Rakoto Andry')).toBeInTheDocument();
  });
}

/* ── tests ──────────────────────────────────────────────────────── */

describe('ReservationDetailPage', () => {
  beforeEach(() => {
    versionedAmendments.mode = "legacy";
    vi.resetAllMocks();
    mockGetReservationDraft
      .mockResolvedValueOnce(MOCK_DRAFT)
      .mockResolvedValue({
        ...MOCK_DRAFT,
        contract_signed_at: '2026-07-01T10:00:00Z',
        required_deposit_received_at: '2026-07-02T10:00:00Z',
      });
    mockGetCustomer.mockResolvedValue(MOCK_CUSTOMER);
    mockGetReservationDraftDocumentInstances.mockResolvedValue([]);
    mockGetPayments.mockResolvedValue([]);
    mockGetReturnOperations.mockResolvedValue([]);
    mockGetDamageLossSettlements.mockResolvedValue([]);
    mockGetDamageLossSettlementExecutions.mockResolvedValue([]);
    mockGetInventoryItems.mockResolvedValue([
      { id: 'ITEM-01', name: 'Chaise Napoleon', kind: 'article', rental_price: '5000.00', breakage_price: '30000.00' },
      { id: 'ITEM-02', name: 'Table rectangulaire', kind: 'article', rental_price: '5000.00', breakage_price: '50000.00' },
    ]);
    mockRecordConfirmedDeposit.mockResolvedValue({ payment: { id: 'payment-deposit-1' }, replayed: false });
    mockGetLifecycle.mockResolvedValue({
      domain: 'titan',
      dossier_id: MOCK_DRAFT.id,
      public_reference: MOCK_DRAFT.public_reference,
      status: 'draft',
      next_action: 'sign_contract',
      blockers: ['contract_signature_required'],
      owner_id: null,
      steps: [{ key: 'contract', label: 'Contrat signé', status: 'pending', occurred_at: null }],
    });
    mockMarkReservationDraftContractSigned.mockResolvedValue({
      status: 'draft',
      public_reference: 'LOC-2026-0089',
      reservation_draft: { ...MOCK_DRAFT, contract_signed_at: '2026-07-01T10:00:00Z' },
    });
    mockConfirmReservationDraft.mockResolvedValue({
      status: 'confirmed',
      public_reference: 'LOC-2026-0089',
      reservation_draft: {
        ...MOCK_DRAFT,
        status: 'confirmed',
        contract_signed_at: '2026-07-01T10:00:00Z',
        required_deposit_received_at: '2026-07-02T10:00:00Z',
        confirmed_at: '2026-07-03T10:00:00Z',
      },
      blocked_item_count: 0,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('shows contract generation prerequisite when contract is absent and sign guidance once generated (UX-02)', async () => {
    const { unmount } = render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    expect(screen.getByRole('heading', { name: /parcours opérationnel/i })).toBeInTheDocument();
    expect(screen.getByText(/générer le contrat officiel \(préalable à la signature\)/i)).toBeInTheDocument();
    expect(mockGetLifecycle).toHaveBeenCalledWith(MOCK_DRAFT.id);
    unmount();

    mockGetReservationDraft.mockResolvedValueOnce(MOCK_DRAFT);
    mockGetReservationDraftDocumentInstances.mockResolvedValue([
      {
        id: 'doc-contract-1',
        template_key: 'titan.material_contract.v1',
        status: 'generated',
        template_label: 'Contrat Titan',
      },
    ]);
    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();
    expect(screen.getByText(/faire signer le contrat/i)).toBeInTheDocument();
  });

  it('1. Préparation Titan: redirects quantity entry to the persisted preparation workflow', async () => {
    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    fireEvent.click(screen.getByRole('button', { name: /^Préparation$/i }));

    expect(await screen.findAllByText('À renseigner dans la préparation réelle')).toHaveLength(2);
    expect(screen.queryAllByRole('spinbutton')).toHaveLength(0);
  });

  it('2. Retour Titan: redirects quantity and condition entry to the persisted return workflow', async () => {
    const mockNav = vi.fn();
    render(<ReservationDetailPage onNavigate={mockNav} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    fireEvent.click(screen.getByRole('button', { name: /Retour \/ Restitution/i }));

    expect(screen.getByText("Retour & Restitution du Matériel Titan")).toBeInTheDocument();
    const logisticsBtn = screen.getByRole('button', { name: /Ouvrir dans Retours logistiques/i });
    expect(logisticsBtn).toBeInTheDocument();
    fireEvent.click(logisticsBtn);
    expect(mockNav).toHaveBeenCalledWith("logistics-returns", "titan:draft-loc-089");
  });

  it('3. Actions: contract-signed, deposit-received, confirm buttons appear in sequence', async () => {
    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    // Initially: only "Marquer contrat signé" should appear
    const contractBtn = screen.getAllByRole('button', { name: /Marquer contrat signé/i })[0];
    expect(contractBtn).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Enregistrer et confirmer l'acompte/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Confirmer la réservation/i })).not.toBeInTheDocument();

    // Click contract signed
    fireEvent.click(contractBtn);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Enregistrer et confirmer l'acompte/i })).toBeInTheDocument();
    });
    expect(mockMarkReservationDraftContractSigned).toHaveBeenCalledWith('draft-loc-089');

    // Click deposit received
    fireEvent.change(screen.getByLabelText(/Montant de l'acompte/i), { target: { value: '250000' } });
    fireEvent.click(screen.getByRole('button', { name: /Enregistrer et confirmer l'acompte/i }));
    await waitFor(() => {
      expect(screen.getAllByRole('button', { name: /Confirmer la réservation/i })[0]).toBeInTheDocument();
    });
    expect(mockRecordConfirmedDeposit).toHaveBeenCalledWith(expect.objectContaining({
      reservation_draft: 'draft-loc-089',
      amount: '250000.00',
      idempotency_key: expect.any(String),
    }));

    // Click confirm
    fireEvent.click(screen.getAllByRole('button', { name: /Confirmer la réservation/i })[0]);
    await waitFor(() => {
      // After confirmation, status is 'confirmed', no more action buttons
      expect(screen.queryAllByRole('button', { name: /Marquer contrat signé/i })).toHaveLength(0);
      expect(screen.queryByRole('button', { name: /Enregistrer et confirmer l'acompte/i })).not.toBeInTheDocument();
      expect(screen.queryAllByRole('button', { name: /Confirmer la réservation/i })).toHaveLength(0);
    });
    expect(mockConfirmReservationDraft).toHaveBeenCalledWith('draft-loc-089');
  });

  it("reprend l'enregistrement d'acompte Titan avec la même clé après une erreur réseau", async () => {
    const signedDraft = {
      ...MOCK_DRAFT,
      contract_signed_at: '2026-07-01T10:00:00Z',
    };
    mockGetReservationDraft.mockReset().mockResolvedValue({
      ...signedDraft,
      required_deposit_received_at: '2026-07-02T10:00:00Z',
    });
    mockGetReservationDraft.mockResolvedValueOnce(signedDraft);
    mockRecordConfirmedDeposit.mockReset()
      .mockRejectedValueOnce(new Error('Réseau indisponible'))
      .mockResolvedValueOnce({ payment: { id: 'payment-deposit-1' }, replayed: true });

    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    fireEvent.change(screen.getByLabelText(/Montant de l'acompte/i), { target: { value: '250000' } });
    fireEvent.click(screen.getByRole('button', { name: /Enregistrer et confirmer l'acompte/i }));
    await waitFor(() => expect(screen.getByText('Réseau indisponible')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Enregistrer et confirmer l'acompte/i }));
    await waitFor(() => expect(mockRecordConfirmedDeposit).toHaveBeenCalledTimes(2));

    expect(mockRecordConfirmedDeposit.mock.calls[1][0].idempotency_key)
      .toBe(mockRecordConfirmedDeposit.mock.calls[0][0].idempotency_key);
    expect(screen.getByText(/repris sans doublon/i)).toBeInTheDocument();
  });

  it("conserve la clé d'acompte quand le rechargement après écriture échoue", async () => {
    const signedDraft = {
      ...MOCK_DRAFT,
      contract_signed_at: '2026-07-01T10:00:00Z',
    };
    mockGetReservationDraft.mockReset()
      .mockResolvedValueOnce(signedDraft)
      .mockRejectedValueOnce(new Error('Lecture indisponible'))
      .mockResolvedValue({
        ...signedDraft,
        required_deposit_received_at: '2026-07-02T10:00:00Z',
      });
    mockRecordConfirmedDeposit.mockReset()
      .mockResolvedValue({ payment: { id: 'payment-deposit-1' }, replayed: true });

    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    fireEvent.change(screen.getByLabelText(/Montant de l'acompte/i), { target: { value: '250000' } });
    fireEvent.click(screen.getByRole('button', { name: /Enregistrer et confirmer l'acompte/i }));
    await waitFor(() => expect(screen.getByText('Lecture indisponible')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Enregistrer et confirmer l'acompte/i }));
    await waitFor(() => expect(mockRecordConfirmedDeposit).toHaveBeenCalledTimes(2));

    expect(mockRecordConfirmedDeposit.mock.calls[1][0].idempotency_key)
      .toBe(mockRecordConfirmedDeposit.mock.calls[0][0].idempotency_key);
  });

  it('affiche les avertissements contractuels Titan sans bloquer le dossier', async () => {
    mockGetReservationDraftDocumentInstances.mockResolvedValue([
      {
        id: 'contract-1',
        template_key: 'titan.material_contract.v1',
        contract_warnings: [
          {
            code: 'missing_customer_birth_date',
            message: 'La date de naissance du client est à compléter.',
          },
        ],
      },
    ]);

    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    expect(screen.getByText('Informations contractuelles à compléter')).toBeInTheDocument();
    expect(screen.getByText('La date de naissance du client est à compléter.')).toBeInTheDocument();
    expect(screen.getByText('Le contrat reste générable. Complétez ces informations dès que possible.')).toBeInTheDocument();
  });

  it('affiche les avertissements contractuels backend { field, label } sans erreur console React key', async () => {
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    try {
      mockGetReservationDraftDocumentInstances.mockResolvedValue([
        {
          id: 'contract-2',
          template_key: 'titan.material_contract.v1',
          contract_warnings: [
            { field: 'customer_address', label: 'Adresse ou siège social' },
            { field: 'customer_birth_date', label: 'Date de naissance' },
          ],
        },
      ]);

      render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
      await waitForDraftLoad();

      expect(screen.getByText('Adresse ou siège social')).toBeInTheDocument();
      expect(screen.getByText('Date de naissance')).toBeInTheDocument();
      const keyWarnings = consoleErrorSpy.mock.calls.filter((args) =>
        args.some((arg) => typeof arg === 'string' && arg.includes('unique "key" prop')),
      );
      expect(keyWarnings).toHaveLength(0);
    } finally {
      consoleErrorSpy.mockRestore();
    }
  });

  it('4. Loading then draft rendered: customer name and dates visible', async () => {
    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);

    // Should show loading first
    expect(screen.getByText(/Chargement/)).toBeInTheDocument();

    // Then show the content
    await waitForDraftLoad();
    expect(screen.getAllByText(/LOC-2026-0089/).length).toBeGreaterThan(0);
  });

  it('affiche le détail commercial persisté par le serveur', async () => {
    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    const totalLabel = screen.getByText('Total TTC');
    expect(totalLabel).toBeInTheDocument();
    expect(totalLabel.parentElement).toHaveTextContent(/580.*Ar/);
    expect(screen.getByText('Sous-total location').parentElement).toHaveTextContent(/550.*Ar/);
    expect(screen.getByText('Livraison').parentElement).toHaveTextContent(/50.*Ar/);
    expect(screen.getByText(/Remise — Remise commerciale validée/).parentElement).toHaveTextContent(/20.*Ar/);
  });

  it('affiche le bandeau de liste d attente et le bouton d arbitrage', async () => {
    mockGetReservationDraft.mockReset();
    mockGetReservationDraft.mockResolvedValue({
      ...MOCK_DRAFT,
      notes: "[LISTE D'ATTENTE] Demande en attente de disponibilité matériels",
    });

    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    expect(screen.getByText(/Dossier en liste d'attente/i)).toBeInTheDocument();
    expect(screen.getByText(/Demande en attente de disponibilité matériels/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Arbitrer \/ Déplacer la période/i })).toBeInTheDocument();

    // Click arbitration button
    fireEvent.click(screen.getByRole('button', { name: /Arbitrer \/ Déplacer la période/i }));
    expect(await screen.findByText(/Arbitrage & Relocalisation/i)).toBeInTheDocument();
  });

  it.each(['legacy', 'versioned'])('soumet le formulaire d’avenant Titan en mode %s', async (mode) => {
    versionedAmendments.mode = mode;
    versionedAmendments.prepare.mockResolvedValue({ proposal_id: "v2", revision: 2 });
    mockCreateReservationDraftAmendment.mockResolvedValue({ id: 'amend-1' });
    mockGetInventoryItems.mockResolvedValue([
      { id: 'ITEM-03', name: 'Tente Blanche 3x3m', kind: 'material', rental_price: '75000.00' },
    ]);

    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    // Switch to avenants tab
    const avenantsTab = screen.getByRole('button', { name: /Avenants/i });
    fireEvent.click(avenantsTab);

    // Click on Nouvel avenant Titan
    const openBtn = screen.getByRole('button', { name: /Créer un avenant|Nouvel avenant/i });
    fireEvent.click(openBtn);

    expect(await screen.findByRole('heading', { name: /Nouvel avenant Titan/i })).toBeInTheDocument();

    // Step 1: Motif
    const reasonInput = screen.getByLabelText(/Motif de l’avenant/i);
    fireEvent.change(reasonInput, { target: { value: 'Ajout chaises et tente' } });

    // Step 1 -> Step 2
    fireEvent.click(screen.getByRole('button', { name: /Continuer/i }));
    expect(await screen.findByText(/Les dates du dossier sont conservées par l’avenant/i)).toBeInTheDocument();

    // Step 2 -> Step 3
    fireEvent.click(screen.getByRole('button', { name: /Continuer/i }));
    expect(await screen.findByText(/Modifier les articles loués/i)).toBeInTheDocument();

    // Search catalog
    const searchInput = screen.getByPlaceholderText(/Rechercher un article Titan/i);
    fireEvent.change(searchInput, { target: { value: 'Tente' } });

    expect(await screen.findByText('Tente Blanche 3x3m')).toBeInTheDocument();
    const addBtn = screen.getByRole('button', { name: /\+ Ajouter/i });
    fireEvent.click(addBtn);

    // Step 3 -> Step 4
    fireEvent.click(screen.getByRole('button', { name: /Continuer/i }));

    // Step 4: Resume & Submit
    expect(screen.getByText(/Vérifier l’avenant/i)).toBeInTheDocument();
    const submitBtn = screen.getByRole('button', { name: /Générer l’avenant/i });
    fireEvent.click(submitBtn);

    if (mode === "versioned") {
      await waitFor(() => expect(versionedAmendments.prepare).toHaveBeenCalledWith(
        "titan", "draft-loc-089", expect.objectContaining({
          reason: "Ajout chaises et tente",
          lines: expect.arrayContaining([expect.objectContaining({ inventory_item_id: "ITEM-03", quantity: 1 })]),
        }),
      ));
      expect(mockCreateReservationDraftAmendment).not.toHaveBeenCalled();
      return;
    }

    await waitFor(() => {
      expect(mockCreateReservationDraftAmendment).toHaveBeenCalledWith(
        'draft-loc-089',
        expect.objectContaining({
          reason: 'Ajout chaises et tente',
          changed_lines: expect.arrayContaining([
            expect.objectContaining({ inventory_item_id: 'ITEM-01', quantity: 100 }),
            expect.objectContaining({ inventory_item_id: 'ITEM-02', quantity: 10 }),
            expect.objectContaining({ inventory_item_id: 'ITEM-03', quantity: 1 }),
          ]),
        }),
      );
      // Reload draft after amendment
      expect(mockGetReservationDraft).toHaveBeenCalledTimes(2);
    });
  });

  it("renders the Titan unconfirmed highlight banner and caution escrow card on draft reservations", async () => {
    mockGetReservationDraft.mockResolvedValue(MOCK_DRAFT);
    mockGetCustomer.mockResolvedValue(MOCK_CUSTOMER);
    mockGetReservationDraftDocumentInstances.mockResolvedValue([]);
    mockGetPayments.mockResolvedValue([]);
    mockGetLifecycle.mockResolvedValue(null);

    render(<ReservationDetailPage param="draft-loc-089" onNavigate={vi.fn()} />);

    await waitForDraftLoad();

    // Check Titan unconfirmed banner
    const banner = screen.getByTestId("titan-unconfirmed-highlight-banner");
    expect(banner).toBeInTheDocument();
    expect(banner).toHaveTextContent("Réservation Matériel non confirmée");
    expect(banner).toHaveTextContent("En attente de l'acompte de confirmation (25%)");

    // Check Titan caution escrow card
    const cautionCard = screen.getByTestId("titan-caution-escrow-card");
    expect(cautionCard).toBeInTheDocument();
    expect(cautionCard).toHaveTextContent("Dépôt de Garantie (Caution)");
  });

  it("affiche le badge 'Converti en contrat officiel' et masque les boutons de conversion sur dossier confirmé", async () => {
    const confirmedDraft: ReservationDraft = {
      ...MOCK_DRAFT,
      status: "confirmed",
      contract_signed_at: "2026-06-02T10:00:00Z",
      confirmed_at: "2026-06-02T10:00:00Z",
    };
    mockGetReservationDraft.mockReset();
    mockGetReservationDraft.mockResolvedValue(confirmedDraft);
    mockGetCustomer.mockResolvedValue(MOCK_CUSTOMER);
    mockGetReservationDraftDocumentInstances.mockResolvedValue([
      {
        id: "doc-prof-1",
        reservation_draft: "draft-loc-089",
        document_type: "proforma",
        template_key: "titan.proforma.v1",
        status: "generated",
        prepared_at: "2026-06-01T10:00:00Z",
      } as any,
      {
        id: "doc-cont-1",
        reservation_draft: "draft-loc-089",
        document_type: "material_contract",
        template_key: "titan.material_contract.v1",
        notes: "Converted from proforma doc-prof-1",
        status: "generated",
        prepared_at: "2026-06-02T10:00:00Z",
      } as any,
    ]);
    mockGetPayments.mockResolvedValue([]);
    mockGetLifecycle.mockResolvedValue(null);

    render(<ReservationDetailPage param="draft-loc-089" onNavigate={vi.fn()} />);

    await waitForDraftLoad();

    // Verify Proforma card shows converted status badge
    expect(screen.getByText("Converti en contrat officiel")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Convertir en contrat/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Annuler$/i })).not.toBeInTheDocument();
  });

  it("permet de modifier le numéro de référence du proforma/dossier Titan", async () => {
    mockUpdateReservationDraftPublicReference.mockResolvedValue({
      ...MOCK_DRAFT,
      public_reference: "500/2026",
    });

    render(<ReservationDetailPage param="draft-loc-089" onNavigate={vi.fn()} />);
    await waitForDraftLoad();

    const editRefBtn = screen.getByRole("button", { name: /Modifier la référence/i });
    expect(editRefBtn).toBeInTheDocument();
    fireEvent.click(editRefBtn);

    expect(screen.getByText(/Modifier le numéro de référence/i)).toBeInTheDocument();
    const input = screen.getByPlaceholderText("ex: 050/2026");
    fireEvent.change(input, { target: { value: "500/2026" } });

    const saveBtn = screen.getByRole("button", { name: /Enregistrer la référence/i });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(mockUpdateReservationDraftPublicReference).toHaveBeenCalledWith("draft-loc-089", "500/2026");
    });
  });

  it("affiche l'historique des versions de proforma et permet d'ouvrir la modale d'historique", async () => {
    mockGetReservationDraftDocumentInstances.mockResolvedValue([
      {
        id: "doc-pf-1",
        reservation_draft: "draft-loc-089",
        document_type: "proforma",
        template_key: "titan.proforma.v1",
        document_reference: "LOC-2026-0089-PF",
        status: "generated",
        created_at: "2026-06-01T10:00:00Z",
      } as any,
      {
        id: "doc-pf-2",
        reservation_draft: "draft-loc-089",
        document_type: "proforma",
        template_key: "titan.proforma.v1",
        document_reference: "LOC-2026-0089-PF",
        status: "generated",
        created_at: "2026-06-02T10:00:00Z",
      } as any,
    ]);

    render(<ReservationDetailPage param="draft-loc-089" onNavigate={vi.fn()} />);
    await waitForDraftLoad();

    // Verify history button displays "Historique (2 versions)"
    const historyBtn = screen.getByRole("button", { name: /Historique \(2 versions\)/i });
    expect(historyBtn).toBeInTheDocument();

    // Click to open history modal
    fireEvent.click(historyBtn);

    // Modal title & content
    expect(screen.getByText(/Historique des versions du Proforma/i)).toBeInTheDocument();
    expect(screen.getAllByText("LOC-2026-0089-PF").length).toBeGreaterThanOrEqual(1);

    // Both versions exist
    expect(screen.getByText("v1")).toBeInTheDocument();
    expect(screen.getAllByText("v2").length).toBeGreaterThanOrEqual(1);

    // Clicking preview on a specific version opens preview
    const previewV1Btn = screen.getByRole("button", { name: /Aperçu v1/i });
    fireEvent.click(previewV1Btn);

    // Close preview
    const closeButtons = screen.getAllByRole("button", { name: /Fermer/i });
    expect(closeButtons.length).toBeGreaterThan(0);
  });

  it("permet de créer une nouvelle révision de proforma", async () => {
    mockGetReservationDraftDocumentInstances.mockResolvedValue([
      {
        id: "doc-pf-1",
        reservation_draft: "draft-loc-089",
        document_type: "proforma",
        template_key: "titan.proforma.v1",
        document_reference: "LOC-2026-0089-PF",
        status: "generated",
        created_at: "2026-06-01T10:00:00Z",
      } as any,
    ]);
    mockCreateReservationDraftDocumentInstance.mockResolvedValue({ id: "doc-pf-2" });
    mockGenerateReservationDraftDocumentInstance.mockResolvedValue({});
    mockGenerateReservationDraftDocumentInstancePdf.mockResolvedValue({});

    render(<ReservationDetailPage param="draft-loc-089" onNavigate={vi.fn()} />);
    await waitForDraftLoad();

    const newRevBtn = screen.getByRole("button", { name: /Nouvelle révision/i });
    expect(newRevBtn).toBeInTheDocument();

    fireEvent.click(newRevBtn);

    await waitFor(() => {
      expect(mockCreateReservationDraftDocumentInstance).toHaveBeenCalledWith("draft-loc-089", expect.objectContaining({
        template_key: "titan.proforma.v1",
      }));
      expect(mockGenerateReservationDraftDocumentInstance).toHaveBeenCalledWith("draft-loc-089", "doc-pf-2");
    });
  });

  it("ouvre l'éditeur en direct du bon de préparation matériel", async () => {
    mockGetReservationDraftDocumentInstances.mockResolvedValue([
      {
        id: "doc-prep-1",
        reservation_draft: "draft-loc-089",
        document_type: "fiche_preparation",
        template_key: "shared.preparation_sheet.v1",
        document_reference: "LOC-2026-0089-PREP",
        status: "generated",
        created_at: "2026-06-01T10:00:00Z",
      } as any,
    ]);

    render(<ReservationDetailPage param="draft-loc-089" onNavigate={vi.fn()} />);
    await waitForDraftLoad();

    const liveEditButtons = screen.getAllByTitle("Modifier en direct (Google Docs style)");
    expect(liveEditButtons.length).toBeGreaterThan(0);

    fireEvent.click(liveEditButtons[0]);

    await waitFor(() => {
      const modal = screen.getByTestId("live-editor-modal");
      expect(modal).toBeInTheDocument();
      expect(modal).toHaveAttribute("data-doc-id", "doc-prep-1");
      expect(modal).toHaveAttribute("data-template", "shared.preparation_sheet.v1");
    });
  });

  it("affiche le bouton 'Modifier le devis' sur un brouillon Titan et redirige vers l'assistant en mode édition", async () => {
    const mockNav = vi.fn();
    mockGetReservationDraft.mockResolvedValue(MOCK_DRAFT);
    render(<ReservationDetailPage param="draft-loc-089" onNavigate={mockNav} />);
    await waitForDraftLoad();

    const editDevisBtn = screen.getByRole("button", { name: /Modifier le devis/i });
    expect(editDevisBtn).toBeInTheDocument();
    fireEvent.click(editDevisBtn);

    expect(mockNav).toHaveBeenCalledWith("reservation-new", "edit-titan/draft-loc-089");
  });

  it("masque le bouton 'Modifier le devis' sur un dossier Titan confirmé", async () => {
    mockGetReservationDraft.mockReset();
    mockGetReservationDraft.mockResolvedValue({
      ...MOCK_DRAFT,
      status: "confirmed",
      contract_signed_at: "2026-06-01T12:00:00Z",
    });
    mockGetCustomer.mockResolvedValue(MOCK_CUSTOMER);
    mockGetReservationDraftDocumentInstances.mockResolvedValue([]);
    mockGetPayments.mockResolvedValue([]);
    mockGetLifecycle.mockResolvedValue(null);

    render(<ReservationDetailPage param="draft-loc-089" onNavigate={vi.fn()} />);
    await waitForDraftLoad();

    expect(screen.queryByRole("button", { name: /Modifier le devis/i })).not.toBeInTheDocument();
  });

  it("affiche les références séquentielles de la facture et du bon de livraison lorsqu'ils sont générés", async () => {
    mockGetReservationDraft.mockReset();
    mockGetReservationDraft.mockResolvedValue({
      ...MOCK_DRAFT,
      status: "confirmed",
      contract_signed_at: "2026-06-01T12:00:00Z",
    });
    mockGetCustomer.mockResolvedValue(MOCK_CUSTOMER);
    mockGetReservationDraftDocumentInstances.mockResolvedValue([
      {
        id: "doc-fa-1",
        business_scope: "titan",
        reservation_draft: "draft-loc-089",
        template_key: "titan.invoice.v1",
        document_type: "invoice",
        document_reference: "2026/0010-FA",
        status: "generated",
        pdf_generated_at: "2026-06-02T10:00:00Z",
        pdf_storage_path: "test/generated.pdf",
        prepared_at: "2026-06-02T10:00:00Z",
      },
      {
        id: "doc-bl-1",
        business_scope: "titan",
        reservation_draft: "draft-loc-089",
        template_key: "titan.delivery_note.v1",
        document_type: "delivery_note",
        document_reference: "2026/0005-BL",
        status: "generated",
        pdf_generated_at: "2026-06-02T10:00:00Z",
        pdf_storage_path: "test/generated.pdf",
        prepared_at: "2026-06-02T10:00:00Z",
      },
    ]);
    mockGetPayments.mockResolvedValue([]);
    mockGetLifecycle.mockResolvedValue(null);

    render(<ReservationDetailPage param="draft-loc-089" onNavigate={vi.fn()} />);
    await waitForDraftLoad();

    expect(screen.getAllByText(/2026\/0010-FA/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/2026\/0005-BL/).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Aperçu de la facture" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Aperçu du bon de livraison" })).toBeEnabled();
  });

  it("permet d'émettre la facture et le bon de livraison sur un dossier confirmé", async () => {
    mockGetReservationDraft.mockReset();
    mockGetReservationDraft.mockResolvedValue({
      ...MOCK_DRAFT,
      status: "confirmed",
      contract_signed_at: "2026-06-01T12:00:00Z",
    });
    mockGetCustomer.mockResolvedValue(MOCK_CUSTOMER);
    mockGetReservationDraftDocumentInstances.mockResolvedValue([]);
    mockGetPayments.mockResolvedValue([
      {
        id: "pay-full",
        amount: 580000,
        payment_kind: "balance",
        payment_status: "confirmed",
        paid_at: "2026-06-01T12:00:00Z",
      },
    ]);
    mockGetLifecycle.mockResolvedValue(null);

    mockCreateReservationDraftDocumentInstance.mockResolvedValue({
      id: "new-doc-1",
      status: "prepared",
    });
    mockGenerateReservationDraftDocumentInstance.mockResolvedValue({
      id: "new-doc-1",
      status: "generated",
    });
    mockGenerateReservationDraftDocumentInstancePdf.mockResolvedValue({
      id: "new-doc-1",
    });

    render(<ReservationDetailPage param="draft-loc-089" onNavigate={vi.fn()} />);
    await waitForDraftLoad();

    const emitInvoiceBtn = screen.getByRole("button", { name: /Émettre la facture/i });
    expect(emitInvoiceBtn).toBeInTheDocument();
    expect(emitInvoiceBtn).not.toBeDisabled();
    expect(screen.queryByRole("button", { name: /Générer le bon/i })).not.toBeInTheDocument();
    mockGetReservationDraftDocumentInstances.mockResolvedValue([{
      id: "new-doc-1", template_key: "titan.invoice.v1", document_type: "invoice", status: "issued",
      document_reference: "FA-2026-1", business_scope: "titan", reservation_draft: "draft-loc-089",
    }]);
    fireEvent.click(emitInvoiceBtn);

    await waitFor(() => {
      expect(mockCreateReservationDraftDocumentInstance).toHaveBeenCalledWith("draft-loc-089", {
        template_key: "titan.invoice.v1",
        notes: "Facture définitive émise depuis le dossier de réservation",
      });
      expect(mockGenerateReservationDraftDocumentInstance).toHaveBeenCalledWith("draft-loc-089", "new-doc-1");
      expect(mockGenerateReservationDraftDocumentInstancePdf).toHaveBeenCalledWith("draft-loc-089", "new-doc-1");
    });

    const emitBlBtn = await screen.findByRole("button", { name: /Générer le bon/i });
    expect(emitBlBtn).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Aperçu du bon de livraison" })).toBeEnabled();
    fireEvent.click(emitBlBtn);

    await waitFor(() => {
      expect(mockCreateReservationDraftDocumentInstance).toHaveBeenCalledWith("draft-loc-089", {
        template_key: "titan.delivery_note.v1",
        notes: "Bon de livraison / sortie émis depuis le dossier de réservation",
      });
    });
  });

  it("verrouille l'émission et l'impression de la facture tant que le dossier n'est pas soldé", async () => {
    mockGetReservationDraft.mockReset();
    mockGetReservationDraft.mockResolvedValue({
      ...MOCK_DRAFT,
      status: "confirmed",
      contract_signed_at: "2026-06-01T12:00:00Z",
    });
    mockGetCustomer.mockResolvedValue(MOCK_CUSTOMER);
    mockGetReservationDraftDocumentInstances.mockResolvedValue([]);
    mockGetPayments.mockResolvedValue([]);
    mockGetLifecycle.mockResolvedValue(null);

    render(<ReservationDetailPage param="draft-loc-089" onNavigate={vi.fn()} />);
    await waitForDraftLoad();

    expect(screen.getByText("Solde requis pour émission")).toBeInTheDocument();
    const emitInvoiceBtn = screen.getByRole("button", { name: /Émettre la facture/i });
    expect(emitInvoiceBtn).toBeDisabled();
    expect(screen.getByRole("button", { name: "Aperçu de la facture" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Aperçu du bon de livraison" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /Sortie \/ Livraison/i }));
    const deliveryPreview = screen.getByRole("button", { name: "Aperçu Bon de livraison" });
    expect(deliveryPreview).toBeDisabled();
    expect(deliveryPreview).toHaveClass("disabled:grayscale");
    expect(screen.getByText("Paiement intégral requis")).toBeInTheDocument();

  });

  it("régénère le proforma Titan avec le template valide titan.proforma.v1 lors de l'application d'un avenant (F21)", async () => {
    mockGetReservationDraftDocumentInstances.mockResolvedValue([
      {
        id: "doc-pf-1",
        reservation_draft: "draft-loc-089",
        document_type: "proforma",
        template_key: "titan.proforma.v1",
        status: "generated",
      },
    ]);
    mockCreateReservationDraftDocumentInstance.mockResolvedValue({ id: "doc-pf-2" });
    mockGenerateReservationDraftDocumentInstance.mockResolvedValue({});
    mockGenerateReservationDraftDocumentInstancePdf.mockResolvedValue({});

    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    // Switch to avenants tab
    const avenantsTab = screen.getByRole("button", { name: /Avenants/i });
    fireEvent.click(avenantsTab);

    // Click on Nouvel avenant Titan
    const openBtn = screen.getByRole("button", { name: /Créer un avenant|Nouvel avenant/i });
    fireEvent.click(openBtn);

    // Step 1: Motif
    const reasonInput = screen.getByLabelText(/Motif de l’avenant/i);
    fireEvent.change(reasonInput, { target: { value: "Ajustement chaises" } });

    // Step 1 -> Step 2
    fireEvent.click(screen.getByRole("button", { name: /Continuer/i }));
    // Step 2 -> Step 3
    fireEvent.click(screen.getByRole("button", { name: /Continuer/i }));
    // Step 3 -> Step 4
    fireEvent.click(screen.getByRole("button", { name: /Continuer/i }));

    // Step 4: Submit
    const submitBtn = screen.getByRole("button", { name: /Générer l’avenant/i });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(mockCreateReservationDraftAmendment).toHaveBeenCalled();
      expect(mockCreateReservationDraftDocumentInstance).toHaveBeenCalledWith(
        "draft-loc-089",
        expect.objectContaining({ template_key: "titan.proforma.v1" }),
      );
      expect(mockCreateReservationDraftDocumentInstance).not.toHaveBeenCalledWith(
        "draft-loc-089",
        expect.objectContaining({ template_key: "titan.material_proforma.v1" }),
      );
    });
  });

  it("affiche un toast de succès mentionnant les articles réservés et non des conflits lors de la confirmation (F23)", async () => {
    mockConfirmReservationDraft.mockResolvedValue({
      status: "confirmed",
      public_reference: "LOC-2026-0089",
      reservation_draft: {
        ...MOCK_DRAFT,
        status: "confirmed",
        contract_signed_at: "2026-07-01T10:00:00Z",
        required_deposit_received_at: "2026-07-02T10:00:00Z",
        confirmed_at: "2026-07-03T10:00:00Z",
      },
      blocked_item_count: 5,
    });

    mockGetReservationDraft.mockReset();
    mockGetReservationDraft.mockResolvedValue({
      ...MOCK_DRAFT,
      status: "draft",
      contract_signed_at: "2026-07-01T10:00:00Z",
      required_deposit_received_at: "2026-07-02T10:00:00Z",
    });
    mockGetCustomer.mockResolvedValue(MOCK_CUSTOMER);
    mockGetReservationDraftDocumentInstances.mockResolvedValue([]);
    mockGetPayments.mockResolvedValue([]);
    mockGetLifecycle.mockResolvedValue(null);

    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    const confirmBtn = screen.getAllByRole("button", { name: /Confirmer la réservation/i })[0];
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(screen.getByText(/Réservation confirmée avec succès \(5 article\(s\) réservé\(s\)\)\./i)).toBeInTheDocument();
      expect(screen.queryByText(/en conflit/i)).not.toBeInTheDocument();
    });
  });

  it("Lot 5: synchronise automatiquement les anomalies de retour vers Casse & Pertes avec les tarifs catalogue breakage_price", async () => {
    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    // 1. Switch to Retour tab
    const retourTab = screen.getByRole("button", { name: /Retour \/ Restitution/i });
    fireEvent.click(retourTab);

    expect(screen.getByText("Retour & Restitution du Matériel Titan")).toBeInTheDocument();

    // Mark Chaise Napoleon as degraded
    const statusSelects = screen.getAllByRole("combobox");
    fireEvent.change(statusSelects[0], { target: { value: "degrade" } });

    // 2. Switch to Casse tab
    const casseTab = screen.getByRole("button", { name: /Casse & Pertes/i });
    fireEvent.click(casseTab);

    // Verify auto-fed table displays Chaise Napoleon with catalog breakage_price 30 000 Ar
    expect(screen.getByText("Casse & Pertes de Matériel Titan (Grille Tarifaire)")).toBeInTheDocument();
    expect(screen.getByText(/Alimentation automatique depuis le Retour/i)).toBeInTheDocument();
    expect(screen.getByDisplayValue("30000")).toBeInTheDocument();

    // 3. Switch to Caution tab
    const cautionTab = screen.getByRole("button", { name: /Caution & Solde/i });
    fireEvent.click(cautionTab);

    expect(screen.getByText("Suivi de la Caution & Restitution")).toBeInTheDocument();
    expect(screen.getByText("Caution Déposée (Dépôt)")).toBeInTheDocument();
    expect(screen.getByText("Déduction Casses & Pertes")).toBeInTheDocument();
    expect(screen.getByText("Solde Caution Restituable")).toBeInTheDocument();
  });

  it("Lot 5: affiche les données réelles de retour validé et de règlement de casse avec imputation caution", async () => {
    const mockReturn = {
      id: "ret-tit-001",
      reservation_draft: "draft-loc-089",
      notes: "Retour matériel",
      status: "validated" as const,
      validated_at: "2026-06-17T10:00:00Z",
      lines: [
        {
          id: "ret-l1",
          inventory_item: "ITEM-01",
          expected_quantity: 100,
          returned_quantity: 98,
          damaged_quantity: 2,
          missing_quantity: 0,
          condition_status: "damaged" as const,
          notes: "2 chaises cassées",
        },
      ],
    };

    const mockSettlement = {
      id: "settle-tit-001",
      return_operation: "ret-tit-001",
      settlement_status: "validated" as const,
      damage_loss_total: 60000,
      caution_available: 290000,
      caution_applied: 60000,
      refund_due: 230000,
      excess_due: 0,
      notes: "Casse 2 chaises",
      validated_at: "2026-06-17T11:00:00Z",
      lines: [
        {
          id: "sl1",
          return_operation_line: "ret-l1",
          manual_label: "Chaise Napoleon dégradée",
          settlement_line_kind: "damage" as const,
          quantity: 2,
          unit_amount: 30000,
          amount_source: "inventory_default" as const,
          total_amount: 60000,
          notes: "Dossier cassé",
        },
      ],
    };

    const mockExecution = {
      id: "exec-tit-001",
      settlement: "settle-tit-001",
      status: "executed" as const,
      executed_at: "2026-06-17T12:00:00Z",
      damage_loss_total_snapshot: 60000,
      caution_available_snapshot: 290000,
      caution_applied_snapshot: 60000,
      refund_due_snapshot: 230000,
      excess_due_snapshot: 0,
      refund_obligation: {
        id: "ro-tit-001",
        amount: 230000,
        status: "settled",
        receipt_document_id: "doc-refund-receipt-titan-1",
      },
    };

    mockGetReturnOperations.mockResolvedValue([mockReturn]);
    mockGetDamageLossSettlements.mockResolvedValue([mockSettlement]);
    mockGetDamageLossSettlementExecutions.mockResolvedValue([mockExecution]);

    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();

    // 1. Retour tab
    fireEvent.click(screen.getByRole("button", { name: /Retour \/ Restitution/i }));
    expect(await screen.findByText(/Opération de retour réceptionnée et validée/i)).toBeInTheDocument();
    expect(screen.getByText("Dégradé / Cassé")).toBeInTheDocument();

    // 2. Casse tab
    fireEvent.click(screen.getByRole("button", { name: /Casse & Pertes/i }));
    expect(await screen.findByText(/Règlement de casse validé/i)).toBeInTheDocument();
    expect(screen.getByText("Chaise Napoleon dégradée")).toBeInTheDocument();

    // 3. Caution tab
    fireEvent.click(screen.getByRole("button", { name: /Caution & Solde/i }));
    expect(await screen.findByText(/Suivi de la Caution & Restitution/i)).toBeInTheDocument();
    expect(screen.getByText(/230\s*000\s*Ar/)).toBeInTheDocument();
    expect(screen.getByTestId("preview-refund-receipt-btn")).toBeInTheDocument();
  });
  it('détaille les lignes Titan au prix enregistré malgré un tarif actuel différent et conserve total/remise/caution', async () => {
    mockGetInventoryItems.mockResolvedValue([{ id: 'ITEM-01', name: 'Chaise renommée', kind: 'article', rental_price: '9000.00' }]);
    render(<ReservationDetailPage onNavigate={vi.fn()} param="LOC-2026-0089" />);
    await waitForDraftLoad();
    const breakdown = screen.getByTestId('titan-financial-summary-breakdown');
    fireEvent.click(within(breakdown).getByText('Détail des compositions & matériels loués'));
    expect(within(breakdown).getByText(/^500\s*000\s*Ar$/)).toBeInTheDocument();
    expect(within(breakdown).queryByText(/^900\s*000\s*Ar$/)).not.toBeInTheDocument();
    expect(within(within(breakdown).getByText('Livraison par Titan').parentElement!).getByText(/^50\s*000\s*Ar$/)).toBeInTheDocument();
    expect(within(breakdown).getByText(/^-20\s*000\s*Ar$/)).toBeInTheDocument();
    expect(within(breakdown).getByText(/^290\s*000\s*Ar$/)).toBeInTheDocument();
    expect(screen.getAllByText(/^580\s*000\s*Ar$/).length).toBeGreaterThan(0);
  });

});
