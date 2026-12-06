import { test, expect } from '@playwright/test';

function makeRecruiterJwt() {
  const header = Buffer.from(JSON.stringify({ alg: 'HS256', typ: 'JWT' })).toString('base64url');
  const payload = Buffer.from(
    JSON.stringify({
      sub: 'rec-sprint-b',
      role: 'recruiter',
      tenant_id: 'ten-sprint-b',
      is_superadmin: false,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })
  ).toString('base64url');
  return `${header}.${payload}.sig`;
}

test.describe('Sprint B Productivity, Rich Editing & Compliance UX', () => {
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
          id: 'rec-sprint-b',
          email: 'recruiter@dvttalent.com',
          full_name: 'Sprint B Recruiter',
          role: 'recruiter',
          is_superadmin: false,
        }),
      });
    });

    await page.route('**/api/v1/tenants/me', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ id: 'ten-sprint-b', name: 'Acme Labs', onboarded: true }),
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

  test('navigates Approvals with J/K/E hotkeys and edits outreach draft with Tiptap variable chips', async ({ page }) => {
    await page.route('**/api/v1/compliance/ledgers**', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            id: 'dec-1',
            job_id: 'job-1',
            job_title: 'Principal Rust Engineer',
            candidate_id: 'cand-1',
            candidate_name: 'Ada Lovelace',
            candidate_title: 'Systems Engineer',
            candidate_email: 'ada@example.com',
            has_verified_email: true,
            pii_erased: false,
            action_type: 'outreach_approval',
            reasoning_summary: 'Strong systems fit.',
            confidence_score: 0.94,
            draft_subject: 'Principal Rust Opportunity',
            draft_body: 'Hi Ada, would love to connect about our Rust role.',
            email_dispatch_status: 'queued',
            created_at: '2026-06-01T10:00:00Z',
            reviewer_override: 'PENDING',
            sanitized: true,
          },
          {
            id: 'dec-2',
            job_id: 'job-1',
            job_title: 'Principal Rust Engineer',
            candidate_id: 'cand-2',
            candidate_name: 'Alan Turing',
            candidate_title: 'Cryptography Lead',
            candidate_email: 'alan@example.com',
            has_verified_email: true,
            pii_erased: false,
            action_type: 'outreach_approval',
            reasoning_summary: 'Deep algorithmic background.',
            confidence_score: 0.96,
            draft_subject: 'Staff Role Intro',
            draft_body: 'Hi Alan, reaching out regarding our Staff role.',
            email_dispatch_status: 'queued',
            created_at: '2026-06-01T11:00:00Z',
            reviewer_override: 'PENDING',
            sanitized: true,
          },
        ]),
      });
    });

    await page.goto('/dashboard/approvals', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('approvals-hotkey-bar')).toBeVisible();
    await expect(page.getByTestId('approval-card-0')).toHaveAttribute('data-active', 'true');

    // Press J to focus second card
    await page.keyboard.press('j');
    await expect(page.getByTestId('approval-card-1')).toHaveAttribute('data-active', 'true');

    // Press E to open Tiptap rich draft editor on second card
    await page.keyboard.press('e');
    const tiptap = page.getByTestId('tiptap-rich-editor');
    await expect(tiptap).toBeVisible();

    // Insert variable chip {{first_name}}
    await tiptap.getByRole('button', { name: '{{first_name}}' }).click();
    await expect(tiptap.getByRole('textbox', { name: 'Edit outreach body' })).toContainText('{{first_name}}');
  });

  test('renders dnd-kit Kanban board and bulk react-dropzone multi-resume upload modal', async ({ page }) => {
    let uploadCount = 0;
    await page.route('**/api/v1/candidates?page=1', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          items: [
            {
              id: 'cand-k1',
              first_name: 'Grace',
              last_name: 'Hopper',
              email: 'grace@example.com',
              title: 'Compiler Architect',
              current_company: 'Navy Labs',
              location: 'Remote',
              score: 96,
              skills: ['COBOL', 'Systems'],
              experience_years: 10,
              status: 'sourced',
            },
          ],
          total: 1,
          page: 1,
          page_size: 20,
        }),
      });
    });

    await page.route('**/api/v1/candidates/upload', async (route) => {
      uploadCount += 1;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          candidate: {
            id: `cand-up-${uploadCount}`,
            first_name: `Bulk${uploadCount}`,
            last_name: 'Candidate',
            email: `bulk${uploadCount}@example.com`,
            title: 'Engineer',
            skills: ['Python'],
            score: 89,
          },
        }),
      });
    });

    await page.goto('/dashboard/candidates?view=kanban', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('dndkit-kanban-board')).toBeVisible();
    await expect(page.getByTestId('kanban-card-cand-k1')).toBeVisible();

    // Open Bulk Dropzone modal and upload 2 resumes at once
    await page.locator('#import-resume-btn').click();
    await expect(page.getByTestId('bulk-resume-dropzone')).toBeVisible();

    await page.getByTestId('bulk-resume-file-input').setInputFiles([
      { name: 'resume_one.txt', mimeType: 'text/plain', buffer: Buffer.from('Senior Python Engineer') },
      { name: 'resume_two.txt', mimeType: 'text/plain', buffer: Buffer.from('Staff Rust Engineer') },
    ]);

    await expect.poll(() => uploadCount).toBe(2);
    await expect(page.getByTestId('bulk-upload-item')).toHaveCount(2);
  });

  test('renders Recharts EEOC Adverse Impact chart and downloads Bias Audit PDF on Compliance page', async ({ page }) => {
    let pdfRequested = false;

    await page.route('**/api/v1/compliance/policy-packs', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          nyc_ll144: { name: 'NYC Local Law 144', status: 'ACTIVE' },
          eeoc_us: { name: 'EEOC 4/5ths', status: 'ACTIVE' },
        }),
      });
    });

    await page.route('**/api/v1/compliance/adverse-impact', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          compliant: true,
          policy_summary: 'All cohorts compliant (>= 80%)',
          groups: [
            { group: 'LinkedIn', total: 20, selected: 10, selection_rate: 0.5, adverse_impact_ratio: 1.0, violates_four_fifths_rule: false },
            { group: 'Direct Upload', total: 20, selected: 9, selection_rate: 0.45, adverse_impact_ratio: 0.9, violates_four_fifths_rule: false },
          ],
        }),
      });
    });

    await page.route('**/api/v1/compliance/decision-ledger**', async (route) => {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
    });

    await page.route('**/api/v1/compliance/adverse-impact/pdf**', async (route) => {
      pdfRequested = true;
      await route.fulfill({
        status: 200,
        contentType: 'application/pdf',
        body: Buffer.from('%PDF-1.4\n%fake-bias-audit\n%%EOF'),
      });
    });

    await page.goto('/dashboard/compliance', { waitUntil: 'networkidle' });
    await expect(page.getByTestId('adverse-impact-recharts')).toBeVisible();

    await page.getByTestId('download-bias-audit-pdf-btn').click();
    await expect.poll(() => pdfRequested).toBe(true);
  });

  test('toggles react-resizable-panels Split-Pane Focus and downloads Dossier PDF on Candidate Detail', async ({ page }) => {
    let dossierRequested = false;

    await page.route('**/api/v1/candidates/cand-detail-1', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'cand-detail-1',
          first_name: 'Katherine',
          last_name: 'Johnson',
          email: 'katherine@example.com',
          title: 'Orbital Systems Engineer',
          current_company: 'NASA',
          location: 'Remote',
          experience_years: 12,
          score: 97,
          status: 'interviewing',
          skills: ['Python', 'C++', 'Simulation'],
          ai_summary: 'Exceptional analytical and systems track record.',
          meta_data: { notes: ['Top technical bar'] },
        }),
      });
    });

    await page.route('**/api/v1/candidates/cand-detail-1/resume/details', async (route) => {
      await route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
    });

    await page.route('**/api/v1/candidates/cand-detail-1/resume/download', async (route) => {
      await route.fulfill({ status: 404, contentType: 'application/json', body: '{}' });
    });

    await page.route('**/api/v1/candidates/cand-detail-1/dossier/pdf**', async (route) => {
      dossierRequested = true;
      await route.fulfill({
        status: 200,
        contentType: 'application/pdf',
        body: Buffer.from('%PDF-1.4\n%fake-dossier\n%%EOF'),
      });
    });

    await page.goto('/dashboard/candidates/cand-detail-1', { waitUntil: 'networkidle' });

    await page.getByTestId('download-dossier-pdf-btn').click();
    await expect.poll(() => dossierRequested).toBe(true);

    await page.getByTestId('toggle-split-pane-btn').click();
    await expect(page.getByTestId('candidate-resizable-split-pane')).toBeVisible();
    await expect(page.getByTestId('pdf-resume-fallback')).toBeVisible();
  });
});
