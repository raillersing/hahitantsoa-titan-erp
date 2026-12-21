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
  await expect(page.getByRole('heading', { name: 'Aperçu Proforma' })).toBeVisible();
  // Wait for the async official preview iframe so layout expansion cannot swallow the click.
  await expect(page.locator(`iframe[title*="${domain}.proforma.v1"]`)).toBeVisible({ timeout: 30_000 });
  await submitDocuments(page, 'Consulter les conditions financières', [
    /\/wizard-sessions\/[^/]+\/proforma\/$/,
    /\/generate\/$/,
    /\/generate-pdf\/$/,
  ]);
  await expect(page.getByRole('heading', { name: 'Conditions financières' })).toBeVisible();
  await page.getByRole('button', { name: 'Passer à l’aperçu du contrat' }).click();
  const contractTemplateKey = domain === 'hahitantsoa' ? 'hahitantsoa.contract.v1' : 'titan.material_contract.v1';
  await expect(page.locator(`iframe[title*="${contractTemplateKey}"]`)).toBeVisible({ timeout: 30_000 });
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

for (const [id, winner, staleDomain, offset] of [
  ['SS-E2E-03A', 'titan', 'hahitantsoa', 55],
  ['SS-E2E-03B', 'hahitantsoa', 'titan', 59],
] as const) {
  test(`${id} soumission périmée (${staleDomain} vs ${winner})`, async ({ page, browser }) => {
    // Two complete contract and payment journeys plus preconfirmation revision check.
    test.setTimeout(2 * 60_000 + 30_000);
    const other = await browser.newContext();
    try {
      const date = dateFor(offset);
      const stale = await other.newPage();
      await open(stale, staleDomain, date, 500);
      await quantity(stale).fill('301');
      await open(page, winner, date, 500);
      await confirm(page, winner, 200);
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
        let signedDraftId: string | undefined;
        const result = await prepare(stale, staleDomain);
        const sessionId = new URL(result.url()).pathname.split('/').filter(Boolean).at(-2);
        if (result.ok()) {
          const { paid, id, draftUrl } = await signAndPay(stale, staleDomain, result);
          signedDraftUrl = draftUrl;
          signedDraftId = id;
          const queryParam = staleDomain === 'titan' ? 'reservation_draft_id' : 'hahitantsoa_event_draft_id';
          const dossier = await stale.request.get(draftUrl);
          const payments = await stale.request.get(`/api/v1/payments/?${queryParam}=${id}`);
          expect(dossier.ok()).toBe(true);
          expect(payments.ok()).toBe(true);
          expect((await dossier.json()).status).toBe('draft');
          expect(await payments.json()).toEqual([]);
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

        if (signedDraftUrl && signedDraftId) {
          // Direct PATCH on signed dossier must ALWAYS be refused.
          const staleCsrf = (await stale.context().cookies()).find(c => c.name === 'csrftoken')?.value ?? '';
          const directPatch = await stale.request.patch(signedDraftUrl, {
            headers: staleCsrf ? { 'X-CSRFToken': staleCsrf } : undefined,
            data: { lines: [{ inventory_item_id: item!.id, quantity: 300 }] },
          });
          expect(directPatch.status()).toBe(400);

          // Exercise the preconfirmation revision panel when enabled.
          const reviseBtn = stale.getByRole('button', { name: 'Réviser le contrat' });
          if (await reviseBtn.isVisible({ timeout: 5_000 }).catch(() => false)) {
            await reviseBtn.click();
            await stale.getByRole('spinbutton', { name: new RegExp(reference) }).fill('300');
            await stale.getByRole('textbox', { name: 'Motif' }).fill('Régularisation capacité 300');
            const [propResp] = await Promise.all([
              stale.waitForResponse(r =>
                r.request().method() === 'POST'
                && new RegExp(`/api/v1/documents/preconfirmation/${staleDomain}/${signedDraftId}/$`).test(new URL(r.url()).pathname),
              ),
              stale.getByRole('button', { name: 'Enregistrer la proposition' }).click(),
            ]);
            expect(propResp.ok()).toBe(true);
            const prop = await propResp.json();

            // Issue definitive contract PDF and verify SHA-256 bytes.
            // Real WeasyPrint PDF rendering for Hahitantsoa can exceed the 10s UI action timeout.
            const [issueResp] = await Promise.all([
              stale.waitForResponse(
                r =>
                  r.request().method() === 'POST'
                  && r.url().endsWith(`/preconfirmation/${staleDomain}/${signedDraftId}/${prop.id}/issue/`),
                { timeout: 60_000 },
              ),
              stale.getByRole('button', { name: 'Émettre le contrat définitif' }).click(),
            ]);
            expect(issueResp.ok()).toBe(true);
            const issued = await issueResp.json();
            const pdfResp = await stale.request.get(
              `/api/v1/documents/preconfirmation/${staleDomain}/${signedDraftId}/${prop.id}/issued.pdf`,
            );
            expect(pdfResp.ok()).toBe(true);
            const pdfBytes = await pdfResp.body();
            expect(pdfBytes.subarray(0, 5).toString()).toBe('%PDF-');
            expect(createHash('sha256').update(pdfBytes).digest('hex')).toBe(issued.issuance.pdf_sha256);

            // Snapshot previous signed contract PDF checksum before signing revision.
            const prevDocId = prop.previous_document_id;
            const prevDocMeta = await (await stale.request.get(`/api/v1/documents/instances/${prevDocId}/`)).json();
            const prevDocChecksum = prevDocMeta.pdf_content_checksum;

            // Create TitanSign request and complete real native dual-party signing.
            const tsBtn = stale.getByRole('button', { name: 'Créer la demande TitanSign' });
            await expect(tsBtn).toBeVisible({ timeout: 10_000 });
            const [tsResp] = await Promise.all([
              stale.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith('/titansign-request/')),
              tsBtn.click(),
            ]);
            expect(tsResp.status()).toBe(201);

            const drawStroke = async (canvas: import('@playwright/test').Locator) => {
              const box = await canvas.boundingBox();
              expect(box).not.toBeNull();
              await stale.mouse.move(box!.x + 30, box!.y + 30);
              await stale.mouse.down();
              await stale.mouse.move(box!.x + 120, box!.y + 60, { steps: 6 });
              await stale.mouse.move(box!.x + 180, box!.y + 40, { steps: 6 });
              await stale.mouse.up();
            };

            // Operator native visual capture
            await stale.getByRole('button', { name: 'Démarrer la capture visuelle interne' }).click();
            const opBox = stale.getByTestId('titansign-operator-capture-box');
            await expect(opBox).toBeVisible({ timeout: 10_000 });
            await opBox.locator('input[type="checkbox"]').check();
            await drawStroke(opBox.getByLabel('Zone de signature interne'));
            await opBox.getByRole('button', { name: 'Soumettre la capture interne' }).click();

            // Client native visual capture (bounded counter dialog)
            const clientSetup = stale.getByTestId('titansign-client-counter-setup');
            await expect(clientSetup).toBeVisible({ timeout: 15_000 });
            await clientSetup.getByLabel('Nom du signataire client').fill('Client E2E Signataire');
            await clientSetup.getByRole('button', { name: 'Ouvrir la signature client au poste' }).click();
            const clientDialog = stale.getByTestId('titansign-client-bounded-dialog');
            await expect(clientDialog).toBeVisible({ timeout: 10_000 });
            await clientDialog.locator('input[type="checkbox"]').check();
            await drawStroke(clientDialog.getByLabel('Zone de signature client interne'));
            await clientDialog.getByRole('button', { name: 'Valider la signature client et finaliser' }).click();

            // Manual finalize if exposed
            const finBtn = stale.getByRole('button', { name: 'Finaliser la signature interne' });
            if (await finBtn.isVisible({ timeout: 3_000 }).catch(() => false)) {
              await finBtn.click();
            }

            // Refresh revision status and verify ERP-SYNC applied the revision
            const refreshBtn = stale.getByRole('button', { name: 'Actualiser le statut' });
            await expect.poll(async () => {
              if (await refreshBtn.isVisible().catch(() => false)) await refreshBtn.click();
              const revJson = await (await stale.request.get(
                `/api/v1/documents/preconfirmation/${staleDomain}/${signedDraftId}/`,
              )).json();
              return revJson.proposals.find((p: { id: string }) => p.id === prop.id)?.state;
            }, { timeout: 25_000 }).toBe('applied');

            // Verify live dossier updated to 300 and previous signed PDF preserved untouched
            const updatedDossier = await (await stale.request.get(signedDraftUrl)).json();
            expect(updatedDossier.status).toBe('draft');
            expect(updatedDossier.lines).toEqual(expect.arrayContaining([
              expect.objectContaining({ inventory_item_id: item!.id, quantity: 300 }),
            ]));
            const prevBytes = await (await stale.request.get(`/api/v1/documents/instances/${prevDocId}/pdf/`)).body();
            expect(createHash('sha256').update(prevBytes).digest('hex')).toBe(prevDocChecksum);

            // Reopen deposit payment and confirm for the revised 300 units
            const titanStale = staleDomain === 'titan';
            const revisedDeposit = String(updatedDossier.required_deposit_amount);
            await stale.getByRole('spinbutton', {
              name: titanStale ? "Montant de l'acompte" : 'Montant du versement contractuel (Ar)',
              exact: true,
            }).fill(revisedDeposit);
            const reopenedPaid = await submit(
              stale,
              titanStale ? "Enregistrer et confirmer l'acompte" : 'Enregistrer et confirmer le versement',
              /\/payments\/deposits\/record\/$/,
            );
            await assertConfirmed(stale, reopenedPaid, signedDraftUrl);

            // Confirm zero remaining stock on the shared pool
            await open(page, winner, date, 0);
            const finalPayments = await (await stale.request.get(
              `/api/v1/payments/?${staleDomain === 'titan' ? 'reservation_draft_id' : 'hahitantsoa_event_draft_id'}=${signedDraftId}`,
            )).json();
            expect(finalPayments.length).toBe(1);
          } else {
            // Flag OFF guard verified: direct PATCH refused and zero side effects.
            expect(await directPatch.json()).toBeTruthy();
          }
        } else {
          await stale.goto('/#reservation-new');
          await stale.getByTestId(`wizard-session-${sessionId}`).getByRole('button', { name: 'Reprendre cette version serveur' }).click();
          await stale.getByRole('button', { name: 'Retour', exact: true }).click();
          await search(stale);
          await expect(quantity(stale)).toHaveAttribute('max', '300');
          await confirm(stale, staleDomain, 300);
          await open(page, winner, date, 0);
        }
      });
    } finally {
      await other.close();
    }
  });
}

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
