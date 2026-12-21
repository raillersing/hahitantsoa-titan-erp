import { expect, test, type Page } from '@playwright/test';
import { openCatalogue } from './helpers/sharedCatalogue';

// Provisioned by seed_browser_acceptance_titan_fixture in the isolated runtime job.
const fixtureName = 'E2E Titan matériel disponible';

async function assertFixtureInCatalogue(page: Page) {
  await expect(page.getByRole('heading', { name: 'Catalogue Matériels' })).toBeVisible();
  await page.getByRole('searchbox', { name: 'Rechercher un article' }).fill(fixtureName);
  await expect(page.getByRole('heading', { name: fixtureName, exact: true })).toBeVisible();
  const quantity = page.getByRole('spinbutton', { name: `Quantité pour ${fixtureName}`, exact: true });
  await expect(quantity).toHaveAttribute('max', '1');
  await quantity.fill('1');
  await expect(quantity).toHaveValue('1');
}

test('STOCK-SYNC : même référence initialement disponible dans les deux assistants', async ({ browser }) => {
  test.setTimeout(60_000);
  const titanContext = await browser.newContext();
  const hahitantsoaContext = await browser.newContext();
  try {
    const day = new Date();
    day.setDate(day.getDate() + 45);
    const periodDate = [day.getFullYear(), day.getMonth() + 1, day.getDate()]
      .map(part => String(part).padStart(2, '0'))
      .join('-');

    await test.step('Catalogue Titan', async () => {
      const page = await titanContext.newPage();
      await openCatalogue(page, 'titan', periodDate);
      await assertFixtureInCatalogue(page);
    });

    await test.step('Catalogue libre Hahitantsoa', async () => {
      const page = await hahitantsoaContext.newPage();
      await openCatalogue(page, 'hahitantsoa', periodDate);
      await assertFixtureInCatalogue(page);
    });
  } finally {
    await Promise.all([titanContext.close(), hahitantsoaContext.close()]);
  }
});
