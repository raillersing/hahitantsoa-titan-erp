import fs from 'node:fs';
import { expect, test, type Page } from '@playwright/test';

/**
 * R01 Connected Chromium Acceptance (LOT H) — ZERO API MOCKING (`page.route` forbidden).
 *
 * Connects real Chromium -> real Vite dev proxy -> real Django WSGI/ASGI -> real PostgreSQL
 * + real private MEDIA_ROOT storage. Activated when `TITANSIGN_CONNECTED_E2E_CONFIG` points
 * to a JSON fixture file created by the connected acceptance harness.
 */

interface ConnectedE2EConfig {
  mode: 'off' | 'on';
  operatorUsername: string;
  operatorPassword: string;
  reviewerUsername: string;
  reviewerPassword: string;
  titanDossierId: string;
  hahiDossierId: string;
  paperScanDossierId: string;
  sampleScanPdfPath: string;
}

function loadConfig(): ConnectedE2EConfig | null {
  const cfgPath = process.env.TITANSIGN_CONNECTED_E2E_CONFIG;
  if (!cfgPath || !fs.existsSync(cfgPath)) return null;
  return JSON.parse(fs.readFileSync(cfgPath, 'utf-8')) as ConnectedE2EConfig;
}

async function loginViaRealUi(page: Page, username: string, password: string) {
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('heading', { name: /Connexion opérateur/i })).toBeVisible({
    timeout: 20_000,
  });
  await page.getByLabel(/Nom d’utilisateur/i).fill(username);
  await page.getByLabel(/^Mot de passe$/i).fill(password);
  await page.getByRole('button', { name: /^Se connecter$/i }).click();
  await expect(page.getByRole('heading', { name: /Connexion opérateur/i })).toHaveCount(0, {
    timeout: 20_000,
  });
}

async function openDossierDocumentsTab(page: Page, activity: 'titan' | 'hahitantsoa', dossierId: string) {
  const targetUrl = `/#reservation-detail/${encodeURIComponent(`${activity}:${dossierId}`)}`;
  await page.goto('/#dashboard', { waitUntil: 'domcontentloaded' });
  await page.goto(targetUrl, { waitUntil: 'domcontentloaded' });
  const docsTab = page.getByRole('button', { name: /Documents & Devis/i }).first();
  await expect(docsTab).toBeVisible({ timeout: 20_000 });
  await docsTab.click();
}

async function drawRealCanvasStroke(page: Page, canvasSelector: string) {
  const canvas = page.locator(canvasSelector);
  await expect(canvas).toBeVisible();
  await canvas.scrollIntoViewIfNeeded();
  const box = await canvas.boundingBox();
  expect(box).not.toBeNull();
  const { x, y, width, height } = box!;
  await page.mouse.move(x + width * 0.15, y + height * 0.35);
  await page.mouse.down();
  await page.mouse.move(x + width * 0.45, y + height * 0.65, { steps: 6 });
  await page.mouse.move(x + width * 0.78, y + height * 0.3, { steps: 6 });
  await page.mouse.up();
}

const cfg = loadConfig();

test.describe('TitanSign R01 Connected Chromium Acceptance (Real Django + PG)', () => {
  test.skip(!cfg, 'Set TITANSIGN_CONNECTED_E2E_CONFIG to run connected Django+PG acceptance');

  test('validates real connected Titan & Hahitantsoa flows (OFF or ON)', async ({ page }) => {
    test.setTimeout(120_000);
    const config = cfg!;
    const pageErrors: string[] = [];
    page.on('pageerror', err => pageErrors.push(err.message));

    await loginViaRealUi(page, config.operatorUsername, config.operatorPassword);

    if (config.mode === 'off') {
      await openDossierDocumentsTab(page, 'titan', config.titanDossierId);
      await expect(page.getByText('Contrat de location')).toBeVisible({ timeout: 20_000 });
      await page.waitForTimeout(800);
      await expect(page.getByTestId('titansign-dossier-section')).toHaveCount(0);

      await openDossierDocumentsTab(page, 'hahitantsoa', config.hahiDossierId);
      await expect(page.getByText('Contrat Officiel', { exact: true })).toBeVisible({
        timeout: 20_000,
      });
      await page.waitForTimeout(800);
      await expect(page.getByTestId('titansign-dossier-section')).toHaveCount(0);
      expect(pageErrors).toEqual([]);
      return;
    }

    // --- MODE ON: Autonomous dual-participant visual signing on Titan & Hahitantsoa ---
    for (const [activity, dossierId] of [
      ['titan', config.titanDossierId],
      ['hahitantsoa', config.hahiDossierId],
    ] as const) {
      await openDossierDocumentsTab(page, activity, dossierId);
      await expect(page.getByTestId('titansign-dossier-section')).toBeVisible({ timeout: 20_000 });

      // 1. Issue real signature request
      await page.getByRole('button', { name: /Générer une demande de signature/i }).click();
      await expect(page.getByTestId('titansign-workflow-stage')).toContainText(
        /Opérateur en attente/i,
        { timeout: 15_000 },
      );

      // 2. Preview exact original PDF before signing (real 200 application/pdf from Django)
      const [previewResp] = await Promise.all([
        page.waitForResponse(
          r => r.url().includes('/pdf/original/') && r.request().method() === 'GET',
        ),
        page.getByRole('button', { name: /Consulter le document exact avant signature/i }).click(),
      ]);
      expect(previewResp.status()).toBe(200);
      expect(previewResp.headers()['content-type']).toContain('application/pdf');

      // 3. Operator visual capture (consent unchecked by default -> check -> draw -> submit)
      await page.getByRole('button', { name: /Démarrer la capture visuelle interne/i }).click();
      const opBox = page.getByTestId('titansign-operator-capture-box');
      await expect(opBox).toBeVisible();
      const opConsent = opBox.getByRole('checkbox');
      await expect(opConsent).not.toBeChecked();
      await opConsent.check();
      await drawRealCanvasStroke(page, '[data-testid="titansign-operator-capture-box"] canvas');
      await opBox.getByRole('button', { name: /Soumettre la capture interne/i }).click();

      await expect(page.getByTestId('titansign-workflow-stage')).toContainText(
        /Client en attente/i,
        { timeout: 15_000 },
      );

      // 4. Bounded client counter signing mode -> autonomous finalization + real ERP projection!
      await expect(page.getByTestId('titansign-client-counter-setup')).toBeVisible();
      if (activity === 'titan') {
        const signerInput = page.getByLabel(/Nom du signataire client/i);
        await signerInput.fill('');
        await signerInput.fill('Élodie Rasoamanana-Andria');
        await page.getByLabel(/Qualité du signataire/i).selectOption('authorized_representative');
      }
      await page.getByRole('button', { name: /Ouvrir la signature client au poste/i }).click();
      const clientDialog = page.getByTestId('titansign-client-bounded-dialog');
      await expect(clientDialog).toBeVisible();
      const clientConsent = clientDialog.getByRole('checkbox');
      await expect(clientConsent).not.toBeChecked();
      await clientConsent.check();
      await drawRealCanvasStroke(page, '[data-testid="titansign-client-bounded-dialog"] canvas');
      await clientDialog
        .getByRole('button', { name: /Valider la signature client et finaliser/i })
        .click();

      await expect(page.getByTestId('titansign-workflow-stage')).toContainText(
        /projection ERP réussie/i,
        { timeout: 20_000 },
      );
      await expect(page.getByText(/Projeté dans l’ERP/i)).toBeVisible();

      // 5. Authorized download of real final stamped visual PDF
      const [signedResp] = await Promise.all([
        page.waitForResponse(
          r => r.url().includes('/pdf/signed/') && r.request().method() === 'GET',
        ),
        page.getByRole('button', { name: /Consulter le PDF signé/i }).first().click(),
      ]);
      expect(signedResp.status()).toBe(200);
      expect(signedResp.headers()['content-type']).toContain('application/pdf');
    }

    // --- MODE ON: Separate paper-scan upload + independent distinct-reviewer approval ---
    await openDossierDocumentsTab(page, 'titan', config.paperScanDossierId);
    await expect(page.getByTestId('titansign-dossier-section')).toBeVisible({ timeout: 20_000 });
    await page.getByRole('button', { name: /Générer une demande de signature/i }).click();
    await expect(page.getByText(/Demande active/i)).toBeVisible({ timeout: 15_000 });
    await page
      .getByLabel(/Fichier PDF signé sur papier/i)
      .setInputFiles(config.sampleScanPdfPath);
    await page.getByRole('button', { name: /Importer le PDF signé/i }).click();
    await expect(page.getByText(/Empreinte vérifiée par le serveur/i)).toBeVisible({
      timeout: 15_000,
    });

    // Switch to distinct reviewer session (clear cookies + reload -> real Django UI login)
    await page.context().clearCookies();
    await page.goto('/', { waitUntil: 'domcontentloaded' });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await loginViaRealUi(page, config.reviewerUsername, config.reviewerPassword);
    await openDossierDocumentsTab(page, 'titan', config.paperScanDossierId);
    await expect(page.getByTestId('titansign-dossier-section')).toBeVisible({ timeout: 20_000 });
    await page.getByLabel(/Note de revue indépendante/i).fill('Scan papier conforme vérifié');
    await page.getByRole('button', { name: /Approuver le scan/i }).click();
    await expect(page.getByText(/Revue indépendante approuvée/i)).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText(/Projeté dans l’ERP/i)).toBeVisible();

    expect(pageErrors).toEqual([]);
  });
});
