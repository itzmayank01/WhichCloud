import { test, expect, type Route } from "@playwright/test";
import hospitalDescribe from "./fixtures/describe-hospital.json";
import marketingDescribe from "./fixtures/describe-marketing.json";
import hospitalInspect from "./fixtures/inspect-hospital.json";
import marketingInspect from "./fixtures/inspect-marketing.json";

/**
 * Editing the workload on /terraform must replace the whole answer.
 *
 * The bug this guards against is a stale one: the heading updates, the
 * reader believes they are looking at the new workload, and the Terraform
 * and the prices underneath still belong to the previous one. That is worse
 * than an error, because nothing on the screen looks wrong.
 *
 * It runs against captured responses rather than the live backend. Before,
 * it spent two real estimates per run against the signed-out allowance of
 * five a month per IP, so after a couple of runs on one machine it stopped
 * testing anything — and when the allowance notice was reworded, its skip
 * guard stopped matching and it went red for a spent allowance instead.
 * A test that cannot run most of the time is not protecting this flow.
 *
 * The fixtures are real responses from the backend, captured for these two
 * workloads, not hand-written shapes that could drift from what the API
 * actually returns.
 */

const HOSPITAL =
  "I manage IT for a 3-hospital group in Pune. We want to move patient appointments, records and lab reports online so doctors and front desk can access them from all three sites. About 450 staff use it, roughly 6,000 record lookups a day, with peaks in the morning. Patient data must stay inside India and cannot be lost. Downtime during OPD hours is unacceptable. Budget is about $900 a month.";

const MARKETING =
  "Marketing site for our design studio. About 30,000 visitors a month, mostly from India. It's just pages and images, no login, no database. We want it cheap.";

/** Which captured answer a request is asking for. */
function wantsMarketing(route: Route): boolean {
  const body = route.request().postDataJSON?.() as
    | { description?: string }
    | undefined;
  return (body?.description ?? "").includes("Marketing site");
}

async function serve(route: Route, marketing: unknown, hospital: unknown) {
  await route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(wantsMarketing(route) ? marketing : hospital),
  });
}

test.describe("Phase 1: Stale-result fix on /terraform", () => {
  test.beforeEach(async ({ page }) => {
    await page.route(
      (url) => url.pathname === "/describe",
      (route) => serve(route, marketingDescribe, hospitalDescribe),
    );
    await page.route(
      (url) => url.pathname === "/describe/terraform/inspect",
      (route) => serve(route, marketingInspect, hospitalInspect),
    );
  });

  test("the fixtures actually differ, or the test below proves nothing", () => {
    /* Everything this file asserts is "B is not A". Two fixtures that
       happened to be equal would satisfy every one of those assertions by
       accident while the page was in fact serving stale results. */
    const priceOf = (d: { options?: { monthly_usd?: number }[] }) =>
      d.options?.[0]?.monthly_usd ?? 0;
    expect(priceOf(hospitalDescribe)).not.toEqual(priceOf(marketingDescribe));
    expect(hospitalInspect.files["main.tf"]).not.toEqual(
      marketingInspect.files["main.tf"],
    );
  });

  test("editing the workload inline updates architecture, Terraform and prices", async ({
    page,
  }) => {
    await page.goto("/terraform", { waitUntil: "networkidle" });

    const stamp = page.getByTestId("generated-for-stamp");
    await expect(stamp).toBeVisible();

    const textarea = page.locator("#terraform-workload-bar");
    await expect(textarea).toBeVisible();
    await textarea.fill(HOSPITAL);
    await page.getByRole("button", { name: /^Generate$/ }).click();

    await expect(stamp).toContainText(
      "Generated for: I manage IT for a 3-hospital group in Pune",
    );

    const tfEditor = page.locator('textarea[aria-label^="Terraform file"]');
    await expect(tfEditor).toBeVisible();
    await expect(tfEditor).not.toHaveValue("");
    const codeA = await tfEditor.inputValue();
    const headerPricesA = await page.locator("main header").first().innerText();

    await expect(textarea).toBeVisible();
    await textarea.fill(MARKETING);
    await page.getByRole("button", { name: /^Generate$/ }).click();

    await expect(stamp).toContainText(
      "Generated for: Marketing site for our design studio",
    );
    await expect(tfEditor).toBeVisible();
    await expect(tfEditor).not.toHaveValue("");

    /* The heading changing is exactly what the stale bug ALSO did, so the
       two reads below are the real assertions: the code and the money must
       have moved too. */
    await expect
      .poll(async () => tfEditor.inputValue(), { timeout: 20_000 })
      .not.toEqual(codeA);

    const codeB = await tfEditor.inputValue();
    const headerPricesB = await page.locator("main header").first().innerText();

    expect(codeB).not.toEqual(codeA);
    expect(headerPricesB).not.toEqual(headerPricesA);
    expect(headerPricesA).toContain("$");
    expect(headerPricesB).toContain("$");
  });
});
