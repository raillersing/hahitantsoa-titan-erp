import { createHash } from "node:crypto";
import { expect, test, type Page, type Request, type Response } from '@playwright/test';
import { openCatalogue } from './helpers/sharedCatalogue';

declare const process: { env: Record<string, string | undefined> };

type Domain = 'titan' | 'hahitantsoa';
const reference = 'E2E-STOCK-SYNC-500';
const quantity = (page: Page) => page.getByRole('spinbutton', { name: `Quantité pour ${reference}`, exact: true });

function dateFor(offset: number) {
  const day = new Date();
  day.setDate(day.getDate() + offset + Number(process.env.STOCK_SYNC_E2E_PERIOD_OFFSET ?? 0));
  return [day.getFullYear(), day.getMonth() + 1, day.getDate()].map(value => String(value).padStart(2, '0')).join('-');
}

async function search(page: Page) {
  await page.getByRole('searchbox', { name: 'Rechercher un article' }).fill(reference);
}

async function open(page: Page, domain: Domain, date: string, capacity: number) {
  await openCatalogue(page, domain, date);
  await search(page);
  await expect(quantity(page)).toHaveAttribute('max', String(capacity));
}

async function submit(page: Page, label: string, path: RegExp) {
  const [response] = await Promise.all([
    page.waitForResponse(res => res.request().method() === 'POST' && path.test(new URL(res.url()).pathname)),
    page.getByRole('button', { name: label }).click(),
  ]);
  return response;
}

async function submitDocuments(page: Page, label: string, stages: RegExp[]) {
  const responses: Response[] = [];
  let next = 0;
  let resolveStages!: () => void;
  let rejectStages!: (error: Error) => void;
  const completion = new Promise<void>((resolve, reject) => {
    resolveStages = resolve;
    rejectStages = reject;
  });
  const matches = (request: Request) => request.method() === 'POST'
    && stages[next]?.test(new URL(request.url()).pathname);
  const collect = (response: Response) => {
    if (!matches(response.request())) return;
    responses.push(response);
    if (!response.ok()) {
      rejectStages(new Error(`Échec de ${stages[next]} : HTTP ${response.status()}`));
      return;
    }
    next += 1;
    if (next === stages.length) resolveStages();
  };
  const failed = (request: Request) => {
    if (matches(request)) {
      rejectStages(new Error(`Échec réseau de ${stages[next]} : ${request.failure()?.errorText}`));
    }
  };
  page.on('response', collect);
  page.on('requestfailed', failed);
  try {
    // The enclosing scenario owns the deadline. A real PDF can outlast a
    // per-request polling window while the wizard is still generating it.
    await Promise.all([completion, page.getByRole('button', { name: label }).click()]);
    for (const response of responses) {
      if (!new URL(response.url()).pathname.endsWith('/generate-pdf/')) continue;
      const pdf = await response.json();
      expect(pdf).toMatchObject({
        id: expect.stringMatching(/^[a-f0-9-]{36}$/),
        status: expect.stringMatching(/^(generated|issued)$/),
        pdf_content_checksum: expect.stringMatching(/^[0-9a-f]{64}$/),
      });
      const download = await page.request.get(`/api/v1/documents/instances/${pdf.id}/pdf/`);
      expect(download.ok(), "Téléchargement du PDF généré").toBe(true);
      const bytes = await download.body();
      expect(bytes.subarray(0, 5).toString()).toBe('%PDF-');
      expect(createHash('sha256').update(bytes).digest('hex')).toBe(pdf.pdf_content_checksum);
      const timing = response.request().timing();
      await test.info().attach('pdf-timing', {
        contentType: 'application/json',
        body: JSON.stringify({
          generate_ms: timing.responseEnd < 0 ? null : timing.responseEnd - timing.requestStart,
          bytes: bytes.length,
        }),
      });
    }
  } finally {
    page.off('response', collect);
    page.off('requestfailed', failed);
  }
}

async function prepare(page: Page, domain: Domain) {
  await page.getByRole('button', { name: domain === 'titan' ? 'Aller à la Livraison' : 'Aller aux Services', exact: true }).click();
  return submit(page, 'Vérifier le résumé', /\/wizard-sessions\/[^/]+\/draft\/$/);
}

async function signAndPay(page: Page, domain: Domain, draft: import("@playwright/test").Response) {
  expect(draft.status()).toBe(201);
  const { draft: { id } } = await draft.json();
  await page.getByRole('button', { name: 'Générer Devis/Proforma', exact: true }).click();
  await submitDocuments(page, 'Consulter les conditions financières', [
    /\/wizard-sessions\/[^/]+\/proforma\/$/,
    /\/generate\/$/,
    /\/generate-pdf\/$/,
  ]);
  await expect(page.getByRole('heading', { name: 'Conditions financières' })).toBeVisible();
  await page.getByRole('button', { name: 'Passer à l’aperçu du contrat' }).click();
  const contractStages = [/\/convert-to-contract\/$/, /\/generate\/$/, /\/generate-pdf\/$/];
  if (domain === 'hahitantsoa') {
    contractStages.push(/\/generate\/$/, /\/generate-pdf\/$/);
  }
  await submitDocuments(page, 'Générer le contrat et ouvrir le dossier', contractStages);
  await expect.poll(() => decodeURIComponent(new URL(page.url()).hash)).toBe(`#reservation-detail/${domain}:${id}`);
  return signAndRecordPayment(page, domain, id);
}

async function signAndRecordPayment(page: Page, domain: Domain, id: string) {
  const titan = domain === 'titan';
  const draftUrl = titan ? `/api/v1/reservations/drafts/${id}/` : `/api/v1/hahitantsoa/event-drafts/${id}/`;
  const sign = page.locator(titan ? '#titan-action-sign-contract' : '#hahi-action-sign-contract');
  const [signed] = await Promise.all([
    page.waitForResponse(res => res.request().method() === 'POST' && new URL(res.url()).pathname === `${draftUrl}contract-signed/`),
    sign.click(),
  ]);
  expect(signed.ok()).toBe(true);
  const details = await page.request.get(draftUrl);
  expect(details.ok()).toBe(true);
  const amount = String((await details.json()).required_deposit_amount);
  expect(Number(amount)).toBeGreaterThan(0);
  await page.getByRole('spinbutton', { name: titan ? "Montant de l'acompte" : 'Montant du versement contractuel (Ar)', exact: true }).fill(amount);
  const paid = await submit(page, titan ? "Enregistrer et confirmer l'acompte" : 'Enregistrer et confirmer le versement', /\/payments\/deposits\/record\/$/);
  return { paid, draftUrl, id };
}

async function confirm(page: Page, domain: Domain, count: number) {
  await quantity(page).fill(String(count));
  const { paid, draftUrl } = await signAndPay(page, domain, await prepare(page, domain));
  await assertConfirmed(page, paid, draftUrl);
}

async function assertConfirmed(page: Page, paid: import('@playwright/test').Response, draftUrl: string) {
  expect(paid.ok()).toBe(true);
  const status = async () => (await (await page.request.get(draftUrl)).json()).status;
  await expect.poll(status).toBe('confirmed');
  await page.reload();
  await expect.poll(status).toBe('confirmed');
}

for (const [id, first, second, offset] of [
  ['SS-E2E-01', 'titan', 'hahitantsoa', 51],
  ['SS-E2E-02', 'hahitantsoa', 'titan', 53],
] as const) {
  test(`${id} ${first} vers ${second}`, async ({ page, browser }) => {
    // Two complete contract and payment journeys plus a fresh catalogue read.
    test.setTimeout(2 * 60_000 + 30_000);
    const other = await browser.newContext();
    try {
      const date = dateFor(offset);
      const secondPage = await other.newPage();
      await test.step('Confirmer 200 sur les 500 unités', async () => {
        await open(page, first, date, 500);
        await confirm(page, first, 200);
      });
      await test.step('Limiter la demande à 300 et confirmer', async () => {
        await open(secondPage, second, date, 300);
        await quantity(secondPage).fill('301');
        await expect(quantity(secondPage)).toHaveValue('300');
        await expect(secondPage.getByText('Maximum disponible : 300', { exact: true })).toBeVisible();
        await confirm(secondPage, second, 300);
      });
      await test.step('Vérifier zéro après les deux confirmations', async () => {
        await open(page, first, date, 0);
        await page.reload();
        await open(page, first, date, 0);
      });
    } finally {
      await other.close();
    }
  });
}

test('SS-E2E-03 soumission depuis un catalogue périmé', async ({ page, browser }) => {
  // The stale flow also performs two complete contract and payment journeys.
  test.setTimeout(2 * 60_000 + 30_000);
  const other = await browser.newContext();
  try {
    const date = dateFor(55);
    const stale = await other.newPage();
    await open(stale, 'hahitantsoa', date, 500);
    await quantity(stale).fill('301');
    await open(page, 'titan', date, 500);
    await confirm(page, 'titan', 200);
    let editedDraft: string | undefined;
    await test.step('Revalider la demande obsolète de 301', async () => {
      const inventory = await stale.request.get('/api/v1/inventory/items/');
      expect(inventory.ok()).toBe(true);
      const item = (await inventory.json() as { id: string; code: string }[]).find(row => row.code === reference);
      expect(item).toBeDefined();
      const movementUrl = `/api/v1/inventory/stock-movements/?inventory_item=${item!.id}`;
      const before = await stale.request.get(movementUrl);
      expect(before.ok()).toBe(true);
      const movements = await before.json();
      let signedDraftUrl: string | undefined;
      const result = await prepare(stale, 'hahitantsoa');
      const sessionId = new URL(result.url()).pathname.split('/').filter(Boolean).at(-2);
      if (result.ok()) {
        const { paid, id, draftUrl } = await signAndPay(stale, 'hahitantsoa', result);
        signedDraftUrl = draftUrl;
        const dossier = await stale.request.get(draftUrl);
        const payments = await stale.request.get(`/api/v1/payments/?hahitantsoa_event_draft_id=${id}`);
        expect(dossier.ok()).toBe(true);
        expect(payments.ok()).toBe(true);
        expect.soft((await dossier.json()).status).toBe('draft');
        expect.soft(await payments.json()).toEqual([]);
        expect(paid.status()).toBe(400);
        expect(await paid.json()).toMatchObject({
          blockers: ['active_availability_conflict'],
          detail: expect.stringContaining('Conflit de disponibilité'),
        });
      }
      const after = await stale.request.get(movementUrl);
      expect(after.ok()).toBe(true);
      expect(await after.json()).toEqual(movements);
      await expect(stale.getByText(/conflit de disponibilité|stock insuffisant|indisponible/i).last()).toBeVisible();

      if (signedDraftUrl) {
        const refreshed = await other.newPage();
        try {
          await open(refreshed, 'hahitantsoa', date, 300);
        } finally {
          await refreshed.close();
        }
        await stale.getByRole('button', { name: 'Demander un avenant' }).click();
        await stale.getByPlaceholder(/Ex: Rajout de 50 convives/i).fill('Corriger la capacité disponible à 300');
        const next = stale.getByRole('button', { name: /Suivant/ });
        await next.click();
        await next.click();
        await next.click();
        const lineQuantity = stale.getByRole('spinbutton', { name: '', exact: true });
        await expect(lineQuantity).toHaveValue('301');
        await lineQuantity.fill('300');
        await next.click();
        const [revision] = await Promise.all([
          stale.waitForResponse(response =>
            response.request().method() === 'PATCH' && new URL(response.url()).pathname === signedDraftUrl),
          stale.getByRole('button', { name: /Valider et Créer l.Avenant/i }).click(),
        ]);
        expect(revision.ok(), 'La modification du dossier signé doit passer par une révision du contrat').toBe(true);
        const updated = await revision.json();
        expect(updated.lines).toEqual(expect.arrayContaining([
          expect.objectContaining({ inventory_item_id: item!.id, quantity: 300 }),
        ]));
        expect(updated.contract_signed_at, 'Les 300 unités corrigées exigent une nouvelle signature').toBeNull();
        editedDraft = updated.id;
      } else {
        await stale.goto('/#reservation-new');
        await stale.getByTestId(`wizard-session-${sessionId}`).getByRole('button', { name: 'Reprendre cette version serveur' }).click();
        await stale.getByRole('button', { name: 'Retour', exact: true }).click();
        await search(stale);
        await expect(quantity(stale)).toHaveAttribute('max', '300');
      }
    });
    if (editedDraft) {
      const [contract] = await Promise.all([
        stale.waitForResponse(res => res.request().method() === 'POST' && /\/generate-pdf\/$/.test(new URL(res.url()).pathname)),
        stale.locator('#hahi-action-generate-contract').or(stale.locator('#hahi-action-renew-contract')).click(),
      ]);
      expect(contract.ok()).toBe(true);
      const { paid, draftUrl } = await signAndRecordPayment(stale, 'hahitantsoa', editedDraft);
      await assertConfirmed(stale, paid, draftUrl);
    } else {
      await confirm(stale, 'hahitantsoa', 300);
    }
    await open(page, 'titan', date, 0);
  } finally {
    await other.close();
  }
});

test('SS-E2E-04 conflit de version dans deux onglets', async ({ page, context }) => {
  test.setTimeout(60_000);
  const date = dateFor(57);
  await open(page, 'titan', date, 500);
  const isSave = (count: number) => (res: import('@playwright/test').Response) =>
    res.request().method() === 'PUT'
    && /\/wizard-sessions\/[^/]+\/$/.test(new URL(res.url()).pathname)
    && res.request().postDataJSON()?.state?.selectedMaterials?.some(
      (row: { name: string; quantity: number }) => row.name === reference && row.quantity === count,
    );
  const [initial] = await Promise.all([page.waitForResponse(isSave(1)), quantity(page).fill('1')]);
  expect(initial.ok()).toBe(true);
  const sessionId = new URL(initial.url()).pathname.split("/").filter(Boolean).at(-1);
  expect(sessionId).toBeTruthy();
  const second = await context.newPage();
  await second.goto('/#reservation-new');
  const tutorial = second.getByRole('button', { name: 'Ne plus proposer sur cet appareil' });
  if (await tutorial.isVisible()) await tutorial.click();
  await second.getByTestId(`wizard-session-${sessionId}`).getByRole('button', { name: 'Reprendre cette version serveur' }).click();
  await search(second);
  await expect(quantity(second)).toHaveValue('1');

  // Restoring can save an updated snapshot, so use that tab as the current writer.
  const [saved] = await Promise.all([second.waitForResponse(isSave(2)), quantity(second).fill('2')]);
  expect(saved.ok()).toBe(true);
  const [conflict] = await Promise.all([page.waitForResponse(isSave(3)), quantity(page).fill('3')]);
  expect(conflict.status()).toBe(409);
  expect(await conflict.json()).toMatchObject({ code: 'wizard_version_conflict' });
  await expect(page.getByText(/une autre version est enregistrée/i)).toBeVisible();
  await page.getByRole('button', { name: 'Choisir une version serveur à reprendre' }).click();
  await page.getByTestId(`wizard-session-${sessionId}`).getByRole('button', { name: 'Reprendre cette version serveur' }).click();
  await search(page);
  await expect(quantity(page)).toHaveValue('2');
  const [resolved] = await Promise.all([page.waitForResponse(isSave(4)), quantity(page).fill('4')]);
  expect(resolved.ok()).toBe(true);
  const persisted = await page.request.get(resolved.url());
  expect(persisted.ok()).toBe(true);
  expect((await persisted.json()).state.selectedMaterials).toEqual(
    expect.arrayContaining([expect.objectContaining({ name: reference, quantity: 4 })]),
  );
});
