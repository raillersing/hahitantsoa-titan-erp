import { createHash } from 'node:crypto';
import { expect, test, type Page } from '@playwright/test';
import { openCatalogue } from './helpers/sharedCatalogue';

declare const process: { env: Record<string, string | undefined> };

function dateFor(offset: number) {
  const day = new Date();
  day.setDate(day.getDate() + offset + Number(process.env.STOCK_SYNC_E2E_PERIOD_OFFSET ?? 0));
  return [day.getFullYear(), day.getMonth() + 1, day.getDate()].map(v => String(v).padStart(2, '0')).join('-');
}

async function ensureDemoPacks(page: Page) {
  const itemsResp = await page.request.get('/api/v1/inventory/items/');
  expect(itemsResp.ok()).toBe(true);
  const items = await itemsResp.json() as { id: string; code: string; name: string; rental_price: string }[];
  const shared = items.find(i => i.code === 'E2E-STOCK-SYNC-500');
  expect(shared).toBeDefined();

  const listResp = await page.request.get('/api/v1/material-packages/?include_inactive=true');
  expect(listResp.ok()).toBe(true);
  const existing = await listResp.json() as { id: string; name: string; price: string }[];

  const ensurePack = async (name: string, price: string, qty: number) => {
    const found = existing.find(p => p.name === name);
    if (found) return found;
    const cookies = await page.context().cookies();
    const csrf = cookies.find(c => c.name === 'csrftoken')?.value ?? '';
    const created = await page.request.post('/api/v1/material-packages/', {
      headers: csrf ? { 'X-CSRFToken': csrf } : undefined,
      data: {
        name,
        description: `Pack E2E ${qty} unités`,
        price,
        is_active: true,
        lines: [{ inventory_item: shared!.id, quantity: qty }],
      },
    });
    expect(created.status(), `Création ${name}`).toBe(201);
    return created.json();
  };

  const packA = await ensurePack('E2E-MP-PACK-A', '10000.00', 50);
  const packB = await ensurePack('E2E-MP-PACK-B', '25000.00', 100);
  return { shared: shared!, packA, packB };
}

for (const [domain, offset] of [['titan', 71], ['hahitantsoa', 73]] as const) {
  test(`MP-E2E multi-packs ${domain}: sélection, agrégation, blocage 501, persistance et zéro double facturation`, async ({ page }) => {
    test.setTimeout(2 * 60_000);
    await openCatalogue(page, domain, dateFor(offset));
    const { shared, packA, packB } = await ensureDemoPacks(page);

    // Reload so the freshly created packs are loaded from backend
    await page.reload({ waitUntil: 'domcontentloaded' });
    await openCatalogue(page, domain, dateFor(offset));

    const selector = page.getByTestId('multi-pack-selector');
    await expect(selector).toBeVisible({ timeout: 15_000 });

    // Add Pack A x4 (200 units) and Pack B x2 (200 units) => 400 units aggregated
    await selector.getByRole('button', { name: `Ajouter ${packA.name}` }).click();
    await selector.getByLabel(`Quantité du pack ${packA.name}`).fill('4');
    await selector.getByRole('button', { name: `Ajouter ${packB.name}` }).click();
    await selector.getByLabel(`Quantité du pack ${packB.name}`).fill('2');

    // Add 100 complementary individual units => total 500 units
    await page.getByRole('searchbox', { name: 'Rechercher un article' }).fill('E2E-STOCK-SYNC-500');
    await page.getByRole('spinbutton', { name: 'Quantité pour E2E-STOCK-SYNC-500', exact: true }).fill('100');

    // Verify aggregated demand displays 500 / 500 dispo and pack subtotal = 90 000 Ar
    await expect(selector.getByText(/E2E-STOCK-SYNC-500.*:\s*500/)).toBeVisible();
    await expect(selector.getByText(/Sous-total packs : 90\s000 Ar/)).toBeVisible();

    // Increasing Pack A to 5 would require 550 > 500 => BLOCKED with explicit feedback
    await selector.getByRole('button', { name: `Augmenter ${packA.name}` }).click();
    await expect(page.getByText(/550 requis.*500 disponible/)).toBeVisible();
    await expect(selector.getByLabel(`Quantité du pack ${packA.name}`)).toHaveValue('4');

    // Submit draft and verify backend persisted selections, aggregated 500 units, zero double billing
    await page.getByRole('button', { name: domain === 'titan' ? 'Aller à la Livraison' : 'Aller aux Services', exact: true }).click();
    const [draftResp] = await Promise.all([
      page.waitForResponse(r => r.request().method() === 'POST' && /\/wizard-sessions\/[^/]+\/draft\/$/.test(new URL(r.url()).pathname)),
      page.getByRole('button', { name: 'Vérifier le résumé' }).click(),
    ]);
    expect(draftResp.status()).toBe(201);
    const { draft } = await draftResp.json();
    expect(draft.package_selections).toHaveLength(2);
    expect(draft.lines).toEqual(expect.arrayContaining([
      expect.objectContaining({ inventory_item_id: shared.id, quantity: 500 }),
    ]));

    // Verify zero double billing: 4*10000 + 2*25000 + 100*unit_price
    const expectedExtra = 100 * Number(shared.rental_price || 0);
    const expectedMaterials = 90000 + expectedExtra;
    if (domain === 'titan') {
      expect(Number(draft.subtotal_amount)).toBe(expectedMaterials);
    } else {
      expect(Number(draft.logistics_amount)).toBe(expectedMaterials);
      expect(Number(draft.total_amount)).toBe(Number(draft.space_rental_amount) + expectedMaterials);
    }

    // Generate proforma PDF and verify SHA-256 bytes (real WeasyPrint can exceed 10s).
    await page.getByRole('button', { name: 'Générer Devis/Proforma', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Aperçu Proforma' })).toBeVisible();
    await expect(page.locator(`iframe[title*="${domain}.proforma.v1"]`)).toBeVisible({ timeout: 30_000 });
    const [pdfResp] = await Promise.all([
      page.waitForResponse(
        r => r.request().method() === 'POST' && /\/generate-pdf\/$/.test(new URL(r.url()).pathname),
        { timeout: 60_000 },
      ),
      page.getByRole('button', { name: 'Consulter les conditions financières' }).click(),
    ]);
    expect(pdfResp.ok()).toBe(true);
    const pdfMeta = await pdfResp.json();
    const dl = await page.request.get(`/api/v1/documents/instances/${pdfMeta.id}/pdf/`);
    expect(dl.ok()).toBe(true);
    const bytes = await dl.body();
    expect(bytes.subarray(0, 5).toString()).toBe('%PDF-');
    expect(createHash('sha256').update(bytes).digest('hex')).toBe(pdfMeta.pdf_content_checksum);

    // Reload dossier detail API to confirm persistence (packs AND aggregated 500 operational lines!)
    const draftUrl = domain === 'titan'
      ? `/api/v1/reservations/drafts/${draft.id}/`
      : `/api/v1/hahitantsoa/event-drafts/${draft.id}/`;
    const reloaded = await (await page.request.get(draftUrl)).json();
    expect(reloaded.package_selections).toHaveLength(2);
    expect(reloaded.lines).toEqual(expect.arrayContaining([
      expect.objectContaining({ inventory_item_id: shared.id, quantity: 500 }),
    ]));
  });
}
