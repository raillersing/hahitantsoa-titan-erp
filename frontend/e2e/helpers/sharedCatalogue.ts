import { expect, type Page } from '@playwright/test';
import { advanceFromPeriod } from './wizardNavigation';

async function openAssistant(page: Page, username: string) {
  await page.goto('/#reservation-new', { waitUntil: 'domcontentloaded' });
  const login = page.getByRole('heading', { name: 'Connexion opérateur' });
  const assistant = page.getByRole('heading', { name: 'Assistant de Création' });
  const recovery = page.getByRole('dialog', { name: 'Parcours de réservation en cours' });
  const wizard = assistant.or(recovery).first();
  await expect(login.or(wizard).first()).toBeVisible({ timeout: 15_000 });
  if (await login.isVisible()) {
    await page.getByRole('textbox', { name: 'Nom d’utilisateur' }).fill(username);
    await page.getByLabel('Mot de passe', { exact: true }).fill('admin');
    await page.getByRole('button', { name: 'Se connecter' }).click();
    await expect(wizard).toBeVisible({ timeout: 15_000 });
  }
  if (await recovery.isVisible()) {
    await recovery.getByRole('button', { name: /Nouvelle réservation$/ }).click();
  }
  await expect(assistant).toBeVisible();
  const tutorial = page.getByRole('button', { name: 'Ne plus proposer sur cet appareil' });
  if (await tutorial.isVisible()) await tutorial.click();
  await page.getByText('Commencer par le client', { exact: true }).click();
  const client = username === 'runtime-titan' ? 'Client demo Titan' : 'Client demo Hahitantsoa';
  await page.locator('[data-testid^="client-select-"]').filter({ hasText: client }).click();
  await page.getByRole('button', { name: 'Continuer' }).click();
}

export async function openCatalogue(page: Page, domain: "titan" | "hahitantsoa", periodDate: string) {
  if (domain === "titan") {
    await openAssistant(page, 'runtime-titan');
    await page.getByText('Titan Rental', { exact: true }).click();
    await advanceFromPeriod(page, page.getByRole('button', { name: 'Continuer' }), 3);
    await expect(page.getByRole('heading', { name: 'Détails Location (Titan)' })).toBeVisible();
    await page.getByLabel('Nom du lieu').fill('Dépôt de recette STOCK-SYNC');
    await page.getByLabel('Commune ou ville').fill('Antananarivo');
    await page.getByLabel('Adresse complète').fill('Adresse de recette STOCK-SYNC');
    await page.getByLabel('Date début de location').fill(periodDate);
    await page.getByLabel('Date fin de location').fill(periodDate);
    await page.getByLabel('Heure de début de location').fill('09:00');
    await page.getByLabel('Heure de fin de location').fill('20:00');
    await advanceFromPeriod(page, page.getByRole('button', { name: 'Aller au catalogue', exact: true }), 4);
    return;
  }
  await openAssistant(page, 'runtime-hahit');
  await page.getByRole('heading', { name: 'Hahitantsoa', exact: true }).click();
  await advanceFromPeriod(page, page.getByRole('button', { name: 'Continuer' }), 3);
  await expect(page.getByRole('heading', { name: 'Détails Événement (Hahitantsoa)' })).toBeVisible();
  await page.getByRole('combobox').filter({ has: page.getByRole('option', { name: 'Autre', exact: true }) }).selectOption('Autre');
  await page.getByPlaceholder("Préciser le type d'événement").fill('Recette STOCK-SYNC');
  await page.getByRole('radio', { name: 'Location + logistique', exact: true }).check();
  await page.getByLabel('Date début événement').fill(periodDate);
  await page.getByLabel('Heure début événement').fill('09:00');
  await page.getByRole('radio', { name: /Fête de jour/ }).check();
  await expect(page.getByLabel('Date fin événement')).toHaveValue(periodDate);
  await expect(page.getByLabel('Heure fin événement')).toHaveValue('20:00');
  await advanceFromPeriod(page, page.getByRole('button', { name: 'Aller au catalogue / articles et packs', exact: true }), 4);
  await page.getByRole('button', { name: 'Ouvrir le catalogue sans package', exact: true }).first().click();
}
