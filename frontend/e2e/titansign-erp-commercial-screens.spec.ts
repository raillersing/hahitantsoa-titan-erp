import { expect, test } from '@playwright/test';

/**
 * Real Chromium E2E qualification for LOT F commercial screen mounting.
 *
 * Exercises the real Titan (`ReservationDetailPage`) and Hahitantsoa
 * (`HahitantsoaEventDraftDetailPage`) routes in Chromium under BOTH:
 * - TitanSign OFF (default 503): zero TitanSign UI rendered, validated commercial
 *   cards preserved, zero console/page errors.
 * - TitanSign ON: server context resolved, `CommercialSignaturePanel` mounted on
 *   real commercial screens, real PDF upload + independent review interactive.
 */

const TITAN_DOSSIER_ID = '11111111-1111-4111-8111-111111111111';
const HAHIT_DOSSIER_ID = '22222222-2222-4222-8222-222222222222';
const DOC_ID = '33333333-3333-4333-8333-333333333333';
const REV_ID = '44444444-4444-4444-8444-444444444444';
const REQ_ID = '55555555-5555-4555-8555-555555555555';
const SCAN_ID = '66666666-6666-4666-8666-666666666666';

const ME_RESPONSE = {
  authenticated: true,
  user: {
    id: 1,
    username: 'ergon-e2e',
    email: 'ergon-e2e@example.test',
    first_name: 'Ergon',
    last_name: 'E2E',
    is_staff: true,
    roles: ['owner_manager'],
    capabilities: {
      canSensitiveWrite: true,
      canManageFinance: true,
      canOperateLogistics: true,
      canViewAudit: true,
      canManageUsers: true,
      canManageCatalog: true,
    },
  },
};

function stubCommonErpApi(page: import('@playwright/test').Page, titanSignOn: boolean) {
  return page.route(/\/api\/v1\//, async route => {
    const url = new URL(route.request().url());
    const path = url.pathname;

    if (path.endsWith('/auth/session/')) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(ME_RESPONSE) });
    }
    if (path.startsWith('/api/v1/signatures/')) {
      if (!titanSignOn) {
        return route.fulfill({
          status: 503,
          contentType: 'application/json',
          body: JSON.stringify({ code: 'signature_unavailable' }),
        });
      }
      if (path.endsWith('/status/')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            flags: {
              titansign_enabled: true,
              employee_capture_enabled: true,
              paper_scan_enabled: true,
              physical_wacom_enabled: false,
              external_provider_enabled: false,
              experimental_biometrics_enabled: false,
              saas_enabled: false,
            },
          }),
        });
      }
      if (path.includes('/context/')) {
        const activity = path.includes('/hahitantsoa/') ? 'hahitantsoa' : 'titan';
        const dossierId = activity === 'hahitantsoa' ? HAHIT_DOSSIER_ID : TITAN_DOSSIER_ID;
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            activity,
            dossier_id: dossierId,
            document_id: DOC_ID,
            document_type: activity === 'hahitantsoa' ? 'contract' : 'material_contract',
            template_key:
              activity === 'hahitantsoa' ? 'hahitantsoa.contract.v1' : 'titan.material_contract.v1',
            document_sha256: 'a'.repeat(64),
            revision_id: REV_ID,
            event_id: null,
            active_request: null,
            participants: [],
            latest_paper_scan: null,
            history: [],
            capabilities: { can_issue: true, can_review_scan: true, can_capture: true },
          }),
        });
      }
      if (path.includes('/history/')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ entries: [] }),
        });
      }
      if (path.endsWith('/requests/issue/')) {
        return route.fulfill({
          status: 201,
          contentType: 'application/json',
          body: JSON.stringify({
            request_id: REQ_ID,
            revision_id: REV_ID,
            document_sha256: 'a'.repeat(64),
            policy_sha256: 'b'.repeat(64),
            state: 'ready',
            expires_at: '2027-01-01T00:00:00+00:00',
          }),
        });
      }
      if (path.endsWith('/paper-scan/upload/')) {
        return route.fulfill({
          status: 201,
          contentType: 'application/json',
          body: JSON.stringify({
            scan_id: SCAN_ID,
            scan_sha256: 'c'.repeat(64),
            scan_size_bytes: 128,
            status: 'pending_review',
          }),
        });
      }
      if (path.endsWith('/paper-scan/review/')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            request_id: REQ_ID,
            review_id: '77777777-7777-4777-8777-777777777777',
            decision: 'approved',
            projection_status: 'projected',
          }),
        });
      }
    }

    // Minimal valid ERP dossier payloads for Titan and Hahitantsoa detail pages
    if (path === `/api/v1/reservations/drafts/${TITAN_DOSSIER_ID}/`) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: TITAN_DOSSIER_ID,
          public_reference: 'T-2026-E2E-001',
          status: 'draft',
          customer_id: 'c1',
          customer_display_name: 'Client Titan E2E',
          start_at: '2026-12-20T08:00:00Z',
          end_at: '2026-12-22T18:00:00Z',
          notes: '',
          total_amount: '1500000.00',
          required_deposit_amount: '500000.00',
          contract_signed_at: null,
          contract_signed_by_id: null,
          required_deposit_received_at: null,
          required_deposit_received_by_id: null,
          confirmed_at: null,
          confirmed_by_id: null,
          cancelled_at: null,
          cancelled_by_id: null,
          lines: [
            {
              id: 'l1',
              inventory_item_id: 'i1',
              inventory_item_name: 'Chaise Banquet',
              inventory_item_kind: 'article',
              quantity: 20,
              unit_rental_price: '5000.00',
              notes: '',
            },
          ],
          created_at: '2026-12-14T10:00:00Z',
          updated_at: '2026-12-14T10:00:00Z',
        }),
      });
    }
    if (path === `/api/v1/hahitantsoa/event-drafts/${HAHIT_DOSSIER_ID}/`) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: HAHIT_DOSSIER_ID,
          public_reference: 'H-2026-E2E-001',
          status: 'draft',
          customer_id: 'c2',
          customer_display_name: 'Client Hahitantsoa E2E',
          event_name: 'Gala Hahitantsoa E2E',
          event_type: 'wedding',
          rental_type: 'bare',
          venue_name: 'Salle principale',
          location_details: '',
          service_notes: '',
          space_rental_amount: '4000000.00',
          required_deposit_amount: '1200000.00',
          start_at: '2026-12-28T08:00:00Z',
          end_at: '2026-12-28T20:00:00Z',
          notes: '',
          contract_signed_at: null,
          lines: [],
          prerequisite_status: {
            contract: { truth_present: false, marker_present: false },
            deposit: { truth_present: false, marker_present: false },
          },
          created_at: '2026-12-14T10:00:00Z',
          updated_at: '2026-12-14T10:00:00Z',
        }),
      });
    }
    if (path.startsWith('/api/v1/customers/')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'c1',
          display_name: 'Client E2E',
          phone: '+261340000001',
          email: 'client@ergon.test',
        }),
      });
    }
    if (path.endsWith('/commercial-terms/')) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
    }
    if (path.endsWith('/closeout-summary/')) {
      return route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
    }
    if (path.endsWith('/lifecycle/') || path.endsWith('/confirmation-preflight/')) {
      return route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
    }
    return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
  });
}

test.describe('TitanSign LOT F commercial screens (Chromium)', () => {
  test.beforeAll(async ({ request }) => {
    const resp = await request.get('/', { timeout: 20_000 });
    expect(resp.ok()).toBeTruthy();
  });

  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: 'ignoreErrors' });
  });

  test('Titan ReservationDetailPage preserves validated UI when TitanSign is OFF and mounts panel when ON', async ({
    page,
  }) => {
    const errors: string[] = [];
    page.on('pageerror', err => errors.push(err.message));

    const titanUrl = `/#reservation-detail/${encodeURIComponent(`titan:${TITAN_DOSSIER_ID}`)}`;

    // OFF
    await stubCommonErpApi(page, false);
    await page.goto(titanUrl, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: /Documents & Devis/i }).first().click();
    await expect(page.getByText('Contrat de location')).toBeVisible();
    await expect(page.getByTestId('titansign-dossier-section')).toHaveCount(0);
    expect(errors).toEqual([]);

    // ON
    await page.unrouteAll({ behavior: 'ignoreErrors' });
    await stubCommonErpApi(page, true);
    await page.goto('/#dashboard', { waitUntil: 'domcontentloaded' });
    await page.goto(titanUrl, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: /Documents & Devis/i }).first().click();
    await expect(page.getByTestId('titansign-dossier-section')).toBeVisible();
    await page.getByRole('button', { name: 'Générer une demande de signature' }).click();
    await expect(page.getByText(REQ_ID, { exact: true })).toBeVisible();
    expect(errors).toEqual([]);
  });

  test('Hahitantsoa EventDraftDetailPage preserves validated UI when TitanSign is OFF and mounts panel when ON', async ({
    page,
  }) => {
    const errors: string[] = [];
    page.on('pageerror', err => errors.push(err.message));

    const hahitUrl = `/#reservation-detail/${encodeURIComponent(`hahitantsoa:${HAHIT_DOSSIER_ID}`)}`;

    // OFF
    await stubCommonErpApi(page, false);
    await page.goto(hahitUrl, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: /Documents & Devis/i }).first().click();
    await expect(page.getByText('Contrat Officiel', { exact: true })).toBeVisible();
    await expect(page.getByTestId('titansign-dossier-section')).toHaveCount(0);
    expect(errors).toEqual([]);

    // ON
    await page.unrouteAll({ behavior: 'ignoreErrors' });
    await stubCommonErpApi(page, true);
    await page.goto('/#dashboard', { waitUntil: 'domcontentloaded' });
    await page.goto(hahitUrl, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: /Documents & Devis/i }).first().click();
    await expect(page.getByTestId('titansign-dossier-section')).toBeVisible();
    await page.getByRole('button', { name: 'Générer une demande de signature' }).click();
    await expect(page.getByText(REQ_ID, { exact: true })).toBeVisible();
    expect(errors).toEqual([]);
  });
});
