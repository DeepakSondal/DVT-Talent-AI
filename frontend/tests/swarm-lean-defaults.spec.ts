import { test, expect } from "@playwright/test";

function makeRecruiterJwt() {
  const header = Buffer.from(JSON.stringify({ alg: "HS256", typ: "JWT" })).toString("base64url");
  const payload = Buffer.from(
    JSON.stringify({
      sub: "rec-swarm-1",
      role: "recruiter",
      tenant_id: "tenant-swarm-1",
      is_superadmin: false,
      exp: Math.floor(Date.now() / 1000) + 3600,
    })
  ).toString("base64url");
  return `${header}.${payload}.sig`;
}

test.describe("Swarm Lean Default Agents & Preset Toggles", () => {
  test.beforeEach(async ({ page }) => {
    await page.context().addCookies([
      { name: "dvt_token", value: `Bearer ${makeRecruiterJwt()}`, domain: "localhost", path: "/" },
    ]);
    await page.route("**/api/v1/auth/me", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          id: "rec-swarm-1",
          email: "recruiter@dvttalent.com",
          full_name: "Recruiter Swarm",
          role: "recruiter",
          tenant_id: "tenant-swarm-1",
          is_active: true,
        }),
      });
    });
    await page.route("**/api/v1/tenants/me", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ id: "tenant-swarm-1", name: "Acme Talent", onboarded: true }),
      });
    });
    await page.route("**/api/v1/jobs**", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [], total: 0 }),
      });
    });
  });

  test("defaults to Recommended Lean (2/6: sourcing + critic) and dispatches only those stages", async ({ page }) => {
    let dispatchedBody: any = null;
    await page.route("**/api/v1/agents/swarm/run", async (route) => {
      dispatchedBody = route.request().postDataJSON();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ status: "completed" }),
      });
    });

    await page.goto("/dashboard/swarm");
    await expect(page.getByText(/Active AI Recruiting Agents \(2\/6 Enabled\)/i)).toBeVisible();

    await page.getByRole("button", { name: /Launch Automated Recruitment Pipeline/i }).click();
    await expect.poll(() => dispatchedBody?.enabled_stages).toEqual(["sourcing", "critic"]);
    expect(dispatchedBody?.enable_screening).toBe(false);
  });

  test("allows one-click switch to Full Swarm (All 6) and back to Recommended Lean (2)", async ({ page }) => {
    await page.goto("/dashboard/swarm");
    await expect(page.getByText(/Active AI Recruiting Agents \(2\/6 Enabled\)/i)).toBeVisible();

    await page.getByRole("button", { name: /Full Swarm \(All 6\)/i }).click();
    await expect(page.getByText(/Active AI Recruiting Agents \(6\/6 Enabled\)/i)).toBeVisible();

    await page.getByRole("button", { name: /Recommended Lean \(2\)/i }).click();
    await expect(page.getByText(/Active AI Recruiting Agents \(2\/6 Enabled\)/i)).toBeVisible();
  });

  test("keeps core Talent Sourcing locked on when clicked", async ({ page }) => {
    await page.goto("/dashboard/swarm");
    await page.getByText("Talent Sourcing").first().click();
    await expect(page.getByText(/Active AI Recruiting Agents \(2\/6 Enabled\)/i)).toBeVisible();
  });
});
