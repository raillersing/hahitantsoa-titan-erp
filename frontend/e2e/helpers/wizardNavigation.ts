import { expect, type Locator, type Page } from '@playwright/test';

export async function advanceFromPeriod(page: Page, button: Locator, nextStep: number) {
  const [saved] = await Promise.all([
    page.waitForResponse(response => {
      const request = response.request();
      return request.method() === 'PUT'
        && /^\/api\/v1\/reservations\/wizard-sessions\/[^/]+\/$/.test(new URL(response.url()).pathname)
        && request.postDataJSON()?.step === nextStep;
    }),
    button.click(),
  ]);
  expect(saved.ok(), `Wizard step ${nextStep} returned HTTP ${saved.status()}`).toBe(true);
}
