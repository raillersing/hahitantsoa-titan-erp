import { expect, test, type Page } from '@playwright/test';

// The browser acceptance environment provisions this DEBUG-only admin via
// seed_dev_admin. The journey performs reservation-sensitive writes, so using
// the standard session fixture would correctly be denied by the application.
const username = 'admin';
const password = 'admin';

async function login(page: Page) {
  await page.goto('/#reservation-new', { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('heading', { name: 'Connexion opérateur' })).toBeVisible();
  await page.getByRole('textbox', { name: 'Nom d’utilisateur' }).fill(username);
  await page.getByLabel('Mot de passe').fill(password);
  await page.getByRole('button', { name: 'Se connecter' }).click();
  await expect(page.getByRole('heading', { name: 'Assistant de Création' }).or(page.getByRole('heading', { name: 'Parcours de réservation en cours' }))).toBeVisible({ timeout: 15_000 });
  const newJourney = page.getByRole('button', { name: 'Nouvelle réservation', exact: true });
  if (await newJourney.isVisible()) await newJourney.click();
  await expect(page.getByRole('heading', { name: 'Assistant de Création' })).toBeVisible();
}

test('Titan : l’assistant émet le contrat, signe avant le versement et persiste le dossier', async ({ page }) => {
  await login(page);

  await page.getByText('Commencer par le client', { exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Sélection ou création du client' })).toBeVisible();
  await page.locator('[data-testid^="client-select-"]').first().click();
  await page.getByRole('button', { name: 'Continuer' }).click();

  await page.getByText('Titan Rental', { exact: true }).click();
  await page.getByRole('button', { name: 'Continuer' }).click();
  await expect(page.getByRole('heading', { name: 'Détails Location (Titan)' })).toBeVisible();
  await page.getByLabel('Nom du lieu').fill('Dépôt logistique Ankorondrano');
  await page.getByLabel('Commune ou ville').fill('Antananarivo');
  await page.getByLabel('Adresse complète').fill('Lot E2E 01, Antananarivo');
  await page.getByRole('button', { name: '+14 jours' }).click();
  await page.getByLabel('Heure de début de location').fill('09:00');
  await page.getByLabel('Heure de fin de location').fill('17:00');
  await page.getByRole('button', { name: /Aller au catalogue/i }).click();

  await expect(page.getByRole('heading', { name: 'Catalogue Matériels' })).toBeVisible();
  const quantity = page.locator('input[aria-label^="Quantité pour"][max]:not([max="0"])').first();
  await expect(quantity).toBeVisible();
  await expect(quantity).toHaveAttribute('max', /[1-9]\d*/);
  await quantity.fill('1');
  await expect(quantity).toHaveValue('1');

  await page.getByRole('button', { name: 'Aller à la Livraison' }).click();
  await expect(page.getByRole('heading', { name: 'Option Livraison (Titan)' })).toBeVisible();

  const persisted = page.waitForResponse((response) =>
    response.request().method() === 'POST'
    && /^\/api\/v1\/reservations\/wizard-sessions\/[^/]+\/draft\/$/.test(new URL(response.url()).pathname)
    && response.status() === 201,
  );
  await page.getByRole('button', { name: 'Vérifier le résumé' }).click();
  const persistedResponse = await persisted;
  const { draft: persistedDraft } = await persistedResponse.json() as { draft: { id: string; status: string } };
  expect(persistedDraft.id).toBeTruthy();
  expect(persistedDraft.status).toBe('draft');

  await expect(page.getByRole('heading', { name: 'Résumé modifiable' })).toBeVisible();
  await page.getByRole('button', { name: 'Générer Devis/Proforma' }).click();
  await expect(page.getByRole('heading', { name: 'Aperçu Proforma' })).toBeVisible();

  const proformaGenerated = page.waitForResponse((response) =>
    response.request().method() === 'POST'
    && /\/api\/v1\/documents\/reservation-drafts\/[^/]+\/instances\/[^/]+\/generate-pdf\/$/.test(new URL(response.url()).pathname)
    && response.ok(),
  );
  let prematurePayments = 0;
  page.on('request', request => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/v1/payments/deposits/record/') {
      prematurePayments += 1;
    }
  });
  await page.getByRole('button', { name: 'Consulter les conditions financières' }).click();
  await proformaGenerated;
  await expect(page.getByRole('heading', { name: 'Conditions financières' })).toBeVisible();

  const fullAmount = await page.locator('#reservation-payment-amount').getAttribute('max');
  expect(fullAmount).toBeTruthy();
  await page.getByRole('button', { name: 'Passer à l’aperçu du contrat' }).click();
  await expect(page.getByRole('heading', { name: 'Aperçu Contrat' })).toBeVisible();

  const contractGenerated = page.waitForResponse((response) =>
    response.request().method() === 'POST'
    && /\/api\/v1\/documents\/instances\/[^/]+\/convert-to-contract\/$/.test(new URL(response.url()).pathname)
    && response.ok(),
  );
  await page.getByRole('button', { name: 'Générer le contrat et ouvrir le dossier' }).click();
  await contractGenerated;
  await expect.poll(() => decodeURIComponent(new URL(page.url()).hash)).toBe(
    `#reservation-detail/titan:${persistedDraft.id}`,
  );
  const markContractSigned = page.getByRole('button', { name: 'Marquer contrat signé' }).first();
  await expect(markContractSigned).toBeVisible();
  await page.reload();
  await expect(markContractSigned).toBeVisible();

  const contractSigned = page.waitForResponse((response) =>
    response.request().method() === 'POST'
    && /\/api\/v1\/reservations\/drafts\/[^/]+\/contract-signed\/$/.test(new URL(response.url()).pathname)
    && response.ok(),
  );
  await markContractSigned.click();
  await contractSigned;
  expect(prematurePayments).toBe(0);
  const depositInput = page.getByLabel("Montant de l'acompte", { exact: true });
  await expect(depositInput).toBeVisible();
  await depositInput.fill(fullAmount!);
  const depositRecorded = page.waitForResponse(response =>
    response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/api/v1/payments/deposits/record/'
    && response.ok(),
  );
  await page.getByRole('button', { name: "Enregistrer et confirmer l'acompte", exact: true }).click();
  await depositRecorded;
  // The backend may auto-confirm when the required payment and availability checks succeed.
  await expect.poll(async () => {
    const response = await page.request.get(`/api/v1/reservations/drafts/${persistedDraft.id}/`);
    expect(response.ok()).toBe(true);
    return (await response.json()).status;
  }).toBe('confirmed');
  await expect(page.getByText('Confirmée', { exact: true }).first()).toBeVisible();
  await page.reload();
  await expect(page.getByText('Confirmée', { exact: true }).first()).toBeVisible();

  // Émission de la facture définitive séquentielle (PR #839 / #844)
  const invoiceGenerated = page.waitForResponse((response) =>
    response.request().method() === 'POST'
    && /\/api\/v1\/documents\/reservation-drafts\/[^/]+\/instances\/[^/]+\/generate-pdf\/$/.test(new URL(response.url()).pathname)
    && response.ok(),
  );
  await page.getByRole('button', { name: 'Émettre la facture' }).click();
  await invoiceGenerated;
  await expect(page.getByText(/Facture de location Titan/i).first()).toBeVisible();
  await page.locator('button[title="Fermer"]').click();
  await expect(page.getByText('Émise', { exact: true })).toBeVisible();

  // Émission du bon de livraison séquentiel (PR #839 / #844)
  await page.getByRole('button', { name: /Sortie \/ Livraison/i }).click();
  await expect(page.getByRole('heading', { name: 'Sortie / Livraison du matériel' })).toBeVisible();
  const deliveryNoteGenerated = page.waitForResponse((response) =>
    response.request().method() === 'POST'
    && /\/api\/v1\/documents\/reservation-drafts\/[^/]+\/instances\/[^/]+\/generate-pdf\/$/.test(new URL(response.url()).pathname)
    && response.ok(),
  );
  await page.getByRole('button', { name: 'Générer le BL' }).click();
  await deliveryNoteGenerated;
  await expect(page.getByText(/Bon de livraison \/ Sortie Titan/i).first()).toBeVisible();
  await page.locator('button[title="Fermer"]').click();
  await expect(page.getByText(/BL \(/i)).toBeVisible();

  const persistedDocuments = await page.request.get(
    `/api/v1/documents/reservation-drafts/${persistedDraft.id}/instances/`,
  );
  expect(persistedDocuments.ok()).toBe(true);
  await expect(persistedDocuments.json()).resolves.toEqual(expect.arrayContaining([
    expect.objectContaining({ template_key: 'titan.proforma.v1' }),
    expect.objectContaining({ template_key: 'titan.material_contract.v1' }),
    expect.objectContaining({ template_key: 'titan.invoice.v1' }),
    expect.objectContaining({ template_key: 'titan.delivery_note.v1' }),
  ]));
});
