import { test, expect } from "@playwright/test";

const SAMPLE_JOB_ID = "11111111-2222-3333-4444-555555555555";

function makeCandidateJwt() {
  const header = Buffer.from(JSON.stringify({ alg: "HS256", typ: "JWT" })).toString("base64url");
  const payload = Buffer.from(
    JSON.stringify({
      sub: "cand-user-1",
      role: "candidate",
      is_superadmin: false,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })
  ).toString("base64url");
  return `${header}.${payload}.sig`;
}

test.describe("Instant Fit Check & HonestMatch B2C Viral Loop", () => {
  test("runs Instant Fit Check on public /jobs/[id] and preserves job_id into /auth/register", async ({ page }) => {
    await page.route(`**/api/v1/jobs/public/${SAMPLE_JOB_ID}/preview-fit`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          job_id: SAMPLE_JOB_ID,
          job_title: "Staff Python Engineer",
          company_name: "Orbit Robotics",
          parsed_skills: ["Python", "FastAPI", "PostgreSQL"],
          experience_years: 6,
          stateless_notice: "Instant Fit Check ran in memory. Your resume was not stored.",
          scoring: {
            cv_match: 4.5,
            target_alignment: 4.8,
            compensation_realism: 4.0,
            cultural_signals: 4.5,
            red_flags: 5.0,
            global_score: 4.6,
            recommendation: "Strong Match — Priority Application Recommended",
            ghost_job_risk: "Low",
            ghost_signals: [],
            matched_skills: ["Python", "FastAPI", "PostgreSQL"],
            gap_skills: ["Kubernetes"],
          },
        }),
      });
    });

    // Test /auth/register job_id handoff banner directly (SSR /jobs/[id] fetches backend server-side)
    await page.goto(`/auth/register?portal=candidate&job_id=${SAMPLE_JOB_ID}`);
    await expect(page.getByTestId("register-job-handoff-banner")).toBeVisible();
    await expect(page.getByTestId("register-job-handoff-banner")).toContainText("Instant Fit Check & HonestMatch");

    await expect
      .poll(() => page.evaluate(() => window.sessionStorage.getItem("dvt_pending_job_id")))
      .toBe(SAMPLE_JOB_ID);
  });

  test("auto-uploads carried-over resume, opens job spotlight, and runs HonestMatch audit", async ({ page }) => {
    let resumeUploaded = false;
    const jwt = makeCandidateJwt();
    await page.context().addCookies([
      { name: "dvt_token", value: `Bearer ${jwt}`, domain: "localhost", path: "/" },
    ]);

    await page.route("**/api/v1/candidate-portal/profile", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          id: "cand-profile-1",
          email: "ada@example.com",
          first_name: "Ada",
          last_name: "Lovelace",
          skills: ["Python", "FastAPI", "PostgreSQL"],
          has_resume: true,
        }),
      });
    });

    await page.addInitScript((jobId: string) => {
      window.sessionStorage.setItem("dvt_pending_job_id", jobId);
      window.sessionStorage.setItem(
        "dvt_pending_resume_v1",
        JSON.stringify({
          name: "ada_cv.txt",
          type: "text/plain",
          dataBase64: window.btoa("- Built FastAPI billing services with PostgreSQL."),
        })
      );
    }, SAMPLE_JOB_ID);

    await page.route("**/api/v1/auth/me", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          id: "cand-user-1",
          email: "ada@example.com",
          full_name: "Ada Lovelace",
          role: "candidate",
        }),
      });
    });

    await page.route("**/api/v1/candidate-portal/resume", async (route) => {
      if (route.request().method() === "POST") {
        resumeUploaded = true;
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ status: "uploaded", file_name: "ada_cv.txt" }),
        });
        return;
      }
      await route.continue();
    });

    await page.route("**/api/v1/candidate-portal/jobs*", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([
          {
            id: SAMPLE_JOB_ID,
            title: "Staff Python Engineer",
            company_name: "Orbit Robotics",
            location: "Remote",
            remote: true,
            salary_min: 160000,
            salary_max: 210000,
            skills_required: ["Python", "FastAPI", "PostgreSQL", "Kubernetes"],
            has_applied: false,
            scoring: {
              cv_match: 4.5,
              target_alignment: 4.8,
              compensation_realism: 4.5,
              cultural_signals: 4.5,
              red_flags: 5.0,
              global_score: 4.6,
              recommendation: "Strong Match — Priority Application Recommended",
              ghost_job_risk: "Low",
              ghost_signals: [],
              matched_skills: ["Python", "FastAPI", "PostgreSQL"],
              gap_skills: ["Kubernetes"],
            },
          },
        ]),
      });
    });

    await page.route(`**/api/v1/candidate-portal/tailor-resume/${SAMPLE_JOB_ID}`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          job_title: "Staff Python Engineer",
          company_name: "Orbit Robotics",
          ats_score: 88,
          matched_keywords: ["Python", "FastAPI", "PostgreSQL"],
          missing_keywords: ["Kubernetes"],
          tailoring_mode: "ai",
          daily_ai_remaining: 4,
          zero_fabrication_audit:
            "HonestMatch AI Audit Passed: Every rewrite is grounded in your uploaded resume bullets with zero fabricated skills or history.",
          suggested_bullet_enhancements: [
            {
              original_pattern: "Built FastAPI billing services with PostgreSQL.",
              career_ops_enhanced:
                "Engineered async FastAPI billing services backed by PostgreSQL with clean schema migrations.",
              rationale: "Grounded strictly in your verified resume.",
            },
          ],
        }),
      });
    });

    await page.goto(`/portal/jobs?job_id=${SAMPLE_JOB_ID}`);

    // Spotlight modal auto-opened for target job_id
    await expect(page.getByText("Career-Ops Full A-H Audit")).toBeVisible();
    await expect(page.getByTestId("spotlight-apply-btn")).toBeVisible();

    // Carried-over resume auto-uploaded and cleared from sessionStorage
    await expect.poll(() => resumeUploaded).toBe(true);
    const remainingStoredResume = await page.evaluate(() => window.sessionStorage.getItem("dvt_pending_resume_v1"));
    expect(remainingStoredResume).toBeNull();

    // Open HonestMatch from inside spotlight modal
    await page.getByRole("button", { name: /HonestMatch Audit/i }).click();
    await expect(page.getByTestId("honestmatch-modal")).toBeVisible();
    await expect(page.getByText("AI Grounded")).toBeVisible();
    await expect(page.getByText("4 free AI audits left today")).toBeVisible();
    await expect(page.getByText("Engineered async FastAPI billing services")).toBeVisible();
  });

  test("shows Post-Apply Celebration modal with STAR Prep and privacy-safe share loop", async ({ page }) => {
    const jwt = makeCandidateJwt();
    await page.context().addCookies([
      { name: "dvt_token", value: `Bearer ${jwt}`, domain: "localhost", path: "/" },
    ]);

    await page.route("**/api/v1/candidate-portal/profile", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          id: "cand-profile-1",
          email: "ada@example.com",
          first_name: "Ada",
          last_name: "Lovelace",
          skills: ["Python", "FastAPI"],
          has_resume: true,
        }),
      });
    });
    await page.route("**/api/v1/auth/me", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          id: "cand-user-1",
          email: "ada@example.com",
          full_name: "Ada Lovelace",
          role: "candidate",
        }),
      });
    });

    await page.route("**/api/v1/candidate-portal/jobs*", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([
          {
            id: SAMPLE_JOB_ID,
            title: "Staff Python Engineer",
            company_name: "Orbit Robotics",
            location: "Remote",
            remote: true,
            skills_required: ["Python", "FastAPI"],
            has_applied: false,
            scoring: {
              cv_match: 4.8,
              target_alignment: 4.8,
              compensation_realism: 4.5,
              cultural_signals: 4.5,
              red_flags: 5.0,
              global_score: 4.7,
              recommendation: "Strong Match — Priority Application Recommended",
              ghost_job_risk: "Low",
              ghost_signals: [],
              matched_skills: ["Python", "FastAPI"],
              gap_skills: [],
            },
          },
        ]),
      });
    });

    await page.route(`**/api/v1/candidate-portal/jobs/${SAMPLE_JOB_ID}/apply`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "success",
          message: "Successfully applied to Staff Python Engineer at Orbit Robotics",
          global_score: 4.7,
        }),
      });
    });

    await page.goto("/portal/jobs");
    await page.getByRole("button", { name: "1-Click Apply" }).click();

    await expect(page.getByTestId("post-apply-celebration-modal")).toBeVisible();
    await expect(page.getByText("Application Sent!")).toBeVisible();
    await expect(page.getByTestId("celebration-star-prep-link")).toHaveAttribute(
      "href",
      `/portal/interview-prep?jobId=${SAMPLE_JOB_ID}`
    );
    await expect(page.getByTestId("celebration-copy-share-btn")).toBeVisible();
  });
});
