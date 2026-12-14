import { expect, test, type Page } from '@playwright/test';

/**
 * TS-016 preparation: browser-only synthetic fixture, no ERP route, no server
 * mutation, no device or biometric data. Requires the existing Vite dev server.
 * Run explicitly: npm exec playwright -- test e2e/titansign-visual-fixture.spec.ts --project='Desktop Chrome'
 */
async function mountFixture(page: Page, pageErrors: Error[]) {
  page.on('pageerror', err => pageErrors.push(err));
  await page.route('**/__titansign_visual_fixture__', route => route.fulfill({
    contentType: 'text/html; charset=utf-8',
    body: `<!doctype html><html lang="fr"><head><title>TitanSign fixture</title></head>
      <body><canvas width="600" height="200" style="width:600px;height:200px;display:block;border:0" tabindex="0" aria-label="Zone de test"></canvas>
      <button id="allow">Autoriser</button><button id="revoke">Révoquer</button>
      <button id="clear">Effacer</button><output id="status">loading</output>
      <script type="module">
        import { bindVisualCapture } from '/src/features/signatures/capture/pointerCapture.ts';
        import { paintVisualInk } from '/src/features/signatures/capture/visualInk.ts';
        const canvas = document.querySelector('canvas');
        const ctx = canvas.getContext('2d');
        if (!ctx) throw Error('canvas unavailable');
        const status = document.getElementById('status');
        const capture = bindVisualCapture(canvas, state => {
          paintVisualInk(ctx, state.drawing, 600, 200);
          status.textContent = state.status + ':' + String(state.hasVisual);
        });
        capture.setConsent(false);
        document.getElementById('allow').addEventListener('click', () => capture.setConsent(true));
        document.getElementById('revoke').addEventListener('click', () => capture.setConsent(false));
        document.getElementById('clear').addEventListener('click', () => capture.clear());
        canvas.addEventListener('pointerdown', () => canvas.focus(), { capture: true });
      </script></body></html>`,
  }));
  await page.goto('/__titansign_visual_fixture__', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#status')).toHaveText('consent_required:false');
  expect(pageErrors).toEqual([]);
}

test.beforeAll(async ({ request }) => {
  // Deterministic Vite module-graph warmup before test timers start so cold
  // worktrees without node_modules/.vite do not stall page.goto on first test.
  for (const modulePath of [
    '/src/features/signatures/capture/pointerCapture.ts',
    '/src/features/signatures/capture/visualInk.ts',
  ]) {
    const response = await request.get(modulePath, { timeout: 60000 });
    expect(response.ok(), `Vite failed to compile ${modulePath}: ${response.status()}`).toBe(true);
  }
});

test.afterEach(async ({ page }) => {
  await page.unroute('**/__titansign_visual_fixture__');
});

async function inkExists(page: Page) {
  return page.locator('canvas').evaluate((element: HTMLCanvasElement) => {
    const ctx = element.getContext('2d');
    if (!ctx) throw new Error('canvas unavailable');
    const pixels = ctx.getImageData(0, 0, element.width, element.height).data;
    return pixels.some((value, index) => index % 4 === 3 && value !== 0);
  });
}

async function mouseStroke(page: Page) {
  const bounds = await page.locator('canvas').boundingBox();
  if (!bounds) throw new Error('canvas unavailable');
  await page.mouse.move(bounds.x + 40, bounds.y + 50);
  await page.mouse.down();
  await page.mouse.move(bounds.x + 240, bounds.y + 100, { steps: 5 });
  await page.mouse.up();
}

test('real mouse capture requires opt-in and clears pixels on revoke', async ({ page }) => {
  const pageErrors: Error[] = [];
  await mountFixture(page, pageErrors);
  await mouseStroke(page);
  await expect(page.locator('#status')).toHaveText('consent_required:false');
  expect(await inkExists(page)).toBe(false);
  await page.getByRole('button', { name: 'Autoriser' }).click();
  await mouseStroke(page);
  await expect(page.locator('#status')).toHaveText('ready:true');
  expect(await inkExists(page)).toBe(true);
  await page.getByRole('button', { name: 'Révoquer' }).click();
  await expect(page.locator('#status')).toHaveText('consent_required:false');
  expect(await inkExists(page)).toBe(false);
  expect(pageErrors).toEqual([]);
});

test('Escape cancels a real active pointer without completing the stroke', async ({ page }) => {
  const pageErrors: Error[] = [];
  await mountFixture(page, pageErrors);
  await page.getByRole('button', { name: 'Autoriser' }).click();
  const bounds = await page.locator('canvas').boundingBox();
  if (!bounds) throw new Error('canvas unavailable');
  await page.mouse.move(bounds.x + 40, bounds.y + 50);
  await page.mouse.down();
  await page.mouse.move(bounds.x + 200, bounds.y + 100, { steps: 3 });
  await expect(page.locator('#status')).toHaveText('capturing:false');
  await page.keyboard.press('Escape');
  await page.mouse.up();
  await expect(page.locator('#status')).toHaveText('ready:false');
  expect(await inkExists(page)).toBe(false);
  expect(pageErrors).toEqual([]);
});
