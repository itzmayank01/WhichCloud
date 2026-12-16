import { test, expect } from "@playwright/test";
import { skipIfAllowanceSpent } from "./helpers/allowance";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const QA_DIR = path.resolve(__dirname, "../../docs/qa");
fs.mkdirSync(QA_DIR, { recursive: true });

const PUNE_WORKLOAD =
  "I manage IT for a 3-hospital group in Pune. We want to move patient appointments, records and lab reports online so doctors and front desk can access them from all three sites. About 450 staff use it, roughly 6,000 record lookups a day, with peaks in the morning. Patient data must stay inside India and cannot be lost. Downtime during OPD hours is unacceptable. Budget is about $900 a month.";

const ALERT_SELECTOR = '[role="alert"]:not(#__next-route-announcer__)';

/**
 * Three of these tests have to get an estimate out of the API, and a
 * signed-out caller gets five a month per IP. Once a developer has used the
 * machine normally, every run afterwards failed on a missing stamp -- which
 * reads as a broken page and is nothing of the kind. A spent allowance is
 * not a result, so it is not reported as one: the test skips and says why.
 *
 * Pass WHICHCLOUD_ANON_ESTIMATES_PER_MONTH to the backend, or sign the run
 * in, to make these execute.
 */

function trackPageHealth(page: import("@playwright/test").Page) {
  const consoleErrors: string[] = [];
  const failedRequests: string[] = [];
  /** Deliberate 5xx the product uses to degrade; not failures. */
  const degraded: string[] = [];
  /** Body reads still in flight; `settle()` awaits them before asserting. */
  const pending: Promise<void>[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      const txt = msg.text();
      // Ignore expected 400/401/501 test assertions or third-party Clerk dev/placeholder keys in offline/CI
      if (!txt.toLowerCase().includes("clerk") && !txt.includes("Failed to load resource")) {
        consoleErrors.push(txt);
      }
    }
  });
  page.on("pageerror", (err) => {
    consoleErrors.push(`pageerror: ${err.message}`);
  });
  page.on("response", (res) => {
    const status = res.status();
    const url = res.url();
    if (status < 500 || url.includes("clerk")) return;

    /* The hero showcase answers 503 ON PURPOSE when the catalog cannot
       price two clouds completely, with a ten-second cache so the section
       degrades instead of showing a comparison it cannot stand behind.
       That is the route working, not failing — but it is indistinguishable
       from a crash by status alone, and it happens every time the backend
       is on the bundled fallback catalog (Postgres not running), which is
       the normal state on a developer's machine.

       So it is read, not guessed at: only the designed body is forgiven,
       and the test is annotated so a degraded run is visible in the report
       rather than silently passing. A 503 from the same route for any
       other reason still fails. */
    if (url.includes("/api/landing/showcase")) {
      degraded.push(`${status} ${url}`);
      pending.push(
        res
          .text()
          .then((body) => {
            if (!/without two complete options/i.test(body)) {
              failedRequests.push(`${status} ${url} — ${body.slice(0, 120)}`);
            }
          })
          .catch(() => {
            failedRequests.push(`${status} ${url} (body unreadable)`);
          }),
      );
      return;
    }

    failedRequests.push(`${status} ${url}`);
  });

  /** Await any response bodies still being read, then report. */
  async function settle() {
    await Promise.all(pending);
    if (degraded.length && failedRequests.length === 0) {
      test
        .info()
        .annotations.push({
          type: "degraded",
          description:
            "hero showcase served its designed 503 — the backend has no " +
            "catalog able to price two clouds completely (usually the " +
            "bundled fallback, i.e. Postgres is not running)",
        });
    }
  }

  return { consoleErrors, failedRequests, settle };
}

test.describe("Phase 5: Whole-site UI QA", () => {
  test("Home (/) desktop & mobile, honest copy, keyboard focus, no horizontal overflow", async ({
    page,
  }) => {
    const { consoleErrors, failedRequests, settle } = trackPageHealth(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/", { waitUntil: "load" });
    await expect(page.locator("header").first()).toBeVisible();
    await expect(page.locator("h1").first()).toBeVisible();

    const bodyText = await page.locator("body").innerText();
    expect(bodyText).not.toContain("GCP covers compute only");
    expect(bodyText).not.toContain("hardcoded prices in the source");
    expect(bodyText).not.toContain("<300ms");

    // Basic keyboard navigation check
    await page.keyboard.press("Tab");
    const focusedTag = await page.evaluate(() => document.activeElement?.tagName ?? "");
    expect(["A", "BUTTON", "INPUT", "TEXTAREA"]).toContain(focusedTag);

    await page.screenshot({
      path: path.join(QA_DIR, "home-desktop.png"),
      fullPage: false,
      caret: "initial",
    });

    // Mobile 390px check
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(300);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
    await page.screenshot({
      path: path.join(QA_DIR, "home-mobile.png"),
      fullPage: false,
      caret: "initial",
    });
    expect(overflow).toBeLessThanOrEqual(4);
    expect(consoleErrors).toEqual([]);
    await settle();
    expect(failedRequests).toEqual([]);
  });

  test("Price index (/prices) shows last-updated timestamp & filters", async ({ page }) => {
    const { consoleErrors, failedRequests, settle } = trackPageHealth(page);
    await page.goto("/prices", { waitUntil: "load" });

    const stamp = page.getByTestId("prices-last-updated");
    await expect(stamp).toBeVisible();
    await expect(stamp).toContainText("Last updated:");
    // Ensure client hydration completes before screenshot injects caret-color
    const searchInput = page.getByLabel("Search machine types");
    await expect(searchInput).toBeVisible();
    await page.waitForTimeout(400);

    await page.screenshot({ path: path.join(QA_DIR, "prices-desktop.png"), fullPage: false });
    expect(consoleErrors).toEqual([]);
    await settle();
    expect(failedRequests).toEqual([]);
  });

  test("Estimate (/estimate) form + describe mode + stamp", async ({ page }) => {
    const { consoleErrors, failedRequests, settle } = trackPageHealth(page);
    await page.goto("/estimate", { waitUntil: "load" });
    await expect(page.getByRole("button", { name: "Price it" })).toBeVisible();

    // Form mode submit
    await page.getByRole("button", { name: "Price it" }).click();
    await page.waitForTimeout(1500);
    await skipIfAllowanceSpent(page);
    await expect(page.getByTestId("generated-for-stamp")).toBeVisible();
    await page.screenshot({ path: path.join(QA_DIR, "estimate-desktop.png"), fullPage: false });

    // Describe mode
    await page.getByRole("button", { name: "Describe it" }).click();
    const ta = page.locator("textarea");
    await expect(ta).toBeVisible();
    await ta.fill(PUNE_WORKLOAD);
    await page.getByRole("button", { name: "Price it" }).click();
    // The form submit above already spent one; describe mode is a second
    // estimate, so the allowance can run out between the two.
    await page.waitForTimeout(1500);
    await skipIfAllowanceSpent(page);
    await expect(page.getByTestId("generated-for-stamp")).toContainText(
      "Generated for: I manage IT for a 3-hospital group in Pune"
    );

    expect(consoleErrors).toEqual([]);
    await settle();
    expect(failedRequests).toEqual([]);
  });

  test("Plan (/plan) submits workload and displays tiers + stamp", async ({ page }) => {
    const { consoleErrors, failedRequests, settle } = trackPageHealth(page);
    await page.goto("/plan", { waitUntil: "load" });
    await expect(page.locator("#description")).toBeVisible();

    await page.locator("#description").fill(PUNE_WORKLOAD);
    await page.getByRole("button", { name: "Plan it" }).click();
    await page.waitForTimeout(1500);
    await skipIfAllowanceSpent(page);
    await expect(page.getByTestId("generated-for-stamp")).toContainText(
      "Generated for: I manage IT for a 3-hospital group in Pune"
    );
    await page.screenshot({ path: path.join(QA_DIR, "plan-desktop.png"), fullPage: false });

    expect(consoleErrors).toEqual([]);
    await settle();
    expect(failedRequests).toEqual([]);
  });

  test("Terraform Studio (/terraform) toggles, empty-input validation, full-page diagram, Download ZIP + terraform validation, mobile", async ({
    page,
    request,
  }) => {
    const { consoleErrors, failedRequests, settle } = trackPageHealth(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/terraform", { waitUntil: "load" });

    await page.waitForTimeout(2000);
    await skipIfAllowanceSpent(page);
    const stamp = page.getByTestId("generated-for-stamp");
    await expect(stamp).toBeVisible({ timeout: 30_000 });

    // An empty workload cannot be submitted at all now. The modal used to
    // accept the click and answer with an error; the inline bar disables
    // Generate instead, which is the same rule enforced one step earlier.
    const workloadBar = page.locator("#terraform-workload-bar");
    await expect(workloadBar).toBeVisible();
    const generate = page.getByRole("button", { name: /^Generate$/ });
    await workloadBar.fill("   ");
    await expect(generate).toBeDisabled();

    // Submit real Pune workload
    await workloadBar.fill(PUNE_WORKLOAD);
    await expect(generate).toBeEnabled();
    await generate.click();
    await expect(stamp).toContainText("Generated for: I manage IT for a 3-hospital group in Pune", {
      timeout: 30_000,
    });

    const tfEditor = page.locator('textarea[aria-label^="Terraform file"]');
    await expect(tfEditor).not.toHaveValue("");
    const mainTfCode = await tfEditor.inputValue();
    expect(mainTfCode).toContain("terraform");

    // Screenshot Architecture view
    await page.screenshot({ path: path.join(QA_DIR, "terraform-desktop.png"), fullPage: false });

    // Full-page diagram expand & Escape close
    const expandBtn = page.getByRole("button", { name: /Click to expand/i });
    await expect(expandBtn).toBeVisible();
    await expandBtn.click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.locator(".react-flow__node").first()).toBeVisible({ timeout: 10_000 });
    await page.waitForTimeout(450);
    await page.screenshot({ path: path.join(QA_DIR, "diagram-fullpage.png"), fullPage: false });
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);

    // Cost Report tab toggle
    await page.getByRole("button", { name: "Cost Report", exact: true }).click();
    await page.waitForTimeout(300);
    await page.getByRole("button", { name: "Architecture", exact: true }).click();

    // DEV -> PROD toggle
    await page.getByRole("button", { name: "prod", exact: true }).click();
    await expect(tfEditor).not.toHaveValue("");

    // Switch provider AWS -> GCP -> AWS
    await page.getByRole("button", { name: /^gcp$/i }).click();
    await expect(page.locator("main")).toContainText("asia-south1", { timeout: 25_000 });
    await page.getByRole("button", { name: /^aws$/i }).click();
    await expect(page.locator("main")).toContainText("ap-south-1", { timeout: 25_000 });

    /* Download ZIP is Pro, and this run is signed out.
       This used to `waitForEvent("download")` and assert a ZIP came back,
       which contradicts the product: the full multi-module export requires
       the `terraform_zip` entitlement and `/describe/export.tf` answers 401
       to an anonymous caller. The test sat for its full 45s timeout waiting
       for a download that must never arrive -- and had it ever arrived,
       that would have been the paywall bypass, not a pass.

       So assert the refusal instead. This is now a guard on the gate: if
       the export ever starts handing anonymous visitors the complete
       project again, no download appears here but the card does not either,
       and this fails. */
    const downloadWatch = page
      .waitForEvent("download", { timeout: 6_000 })
      .then(() => "downloaded" as const)
      .catch(() => "refused" as const);
    await page.getByRole("button", { name: /Download ZIP/i }).click();
    expect(
      await downloadWatch,
      "an anonymous visitor must not receive the Pro Terraform export",
    ).toBe("refused");
    /* And the refusal has to be SAID. The handler's own failure mode was a
       silent one: before it grew these branches it called alert(), which
       Playwright auto-dismisses, so a broken download looked identical to
       a working one. Anonymous means a 401, which renders the role="alert"
       strip; a signed-in free plan renders AllowanceNotice (role="status")
       instead, so accept either rather than binding this to the session.
       Matching on the role and the sentence, not /pro/i -- "provider" and
       "project" are all over this page and would match anything. */
    const refusal = page
      .getByRole("alert")
      .filter({ hasText: /Sign in to download the full Terraform project/i })
      .or(page.getByRole("status").filter({ hasText: /Terraform|plan|upgrade/i }));
    await expect(
      refusal.first(),
      "the refusal has to be shown in the page, not swallowed",
    ).toBeVisible({ timeout: 10_000 });

    /* The generated HCL still has to be valid HCL, which is what the ZIP
       check was really for. Validate what an anonymous visitor CAN see --
       the main.tf already in the editor -- through the same parser. */
    const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8010";
    const editorCode = await tfEditor.inputValue();
    expect(editorCode.length).toBeGreaterThan(100);
    const valRes = await request.post(`${apiBase}/describe/terraform/validate`, {
      data: { code: editorCode },
    });
    expect(valRes.status(), "HCL validation HTTP status for main.tf").toBe(200);
    const valJson = await valRes.json();
    expect(valJson.valid, `HCL validation for main.tf: ${JSON.stringify(valJson)}`).toBe(true);

    // Mobile 390px layout check on /terraform
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(300);
    await page.screenshot({ path: path.join(QA_DIR, "terraform-mobile.png"), fullPage: false });
    const tfOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
    expect(tfOverflow).toBeLessThanOrEqual(4);

    expect(consoleErrors).toEqual([]);
    await settle();
    expect(failedRequests).toEqual([]);
  });

  test("Audit (/audit) signed-out gate: no picker that cannot succeed", async ({ page }) => {
    const { consoleErrors, failedRequests, settle } = trackPageHealth(page);
    await page.goto("/audit", { waitUntil: "load" });

    // /audit needs a signed-in caller -- it reads the export against the
    // plan's size allowance -- so a signed-out run gets the gate, not the
    // picker. This test used to upload a CSV and wait for the stamp, which
    // is what the page did before the gate existed; it had been failing on
    // every run since. What matters now is that the signed-out visitor is
    // never handed a file picker that cannot succeed, including during the
    // moment before Clerk has read the session cookie.
    await expect(page.getByText("Sign in to audit a bill")).toBeVisible();
    await expect(page.locator('input[type="file"]')).toHaveCount(0);
    await page.screenshot({ path: path.join(QA_DIR, "audit-signed-out.png"), fullPage: false });

    expect(consoleErrors).toEqual([]);
    await settle();
    expect(failedRequests).toEqual([]);
  });

  test.skip("Audit (/audit) valid CSV upload + invalid CSV error handling (needs a signed-in session)", async ({
    page,
  }) => {
    const { consoleErrors, failedRequests, settle } = trackPageHealth(page);
    await page.goto("/audit", { waitUntil: "load" });
    const fileInput = page.locator('input[type="file"]');
    await expect(fileInput).toBeAttached();

    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "whichcloud-audit-"));
    const validCsv = path.join(tmpDir, "aws-cur-sample.csv");
    fs.writeFileSync(
      validCsv,
      [
        "lineItem/ProductCode,lineItem/UsageType,lineItem/UnblendedCost,lineItem/LineItemType",
        "AmazonEC2,APS3-BoxUsage:m5.large,420.50,Usage",
        "AmazonRDS,APS3-InstanceUsage:db.m5.large,310.00,Usage",
        "AmazonS3,APS3-TimedStorage-ByteHrs,45.20,Usage",
      ].join("\n")
    );

    await fileInput.setInputFiles(validCsv);
    await expect(page.getByTestId("generated-for-stamp")).toContainText(
      "Generated for: aws-cur-sample.csv"
    );
    await page.screenshot({ path: path.join(QA_DIR, "audit-desktop.png"), fullPage: false });

    // Upload invalid CSV -> clear error message
    const badCsv = path.join(tmpDir, "invalid.csv");
    fs.writeFileSync(badCsv, "foo,bar\n1,2\n");
    await fileInput.setInputFiles(badCsv);
    await expect(page.locator(ALERT_SELECTOR).first()).toBeVisible();

    fs.rmSync(tmpDir, { recursive: true, force: true });
    expect(consoleErrors).toEqual([]);
    await settle();
    expect(failedRequests).toEqual([]);
  });

  test("Environments (/environments) three-environment cost, schedule saving & Terraform preview", async ({
    page,
  }) => {
    const { consoleErrors, failedRequests, settle } = trackPageHealth(page);
    await page.goto("/environments", { waitUntil: "load" });

    // All three environments, in promotion order rather than API order.
    const stages = page.getByRole("button", { name: /Development|Staging|Production/ });
    await expect(stages.first()).toBeVisible();

    // The page's whole claim is the sum an estimate leaves out, so the
    // totals line has to be there and has to be a number.
    await expect(page.locator("body")).toContainText(/All three, per month/i);
    await expect(page.locator("body")).toContainText(/\$[\d,]+/);

    // The schedule calculator is the one interactive thing here: moving it
    // to "always on" has to take the saving to nothing, not to "-$0.00".
    const saving = page.getByText(/nothing to save/i);
    await expect(saving).toHaveCount(0);
    await page.getByRole("button", { name: /Always on/i }).click();
    await expect(saving.first()).toBeVisible();

    // Terraform preview follows the selected environment.
    await page.getByRole("button", { name: "prod", exact: true }).click();
    await expect(page.locator("body")).toContainText("terraform/environments/prod/");
    await expect(page.locator("pre")).toContainText(/environment\s+= "prod"/);

    /* Regression guard. This page used to be a submitted assignment wrapped
       around invented infrastructure: a roll number in the corner, live VPC
       ids and RDS endpoints for resources that do not exist, DORA metrics
       belonging to nobody, and Apply / Rollback / Detect Drift buttons that
       wrote confident logs about a cloud account no one had connected. None
       of it may come back without a real connected account behind it. */
    await expect(page.locator("body")).not.toContainText(/Roll \/ SAP|Project ID: P74/i);
    await expect(page.locator("body")).not.toContainText(/Active Cloud Resources/i);
    await expect(page.getByRole("button", { name: /Terraform Apply|Rollback|Inject /i })).toHaveCount(0);

    await page.screenshot({ path: path.join(QA_DIR, "environments-desktop.png"), fullPage: false });

    expect(consoleErrors).toEqual([]);
    await settle();
    expect(failedRequests).toEqual([]);
  });

  test("Connect (/connect auth gate) & FinOps Live Demo (/finops?provider=aws&account_id=demo)", async ({
    page,
  }) => {
    const { consoleErrors, failedRequests, settle } = trackPageHealth(page);

    // /connect is Clerk-protected: unauthenticated visitor should cleanly land on sign-in or /connect without 500
    const connectRes = await page.goto("/connect", { waitUntil: "load" });
    expect(connectRes?.status() ?? 200).toBeLessThan(500);
    await expect(page.locator("body")).not.toContainText("Internal Server Error");
    await page.waitForTimeout(400);
    await page.screenshot({ path: path.join(QA_DIR, "connect-desktop.png"), fullPage: false });

    // /finops demo mode is publicly accessible and renders FinOps Live
    const finopsRes = await page.goto("/finops?provider=aws&account_id=demo", { waitUntil: "load" });
    expect(finopsRes?.status() ?? 200).toBeLessThan(500);
    await expect(page.locator("body")).not.toContainText("Internal Server Error");
    await expect(page.locator("body")).toContainText(/finops|cost|aws|demo/i);
    await page.screenshot({ path: path.join(QA_DIR, "finops-desktop.png"), fullPage: false });

    expect(consoleErrors).toEqual([]);
    await settle();
    expect(failedRequests).toEqual([]);
  });
});
