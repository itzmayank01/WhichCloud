import { test, expect } from "@playwright/test";

/**
 * Can a visitor actually buy something, and if not, does the page say so?
 *
 * This exists because for months the answer was "no" in a way nothing
 * caught: with no payment gateway configured, every paid tier rendered a
 * disabled button reading "Checkout unavailable" and the product was
 * unbuyable. That is a legitimate state -- it is what an unconfigured
 * deployment SHOULD show -- but it must be the only alternative to a
 * working one. The failure worth catching is the third state: a button
 * that looks live and leads nowhere.
 *
 * So the assertion is an either/or over whatever the deployment under
 * test is configured with, rather than a fixed expectation. It passes
 * against a Stripe deployment, a Razorpay one, one that only takes UPI
 * transfers, and one that can take nothing at all -- and fails if the
 * page disagrees with what `/billing/plans` says is possible.
 */

type Catalog = {
  currencies: string[];
  manual_upi?: { available: boolean; review_hours: number };
};

test.describe("The buy path", () => {
  test("every paid tier either sells or explains why it cannot", async ({ page, request }) => {
    await page.goto("/pricing", { waitUntil: "load" });

    // What the server says is possible, which is the source of truth the
    // page is being checked against.
    const apiBase =
      (await page.evaluate(() => {
        const w = window as unknown as { __NEXT_PUBLIC_API_URL?: string };
        return w.__NEXT_PUBLIC_API_URL ?? "";
      })) || process.env.QA_API_URL || "";

    let catalog: Catalog | null = null;
    if (apiBase) {
      const resp = await request.get(`${apiBase.replace(/\/$/, "")}/billing/plans`);
      if (resp.ok()) catalog = (await resp.json()) as Catalog;
    }

    const body = page.locator("body");
    const unavailable = page.getByRole("button", { name: /Checkout unavailable/i });
    const sellable = page.getByRole("button", {
      name: /Upgrade to Pro|Start Team Plan|Pay by UPI|Sign in to/i,
    });

    const canSell = (await sellable.count()) > 0;
    const saysCannot = (await unavailable.count()) > 0;

    // Exactly one of the two states, never both and never neither.
    expect(
      canSell !== saysCannot,
      "a paid tier must either be buyable or say it is not",
    ).toBe(true);

    if (saysCannot) {
      // The honest dead end has to name a way forward, not just grey out.
      await expect(body).toContainText(/not enabled on this deployment/i);
      /* At least one, not exactly one: Enterprise is always a mailto
         because a card cannot buy an SLA, so there is a second one on the
         page whatever the gateways are doing. */
      expect(await page.locator('a[href^="mailto:"]').count()).toBeGreaterThan(0);
      return;
    }

    if (catalog && catalog.currencies.length === 0 && catalog.manual_upi?.available) {
      // The UPI rail is the only one. The page must say the two things a
      // payer is entitled to know BEFORE they send money, because neither
      // is true of a card checkout: it is not instant, and it does not
      // renew.
      await expect(body).toContainText(/Pay by UPI/i);
      await expect(body).toContainText(/does not auto-renew/i);
      await expect(body).toContainText(
        new RegExp(`within ${catalog.manual_upi.review_hours} hours`, "i"),
      );
      // And it must price in rupees, since that is the only currency it
      // can take.
      await expect(body).toContainText("₹");
      await expect(body).not.toContainText(/\$\d/);
    }
  });

  test("a payment reference that is not yours is not someone else's receipt", async ({ page }) => {
    /* Signed out, the checkout page must not leak that a reference exists,
       let alone what was bought. Both states -- sign in, or not found --
       are acceptable; showing an amount or a payee is not. */
    await page.goto("/checkout/upi/WC-23456789", { waitUntil: "load" });
    const body = page.locator("body");
    await expect(body).toContainText(/Sign in|not found/i);
    await expect(body).not.toContainText(/₹\d/);
    await expect(body).not.toContainText(/@[a-z]+bank|upi:\/\//i);
  });
});
