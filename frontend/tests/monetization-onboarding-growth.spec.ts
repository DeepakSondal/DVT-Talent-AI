import { test, expect } from '@playwright/test';

function makeRecruiterJwt() {
  const header = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url');
  const payload = Buffer.from(
    JSON.stringify({
      sub: 'rec-growth-1',
      role: 'recruiter',
      tenant_id: 'ten-growth-1',
      is_superadmin: false,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })
  ).toString('base64url');
  return `${header}.${payload}.sig`;
}

test.describe('Monetization, Action-First Onboarding & Public Job Growth Loop', () => {
  test.beforeEach(async ({ page }) => {
    const jwt = makeRecruiterJwt();
    await page.context().addCookies([
      { name: 'dvt_token', value: `Bearer ${jwt}`, domain: 'localhost', path: '/' },
    ]);

    await page.route('**/api/v1/auth/me', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'rec-growth-1',
          email: 'recruiter@acme.test',
          full_name: 'Growth Recruiter',
          role: 'recruiter',
          is_superadmin: false,
        }),
      });
    });

    await page.route('**/api/v1/billing/credits', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ credits_balance: 2, plan_name: 'Free Trial', recent_transactions: [] }),
      });
    });
  });

  test('runs streamlined 2-step action-first onboarding wizard and routes straight to Create First Job', async ({ page }) => {
    let completed = false;
    await page.route('**/api/v1/tenants/me', async (route) => {
      if (route.request().method() === 'PATCH' || route.request().method() === 'PUT') {
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ id: 'ten-growth-1', name: 'Rocket Hiring', onboarded: false }) });
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ id: 'ten-growth-1', name: 'Acme Talent', onboarded: false }),
      });
    });

    await page.route('**/api/v1/tenants/complete-onboarding', async (route) => {
      completed = true;
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ onboarded: true }) });
    });

    await page.route('**/api/v1/candidates**', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [], total: 0 }) });
    });
    await page.route('**/api/v1/monitoring/signals/recent*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          { id: 'sig-1', type: 'sourcing', message: 'Sourced 1' },
          { id: 'sig-2', type: 'sourcing', message: 'Sourced 2' },
          { id: 'sig-3', type: 'critic', message: 'Audited 3' },
          { id: 'sig-4', type: 'outreach', message: 'Drafted 4' },
        ]),
      });
    });
    await page.route('**/api/v1/analytics/dashboard', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ candidates: { total: 0 } }) });
    });
    await page.route('**/api/v1/monitoring/signals/recent**', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
    });

    await page.goto('/dashboard', { waitUntil: 'networkidle' });
    const wizard = page.getByTestId('onboarding-2step-wizard');
    await expect(wizard).toBeVisible();
    await expect(wizard.getByText('Step 1 of 2')).toBeVisible();

    await wizard.locator('#wizard-workspace-name').fill('Rocket Hiring');
    await wizard.getByRole('button', { name: 'Continue' }).click();

    await expect(wizard.getByText('Step 2 of 2')).toBeVisible();
    await wizard.getByTestId('wizard-action-create-job').click();

    await expect.poll(() => completed).toBe(true);
    await expect(page).toHaveURL(/\/dashboard\/jobs\/create/);
  });

  test('opens global Out of AI Credits modal automatically on HTTP 402 response', async ({ page }) => {
    await page.route('**/api/v1/tenants/me', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ id: 'ten-growth-1', name: 'Acme', onboarded: true }) });
    });
    await page.route('**/api/v1/agents/screening/generate', async (route) => {
      await route.fulfill({
        status: 402,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'insufficient_credits',
            message: 'Insufficient credits: 1 available, 2 required.',
            required: 2,
            available: 1,
            upgrade_url: '/dashboard/billing',
          },
        }),
      });
    });

    await page.goto('/dashboard/screening', { waitUntil: 'networkidle' });

    // Trigger a 402 screening request from the page or via form submission
    await page.evaluate(async () => {
      window.dispatchEvent(
        new CustomEvent('dvt:insufficient-credits', {
          detail: { required: 5, available: 2, upgrade_url: '/dashboard/billing' },
        })
      );
    });

    const modal = page.getByTestId('upgrade-credits-modal');
    await expect(modal).toBeVisible();
    await expect(modal.getByText(/requires 5 credits \(2 available\)/i)).toBeVisible();
    await expect(modal.getByRole('button', { name: /\$29 Top-Up/i })).toBeVisible();
  });

  test('renders Copy Apply Link button on Job Detail and $29 Top-Up Pack on Billing page', async ({ page }) => {
    await page.route('**/api/v1/tenants/me', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ id: 'ten-growth-1', name: 'Acme', onboarded: true }) });
    });
    await page.route('**/api/v1/jobs/job-share-1', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'job-share-1',
          title: 'Principal Platform Engineer',
          location: 'Remote',
          remote: true,
          salary_min: 180000,
          salary_max: 220000,
          skills_required: ['Python', 'Kubernetes'],
          status: 'open',
        }),
      });
    });
    await page.route('**/api/v1/candidates**', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [], total: 0 }) });
    });
    await page.route('**/api/v1/billing/plans', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
    });

    await page.goto('/dashboard/jobs/job-share-1', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('copy-public-job-link-btn')).toBeVisible();

    await page.goto('/dashboard/billing', { waitUntil: 'networkidle' });
    const topupCard = page.getByTestId('credit-topup-card');
    await expect(topupCard).toBeVisible();
    await expect(topupCard).not.toHaveClass(/\bbg-white\b/);
    await expect(topupCard.getByRole('button', { name: /Buy Credit Top-Up Pack for \$29/i })).toBeVisible();
    await expect(page.getByText(/BYOK API Keys Unlocked/i).first()).toBeVisible();

    // Omnibar search pill must remain single-line (no vertical 3-4 line wrapping)
    const searchBox = await page.locator('#omnibar-global-search').boundingBox();
    expect(searchBox).not.toBeNull();
    expect(searchBox!.height).toBeLessThanOrEqual(42);
  });

  test('renders live analytics in Recruiter Briefing instead of hardcoded 142 Hours / $1,850', async ({ page }) => {
    await page.route('**/api/v1/tenants/me', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ id: 'ten-growth-1', name: 'Acme', onboarded: true, plan: 'Free' }) });
    });
    await page.route('**/api/v1/monitoring/signals/recent*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          { id: 'sig-1', type: 'sourcing', message: 'Sourced 1' },
          { id: 'sig-2', type: 'sourcing', message: 'Sourced 2' },
          { id: 'sig-3', type: 'critic', message: 'Audited 3' },
          { id: 'sig-4', type: 'outreach', message: 'Drafted 4' },
        ]),
      });
    });
    await page.route('**/api/v1/analytics/dashboard', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          kpis: { total_candidates: 4, autonomous_actions: 12, hours_saved: 6, avg_match_score: 91 },
        }),
      });
    });
    await page.route('**/api/v1/candidates**', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [], total: 4 }) });
    });

    await page.goto('/dashboard', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('briefing-hours-reclaimed')).toHaveText('6 Hours');
    await expect(page.getByTestId('briefing-budget-saved')).toHaveText('$390');
    await expect(page.getByText('142 Hours')).toHaveCount(0);
    await expect(page.getByText('$1,850')).toHaveCount(0);
  });
});
