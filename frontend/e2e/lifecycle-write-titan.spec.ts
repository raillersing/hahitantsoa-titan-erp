import { expect, test, type Page, type Request, type Response } from '@playwright/test';
import { advanceFromPeriod } from './helpers/wizardNavigation';

// The browser acceptance environment provisions this DEBUG-only admin via
// seed_dev_admin. The journey performs reservation-sensitive writes, so using
// the standard session fixture would correctly be denied by the application.
const password = 'admin';

async function login(page: Page, username: string) {
  await test.step('Navigation initiale', async () => {
    await page.goto('/#reservation-new', { waitUntil: 'domcontentloaded' });
  });
  await expect(page.getByRole('heading', { name: 'Connexion opérateur' })).toBeVisible();
  await page.getByRole('textbox', { name: 'Nom d’utilisateur' }).fill(username);
  await page.getByLabel('Mot de passe', { exact: true }).fill(password);
  await page.getByRole('button', { name: 'Se connecter' }).click();
  await expect(page.getByRole('heading', { name: 'Assistant de Création' }).or(page.getByRole('heading', { name: 'Parcours de réservation en cours' }))).toBeVisible({ timeout: 15_000 });
  const recovery = page.getByRole('dialog', { name: 'Parcours de réservation en cours' });
  if (await recovery.isVisible()) {
    await recovery.getByRole('button', { name: /Nouvelle réservation$/ }).click();
  }
  await expect(page.getByRole('heading', { name: 'Assistant de Création' })).toBeVisible();
}

// PRE-SYNC: verify the financial posting against the actual generated PDF and existing receipts.
async function assertFinalInvoicePosting(
  page: Page,
  scope: 'reservation_draft_id' | 'hahitantsoa_event_draft_id',
  dossierId: string,
  documentId: string,
  total: number,
  paymentIds: string[],
) {
  const response = await page.request.get(
    `/api/v1/billing/invoices/?${scope}=${encodeURIComponent(dossierId)}&source_kind=commercial_closeout`,
  );
  expect(response.ok()).toBe(true);
  const invoices = await response.json();
  expect(invoices).toHaveLength(1);
  const invoice = invoices[0];
  expect(invoice).toMatchObject({
    document_instance: { id: documentId },
    invoice_status: 'settled',
    source_kind: 'commercial_closeout',
  });
  expect(Math.round(Number(invoice.amount) * 100)).toBe(Math.round(total * 100));
  expect(Math.round(Number(invoice.amount_settled) * 100)).toBe(Math.round(total * 100));
  expect(Number(invoice.remaining_balance)).toBe(0);
  const linkedPaymentIds = invoice.settlement
    ? [invoice.settlement.payment.id]
    : invoice.installments.flatMap((row: { allocations: Array<{ payment: { id: string } }> }) =>
        row.allocations.map(allocation => allocation.payment.id));
  expect([...linkedPaymentIds].sort()).toEqual([...paymentIds].sort());
}

test('Titan : l’assistant émet le contrat, signe avant le versement et persiste le dossier', async ({ page }) => {
  // The compiled traces hit the 30 s total budget before the remaining document writes.
  test.setTimeout(60_000);
  await test.step('Connexion et ouverture de l’assistant', () => login(page, 'runtime-titan'));

  const prematurePayments: string[] = [];
  let signatureAccepted = false;
  page.on('request', request => {
    const pathname = new URL(request.url()).pathname;
    if (!signatureAccepted && request.method() === 'POST' && (
      pathname === '/api/v1/payments/'
      || pathname === '/api/v1/payments/deposits/record/'
    )) {
      prematurePayments.push(pathname);
    }
  });

  await test.step('Client, période et services', async () => {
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
    await advanceFromPeriod(page, page.getByRole('button', { name: /Aller au catalogue/i }), 4);

    await expect(page.getByRole('heading', { name: 'Catalogue Matériels' })).toBeVisible();
    const quantity = page.locator('input[aria-label^="Quantité pour"][max]:not([max="0"])').first();
    await expect(quantity).toBeVisible();
    await expect(quantity).toHaveAttribute('max', /[1-9]\d*/);
    await quantity.fill('1');
    await expect(quantity).toHaveValue('1');

    await page.getByRole('button', { name: 'Aller à la Livraison' }).click();
    await expect(page.getByRole('heading', { name: 'Option Livraison (Titan)' })).toBeVisible();
  });

  const persistedDraft = await test.step('Enregistrement du brouillon', async () => {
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
    return persistedDraft;
  });

  await test.step('Proforma et conditions financières', async () => {
    await expect(page.getByRole('heading', { name: 'Résumé modifiable' })).toBeVisible();
    await page.getByRole('button', { name: 'Générer Devis/Proforma' }).click();
    await expect(page.getByRole('heading', { name: 'Aperçu Proforma' })).toBeVisible();

    const proformaGenerated = page.waitForResponse((response) =>
      response.request().method() === 'POST'
      && /\/api\/v1\/documents\/reservation-drafts\/[^/]+\/instances\/[^/]+\/generate-pdf\/$/.test(new URL(response.url()).pathname)
      && response.ok(),
    );
    await page.getByRole('button', { name: 'Consulter les conditions financières' }).click();
    await proformaGenerated;
    await expect(page.getByRole('heading', { name: 'Conditions financières' })).toBeVisible();
  });

  const fullAmount = await page.getByRole('spinbutton', { name: 'Montant envisagé (Ar)', exact: true }).getAttribute('max');
  expect(fullAmount).toBeTruthy();
  await test.step('Contrat et ouverture du dossier', async () => {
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
  });

  const markContractSigned = page.locator('#titan-action-sign-contract');
  await expect(markContractSigned).toBeVisible();
  await page.reload();
  await expect(markContractSigned).toBeVisible();

  const contractSigned = page.waitForResponse((response) =>
    response.request().method() === 'POST'
    && /\/api\/v1\/reservations\/drafts\/[^/]+\/contract-signed\/$/.test(new URL(response.url()).pathname)
    && response.ok(),
  );
  const paymentListUrl = `/api/v1/payments/?reservation_draft_id=${persistedDraft.id}`;
  const beforeSignature = await page.request.get(paymentListUrl);
  expect(beforeSignature.ok()).toBe(true);
  expect(await beforeSignature.json()).toEqual([]);
  await markContractSigned.click();
  await contractSigned;
  signatureAccepted = true;
  expect(prematurePayments).toEqual([]);
  const paymentActions = page.locator('[data-tutorial="reservation-detail-payments-section"]');
  const depositInput = paymentActions.getByRole('spinbutton', { name: "Montant de l'acompte", exact: true });
  await expect(depositInput).toBeVisible();
  await depositInput.fill(fullAmount!);
  const depositRecorded = page.waitForResponse(response =>
    response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/api/v1/payments/deposits/record/'
    && response.ok(),
  );
  await paymentActions.getByRole('button', { name: /Enregistrer et confirmer l'acompte$/ }).click();
  const paymentResponse = await depositRecorded;
  const { payment } = await paymentResponse.json();
  expect(payment.id).toBeTruthy();
  expect(payment.receipt_document?.id).toBeTruthy();
  const recordedPayments = await page.request.get(paymentListUrl);
  expect(recordedPayments.ok()).toBe(true);
  const paymentRows = await recordedPayments.json();
  expect(paymentRows).toHaveLength(1);
  expect(paymentRows[0]).toMatchObject({
    id: payment.id,
    receipt_document: { id: payment.receipt_document.id },
  });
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
  await page.locator('[data-tutorial="reservation-detail-contract-section"]').getByRole('button', { name: /Émettre la facture$/ }).click();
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
  const documents = await persistedDocuments.json();
  expect(documents).toEqual(expect.arrayContaining([
    expect.objectContaining({ template_key: 'titan.proforma.v1' }),
    expect.objectContaining({ template_key: 'titan.material_contract.v1' }),
    expect.objectContaining({ template_key: 'titan.invoice.v1' }),
    expect.objectContaining({ template_key: 'titan.delivery_note.v1' }),
  ]));
  const finalInvoice = documents.find((row: { template_key: string; pdf_generated_at?: string }) =>
    row.template_key === 'titan.invoice.v1' && row.pdf_generated_at);
  expect(finalInvoice?.id).toBeTruthy();
  await assertFinalInvoicePosting(page, 'reservation_draft_id', persistedDraft.id, finalInvoice.id, Number(fullAmount), [payment.id]);
});

test('Hahitantsoa : contrat et décharge, signature avant versement et confirmation', async ({ page }) => {
  // The compiled traces hit the 30 s total budget before the remaining document writes.
  test.setTimeout(60_000);
  await test.step('Connexion et ouverture de l’assistant', () => login(page, 'runtime-hahit'));
  const prematurePayments: string[] = [];
  let signatureAccepted = false;
  page.on('request', request => {
    const pathname = new URL(request.url()).pathname;
    if (!signatureAccepted && request.method() === 'POST' && (
      pathname === '/api/v1/payments/'
      || pathname === '/api/v1/payments/deposits/record/'
    )) {
      prematurePayments.push(pathname);
    }
  });

  await test.step('Client, période et services', async () => {
    await page.getByText('Commencer par le client', { exact: true }).click();
    await page.locator('[data-testid^="client-select-"]').first().click();
    await page.getByRole('button', { name: 'Continuer' }).click();
    await page.getByRole('heading', { name: 'Hahitantsoa', exact: true }).click();
    await page.getByRole('button', { name: 'Continuer' }).click();
    await expect(page.getByRole('heading', { name: 'Détails Événement (Hahitantsoa)' })).toBeVisible();
    const eventType = page.getByRole('combobox').filter({ has: page.getByRole('option', { name: 'Autre', exact: true }) });
    await eventType.selectOption('Autre');
    await page.getByPlaceholder("Préciser le type d'événement").fill('Événement de recette DEC-009');
    const date = new Date();
    date.setDate(date.getDate() + 21);
    const day = `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
    await page.getByLabel('Date début événement').fill(day);
    await expect(page.getByLabel('Date fin événement')).toHaveValue(day);
    await advanceFromPeriod(page, page.getByRole('button', { name: 'Suivant (Services)', exact: true }), 5);
    await expect(page.getByRole('heading', { name: 'Services Hahitantsoa' })).toBeVisible();
  });

  const draft = await test.step('Enregistrement du brouillon', async () => {
    const persisted = page.waitForResponse(response =>
      response.request().method() === 'POST'
      && /^\/api\/v1\/reservations\/wizard-sessions\/[^/]+\/draft\/$/.test(new URL(response.url()).pathname)
      && response.status() === 201,
    );
    await page.getByRole('button', { name: 'Vérifier le résumé' }).click();
    const { draft } = await (await persisted).json() as { draft: { id: string; status: string } };
    expect(draft.id).toBeTruthy();
    expect(draft.status).toBe('draft');
    return draft;
  });

  const paymentListUrl = `/api/v1/payments/?hahitantsoa_event_draft_id=${encodeURIComponent(draft.id)}`;
  const expectNoPayments = async () => {
    const response = await page.request.get(paymentListUrl);
    expect(response.ok()).toBe(true);
    expect(await response.json()).toEqual([]);
    expect(prematurePayments).toEqual([]);
  };

  await test.step('Proforma et conditions financières', async () => {
    await page.getByRole('button', { name: 'Générer Devis/Proforma' }).click();
    await expect(page.getByRole('heading', { name: 'Aperçu Proforma' })).toBeVisible();
    const next = page.getByRole('button', { name: 'Consulter les conditions financières' });
    const finance = page.getByRole('heading', { name: 'Conditions financières' });
    const started = Date.now();
    const requests: Array<{ operation: string; outcome: number | 'failed'; elapsedMs: number }> = [];
    const record = (request: Request, outcome: number | 'failed') => {
      const path = new URL(request.url()).pathname;
      const pdf = path.startsWith('/api/v1/hahitantsoa/event-drafts/') && path.endsWith('/generate-pdf/');
      const save = request.method() === 'PUT' && /^\/api\/v1\/reservations\/wizard-sessions\/[^/]+\/$/.test(path);
      if (pdf || save) {
        requests.push({ operation: pdf ? 'PDF proforma' : 'Sauvegarde assistant', outcome, elapsedMs: Date.now() - started });
      }
    };
    const onResponse = (response: Response) => record(response.request(), response.status());
    const onFailure = (request: Request) => record(request, 'failed');
    page.on('response', onResponse);
    page.on('requestfailed', onFailure);
    try {
      await next.click();
      await expect(finance).toBeVisible({ timeout: 10_000 });
      await expectNoPayments();
    } finally {
      page.off('response', onResponse);
      page.off('requestfailed', onFailure);
      const dom = await page.evaluate(() => ({
        financialHeading: [...document.querySelectorAll('h1, h2, h3')].some(
          heading => heading.textContent?.trim() === 'Conditions financières' && heading.getClientRects().length > 0,
        ),
        pendingButton: [...document.querySelectorAll('button')].some(
          button => button.disabled && /conditions financières/i.test(button.textContent ?? ''),
        ),
        alerts: document.querySelectorAll('[role="alert"]').length,
      })).catch(() => null);
      await test.info().attach('hahitantsoa-proforma-transition.json', {
        body: JSON.stringify({ requests, dom }),
        contentType: 'application/json',
      });
    }
  });

  await test.step('Contrat et ouverture du dossier', async () => {
    await page.getByRole('button', { name: 'Passer à l’aperçu du contrat' }).click();
    await expect(page.getByRole('heading', { name: 'Aperçu Contrat' })).toBeVisible();
    await expectNoPayments();
    const [contractPdf] = await Promise.all([
      page.waitForResponse(response => {
        const path = new URL(response.url()).pathname;
        return response.request().method() === 'POST'
          && path.startsWith(`/api/v1/hahitantsoa/event-drafts/${draft.id}/documents/`)
          && path.endsWith('/generate-pdf/');
      }),
      page.getByRole('button', { name: 'Générer le contrat et ouvrir le dossier' }).click(),
    ]);
    expect(contractPdf.ok(), `Contract PDF returned HTTP ${contractPdf.status()}`).toBe(true);
    await expect.poll(() => decodeURIComponent(new URL(page.url()).hash)).toBe(
      `#reservation-detail/hahitantsoa:${draft.id}`,
    );
    await expectNoPayments();
    await page.reload();
    await expect.poll(() => decodeURIComponent(new URL(page.url()).hash)).toBe(
      `#reservation-detail/hahitantsoa:${draft.id}`,
    );
  });

  const documents = await page.request.get(`/api/v1/hahitantsoa/event-drafts/${draft.id}/documents/`);
  expect(documents.ok()).toBe(true);
  expect(await documents.json()).toEqual(expect.arrayContaining([
    expect.objectContaining({ template_key: 'hahitantsoa.proforma.v1' }),
    expect.objectContaining({ template_key: 'hahitantsoa.contract.v1' }),
    expect.objectContaining({ template_key: 'hahitantsoa.liability_release.v1' }),
  ]));
  await expectNoPayments();

  const draftUrl = `/api/v1/hahitantsoa/event-drafts/${draft.id}/`;
  const readDraft = async () => {
    const response = await page.request.get(draftUrl);
    expect(response.ok()).toBe(true);
    return await response.json();
  };
  const unsignedDraft = await readDraft();
  expect(unsignedDraft.prerequisite_status.contract.truth_present).toBe(false);
  expect(unsignedDraft.status).toBe('draft');
  const requiredAmount = String(unsignedDraft.required_deposit_amount);
  expect(Number(requiredAmount)).toBeGreaterThan(0);

  const signContract = page.locator('#hahi-action-sign-contract');
  await expect(signContract).toBeEnabled();
  const signedResponse = page.waitForResponse(response =>
    response.request().method() === 'POST'
    && new URL(response.url()).pathname === `${draftUrl}contract-signed/`
    && response.ok(),
  );
  await signContract.click();
  await signedResponse;
  signatureAccepted = true;
  expect(prematurePayments).toEqual([]);
  await expect.poll(async () => (await readDraft()).prerequisite_status.contract.truth_present).toBe(true);
  await expectNoPayments();

  const depositInput = page.getByRole('spinbutton', { name: 'Montant du versement contractuel (Ar)', exact: true });
  await expect(depositInput).toBeVisible();
  await depositInput.fill(requiredAmount);
  const depositRecorded = page.waitForResponse(response =>
    response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/api/v1/payments/deposits/record/'
    && response.ok(),
  );
  await page.getByRole('button', { name: /Enregistrer et confirmer le versement$/ }).click();
  const { payment } = await (await depositRecorded).json();
  expect(payment.id).toBeTruthy();
  expect(payment.receipt_document?.id).toBeTruthy();
  expect(prematurePayments).toEqual([]);

  await expect.poll(async () => (await readDraft()).status).toBe('confirmed');
  await page.reload();
  await expect(page.locator('#hahi-action-sign-contract')).toHaveCount(0);
  const confirmedDraft = await readDraft();
  expect(confirmedDraft.status).toBe('confirmed');
  expect(confirmedDraft.prerequisite_status.contract.truth_present).toBe(true);
  expect(confirmedDraft.prerequisite_status.deposit.truth_present).toBe(true);
  expect(confirmedDraft.prerequisite_status.deposit.marker_present).toBe(true);
  const recordedPayments = await page.request.get(paymentListUrl);
  expect(recordedPayments.ok()).toBe(true);
  const payments = await recordedPayments.json();
  expect(payments).toHaveLength(1);
  expect(payments[0]).toMatchObject({
    id: payment.id,
    receipt_document: { id: payment.receipt_document.id },
  });
  expect(Number(payments[0].amount)).toBe(Number(requiredAmount));
  expect(prematurePayments).toEqual([]);

  // Confirmed is not fully paid: preserve the minimum-deposit checks above.
  const total = Number(confirmedDraft.payment_schedule?.total_amount ?? confirmedDraft.total_amount);
  const outstanding = Math.round(total * 100) - Math.round(Number(requiredAmount) * 100);
  expect(outstanding).toBeGreaterThan(0);
  const documentListUrl = `${draftUrl}documents/`;
  const readDocuments = async () => {
    const response = await page.request.get(documentListUrl);
    expect(response.ok()).toBe(true);
    return await response.json() as Array<{ id: string; template_key: string; status: string; pdf_generated_at?: string | null; pdf_storage_path?: string | null }>;
  };
  const issued = (rows: Awaited<ReturnType<typeof readDocuments>>, key: string) =>
    rows.find(row => row.template_key === key && ['generated', 'issued'].includes(row.status) && row.pdf_generated_at && row.pdf_storage_path);
  const invoiceKey = 'hahitantsoa.invoice.v1';
  const deliveryKey = 'hahitantsoa.delivery_note.v1';
  const invoiceCard = page.getByText('Facture Officielle', { exact: true }).locator('xpath=../..');
  const deliveryCard = page.getByText('Bon de Livraison / Sortie', { exact: true }).locator('xpath=../..');
  await expect(invoiceCard.getByRole('button', { name: /Aperçu$/ })).toBeDisabled();
  const invoiceActions = invoiceCard.getByRole('button');
  await expect(invoiceActions).toHaveCount(2);
  await expect(invoiceActions.nth(1)).toBeDisabled();
  await expect(deliveryCard.getByRole('button', { name: /Générer$/ })).toBeDisabled();
  const beforeSettlement = await readDocuments();
  expect(issued(beforeSettlement, invoiceKey)).toBeUndefined();
  expect(issued(beforeSettlement, deliveryKey)).toBeUndefined();

  await page.getByRole('button', { name: /Enregistrer versement$/ }).click();
  const paymentDialog = page.getByRole('dialog', { name: /Enregistrement d'un Versement & Reçu Officiel/ });
  await paymentDialog.getByRole('button', { name: /Solde final$/ }).click();
  const balanceInput = paymentDialog.getByRole('spinbutton', { name: /Montant du Versement/ });
  expect(Math.round(Number(await balanceInput.inputValue()) * 100)).toBe(outstanding);
  const balanceRecorded = page.waitForResponse(response =>
    response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/api/v1/payments/deposits/record/',
  );
  await paymentDialog.getByRole('button', { name: /Enregistrer & Valider le versement$/ }).click();
  const balanceResponse = await balanceRecorded;
  expect(balanceResponse.ok(), `Balance recording returned ${balanceResponse.status()}`).toBe(true);
  const { payment: balancePayment } = await balanceResponse.json();
  expect(balancePayment.id).not.toBe(payment.id);
  expect(balancePayment.receipt_document?.id).toBeTruthy();
  expect(Math.round(Number(balancePayment.amount) * 100)).toBe(outstanding);
  await expect(paymentDialog.getByText(/Versement enregistré et confirmé avec succès/)).toBeVisible();
  // The payment callback generates the final invoice after full settlement.
  await expect.poll(async () => Boolean(issued(await readDocuments(), invoiceKey)), { timeout: 20_000 }).toBe(true);
  await paymentDialog.locator('button[aria-label="Fermer"]').click();
  await expect(paymentDialog).toBeHidden();
  await page.reload();
  await expect(invoiceCard.getByRole('button', { name: /Aperçu$/ })).toBeEnabled();
  expect(issued(await readDocuments(), deliveryKey)).toBeUndefined();
  await page.getByRole('button', { name: /Sortie \/ Livraison$/ }).click();
  const deliveryButton = page.getByRole('button', { name: /Émettre le Bon$/ });
  await expect(deliveryButton).toBeEnabled();
  const deliveryGenerated = page.waitForResponse(response =>
    response.request().method() === 'POST'
    && new URL(response.url()).pathname.startsWith(documentListUrl)
    && new URL(response.url()).pathname.endsWith('/generate-pdf/'),
  );
  await deliveryButton.click();
  const deliveryResponse = await deliveryGenerated;
  expect(deliveryResponse.ok(), `Delivery PDF returned ${deliveryResponse.status()}`).toBe(true);
  await expect.poll(async () => Boolean(issued(await readDocuments(), deliveryKey))).toBe(true);

  const finalPaymentsResponse = await page.request.get(paymentListUrl);
  expect(finalPaymentsResponse.ok()).toBe(true);
  const finalPayments = await finalPaymentsResponse.json();
  expect(finalPayments).toHaveLength(2);
  expect(finalPayments).toEqual(expect.arrayContaining([
    expect.objectContaining({
      id: payment.id,
      payment_status: 'confirmed',
      receipt_document: expect.objectContaining({ id: payment.receipt_document.id }),
    }),
    expect.objectContaining({
      id: balancePayment.id,
      payment_status: 'confirmed',
      receipt_document: expect.objectContaining({ id: balancePayment.receipt_document.id }),
    }),
  ]));
  expect(finalPayments.reduce((sum: number, row: { amount: string }) => sum + Math.round(Number(row.amount) * 100), 0)).toBe(Math.round(total * 100));
  expect((await readDraft()).status).toBe('confirmed');
  const finalInvoice = issued(await readDocuments(), invoiceKey);
  expect(finalInvoice?.id).toBeTruthy();
  await assertFinalInvoicePosting(page, 'hahitantsoa_event_draft_id', draft.id, finalInvoice!.id, total, [payment.id, balancePayment.id]);
});
