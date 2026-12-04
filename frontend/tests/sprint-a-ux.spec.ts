import { test, expect } from '@playwright/test';

function makeRecruiterJwt() {
  const header = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url');
  const payload = Buffer.from(
    JSON.stringify({
      sub: 'rec-sprint-a',
      role: 'recruiter',
      tenant_id: 'ten-sprint-a',
      is_superadmin: false,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })
  ).toString('base64url');
  return `${header}.${payload}.sig`;
}

function buildMockCandidates(count: number) {
  return Array.from({ length: count }, (_, idx) => ({
    id: `cand-virt-${idx + 1}`,
    first_name: `Engineer${idx + 1}`,
    last_name: `Talent`,
    email: `eng${idx + 1}@example.com`,
    phone: '+1-555-0100',
    title: 'Senior Distributed Systems Engineer',
    current_company: `TechCorp ${idx + 1}`,
    location: 'Remote',
    score: 98 - (idx % 20),
    skills: ['Python', 'FastAPI', 'TypeScript', 'PostgreSQL'],
    experience_years: 6,
    status: idx % 3 === 0 ? 'shortlisted' : 'sourced',
    source: 'Resume Upload',
    ai_summary: 'Strong systems background matching core job criteria.',
    created_at: '2026-06-01T12:00:00Z',
  }));
}

test.describe('Sprint A UX Upgrades (cmdk, Vaul, PDF.js, TanStack Virtual)', () => {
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
          id: 'rec-sprint-a',
          email: 'recruiter@dvttalent.com',
          full_name: 'Sprint A Recruiter',
          role: 'recruiter',
          is_superadmin: false,
        }),
      });
    });

    await page.route('**/api/v1/tenants/me', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ id: 'ten-sprint-a', name: 'DVT Labs', onboarded: true }),
      });
    });

    await page.route('**/api/v1/billing/credits', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ credits_balance: 50 }),
      });
    });
  });

  test('opens cmdk Command Palette via Ctrl+K, filters commands, and navigates', async ({ page }) => {
    await page.route('**/api/v1/candidates**', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ items: [], total: 0, page: 1, page_size: 20 }),
      });
    });

    await page.goto('/dashboard/candidates', { waitUntil: 'networkidle' });
    await page.keyboard.press('Control+k');

    const dialog = page.getByTestId('cmdk-palette-dialog');
    await expect(dialog).toBeVisible();

    const input = dialog.getByRole('combobox');
    await input.fill('Approvals');
    await expect(dialog.getByText('Recruiter Approvals')).toBeVisible();
    await dialog.getByText('Recruiter Approvals').click();

    await expect(page).toHaveURL(/\/dashboard\/approvals/);
  });

  test('virtualizes large candidate pools via TanStack Virtual with bounded DOM rows', async ({ page }) => {
    const manyCandidates = buildMockCandidates(120);
    await page.route('**/api/v1/candidates?page=1', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ items: manyCandidates, total: 120, page: 1, page_size: 120 }),
      });
    });

    await page.goto('/dashboard/candidates?view=table', { waitUntil: 'networkidle' });

    const table = page.getByTestId('virtualized-candidate-table');
    await expect(table).toBeVisible();
    await expect(table.getByText('Virtualized view — 120 candidates')).toBeVisible();

    const mountedRows = await page.getByTestId('virtual-candidate-row').count();
    expect(mountedRows).toBeGreaterThan(0);
    expect(mountedRows).toBeLessThan(40);
  });

  test('opens Vaul Candidate Drawer, updates stage, downloads .ics, and renders dynamic PDF tab', async ({ page }) => {
    const sample = buildMockCandidates(3);
    let patchedStatus = '';
    let icsRequested = false;

    await page.route('**/api/v1/candidates?page=1', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ items: sample, total: 3, page: 1, page_size: 20 }),
      });
    });

    await page.route('**/api/v1/candidates/cand-virt-1/status**', async (route) => {
      patchedStatus = new URL(route.request().url()).searchParams.get('status') || '';
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'updated', new_status: patchedStatus }),
      });
    });

    await page.route('**/api/v1/candidates/cand-virt-1/interviews/ics**', async (route) => {
      icsRequested = true;
      await route.fulfill({
        status: 200,
        contentType: 'text/calendar; charset=utf-8',
        body: 'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nSUMMARY:Interview\r\nEND:VEVENT\r\nEND:VCALENDAR',
      });
    });

    await page.route('**/api/v1/candidates/cand-virt-1/resume/download', async (route) => {
      await route.fulfill({
        status: 404,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Resume not found' }),
      });
    });

    await page.goto('/dashboard/candidates?view=table', { waitUntil: 'networkidle' });
    await page.getByTestId('virtual-candidate-row').first().click();

    const drawer = page.getByTestId('candidate-vaul-drawer');
    await expect(drawer).toBeVisible();
    await expect(drawer.getByText('Engineer1 Talent')).toBeVisible();

    // Update stage inline inside Vaul drawer without leaving /dashboard/candidates
    await drawer.getByRole('button', { name: 'Interviewing' }).click();
    await expect.poll(() => patchedStatus).toBe('interviewing');

    // Trigger RFC 5545 .ics calendar invite download
    await drawer.getByRole('button', { name: /Download \.ics/i }).click();
    await expect.poll(() => icsRequested).toBe(true);

    // Switch to Inline Resume tab (dynamically loads PDF.js viewer client-side and shows clean fallback on 404)
    await drawer.getByRole('button', { name: 'Inline Resume' }).click();
    await expect(drawer.getByTestId('pdf-resume-fallback')).toBeVisible();

    // Close drawer via Escape or Close button
    await drawer.getByRole('button', { name: 'Close Drawer' }).click();
    await expect(drawer).toBeHidden();
  });
});
