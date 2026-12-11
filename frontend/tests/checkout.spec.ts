import { test, expect } from "@playwright/test";

/* The catalog is stubbed so the totals asserted here are the ones the page
   computes from it, not whatever the live price list happens to say today. */
const PLAN = {
  id: "pro",
  name: "Pro",
  badge: "",
  tagline: "For teams shipping to the cloud",
  checkout_allowed: true,
  price: {
    usd: { monthly_cents: 2900, annual_cents_per_month: 2400 },
    inr: { monthly_paise: 249000, annual_paise_per_month: 207000 },
  },
  limits: {
    estimates_per_month: "100",
    cloud_accounts: "3",
    saved_projects: "25",
    bill_audit_mb: 50,
    archetypes: [],
  },
  features: {
    terraform_zip: true,
    iac_environments: true,
    team_workspaces: false,
    scheduled_reports: false,
    support: "email",
  },
};

async function stubCatalog(
  page: import("@playwright/test").Page,
  currencies: string[],
  contact_email = "",
) {
  await page.route("**/billing/plans", (route) =>
    route.fulfill({
      json: {
        plans: [PLAN],
        not_yet_built: [],
        currencies,
        gateways: {},
        contact_email,
      },
    }),
  );
}

test("checkout totals follow the cycle and currency", async ({ page }) => {
  await stubCatalog(page, []);
  await page.goto("/checkout?plan=pro&cycle=annual&currency=usd");

  const due = page.locator("dt", { hasText: "Due today" }).locator("xpath=following-sibling::dd");
  await expect(due).toHaveText("$288");

  await page.getByRole("button", { name: /Monthly/ }).click();
  await expect(due).toHaveText("$29");

  await page.getByRole("button", { name: /India/ }).click();
  await expect(due).toHaveText("₹2,490");
  await expect(page.getByText("UPI", { exact: true })).toBeVisible();
});

test("with no gateway configured the page explains instead of failing", async ({ page }) => {
  await stubCatalog(page, []);
  await page.goto("/checkout?plan=pro");
  const pay = page.getByRole("button", { name: "Payments opening soon" });
  await expect(pay).toBeDisabled();
  await expect(page.getByText("Nothing is charged until they are.")).toBeVisible();
  /* And no address, because none is configured. This used to offer
     sales@whichcloud.com -- a domain somebody else owns, with live mail on
     two providers, so every "activate it by hand" enquiry went to a
     stranger who could only ignore it. */
  await expect(page.locator('a[href^="mailto:"]')).toHaveCount(0);
});

test("with a contact address configured, the fallback offers it", async ({ page }) => {
  await stubCatalog(page, [], "billing@operator.example.com");
  await page.goto("/checkout?plan=pro");
  const link = page.getByRole("link", { name: "billing@operator.example.com" });
  await expect(link).toBeVisible();
  await expect(link).toHaveAttribute(
    "href",
    /^mailto:billing@operator\.example\.com\?subject=/,
  );
});

test("a plan that is not sold online says so", async ({ page }) => {
  await stubCatalog(page, ["usd"]);
  await page.goto("/checkout?plan=nonsense");
  await expect(page.getByText("We don't know that plan")).toBeVisible();
});

test("with only a UPI payee configured, rupees can be paid by transfer", async ({ page }) => {
  await page.route("**/billing/plans", (route) =>
    route.fulfill({
      json: {
        plans: [PLAN],
        not_yet_built: [],
        currencies: [],
        gateways: {},
        manual_upi: { available: true, currency: "inr", review_hours: 24, renews: false },
      },
    }),
  );
  await page.goto("/checkout?plan=pro&cycle=monthly&currency=inr");
  /* Signed out, so the button asks for sign-in; it must still be live. */
  await expect(page.getByRole("button", { name: "Sign in to continue" })).toBeEnabled();
  await expect(page.getByText("does not auto-renew")).toBeVisible();
});
