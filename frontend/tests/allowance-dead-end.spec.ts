import { test, expect } from "@playwright/test";

/**
 * A spent allowance on /estimate must offer a way forward.
 *
 * This is the page the landing hero sends everyone to, so it is where most
 * people meet a limit for the first time. Five other places in the product
 * render a 402 through AllowanceNotice, which offers "Sign in -- it's free"
 * to a signed-out reader and the upgrade to a signed-in one. This page threw
 * the structured 402 away and printed its bare sentence in grey body text:
 * the first refusal most visitors see was the only one with nothing to click.
 *
 * It also has something none of the others do. The "Set the details" tab
 * beside it runs the deterministic pricer -- no model, no key, metered by
 * nothing -- and produces the same three architectures. Pointing someone at
 * /pricing without mentioning it is asking them to pay for what the next tab
 * does for free.
 */

const REFUSAL =
  "You have used all 5 architecture estimates available without an " +
  "account this month. Signing in gives you your own allowance, and the " +
  "counter resets on the 1st.";

async function refuseWithQuota(page: import("@playwright/test").Page) {
  await page.route("**/describe", (route) =>
    route.fulfill({
      status: 402,
      contentType: "application/json",
      body: JSON.stringify({
        detail: {
          detail: REFUSAL,
          upgrade_to: "pro",
          upgrade_url: "/pricing",
          plan_name: "Pro Engineer",
        },
      }),
    }),
  );
}

test("a spent allowance is an offer with actions, not grey text", async ({
  page,
}) => {
  await refuseWithQuota(page);
  await page.goto("/estimate?describe=A%20retail%20billing%20system&run=1");

  const notice = page.getByRole("status").filter({ hasText: /Allowance spent/i });
  await expect(notice, "the shared notice must render, not a bare sentence").toBeVisible({
    timeout: 20_000,
  });

  /* The server's own wording, not a paraphrase: it is the only part that
     knows which allowance ran out and what the number was. */
  await expect(notice).toContainText("all 5 architecture estimates");

  /* Signed out, the free step has to lead. Offering only "Upgrade" to
     someone with no account asks them to buy a plan before they have
     anywhere to put it. */
  await expect(
    notice.getByRole("button", { name: /Sign in/i }),
    "a signed-out reader is offered the free step first",
  ).toBeVisible();
});

test("the refusal points at the unmetered path on the same page", async ({
  page,
}) => {
  await refuseWithQuota(page);
  await page.goto("/estimate?describe=A%20retail%20billing%20system&run=1");

  const escape = page.getByRole("button", { name: /set the details yourself/i });
  await expect(escape, "the free path that still works must be offered").toBeVisible({
    timeout: 20_000,
  });

  await escape.click();

  /* And it has to actually get there: the form visible, the refusal gone,
     so the reader is looking at something that works rather than at the
     wall they just dismissed. */
  await expect(page.getByRole("button", { name: /^Price it$/i })).toBeVisible();
  await expect(
    page.getByRole("status").filter({ hasText: /Allowance spent/i }),
  ).toHaveCount(0);
});

test("the unmetered form really is unmetered", async ({ page }) => {
  /* The claim the button makes. /describe is refused for everything in
     this test; if the form path quietly went through /describe too, the
     escape hatch would lead to the same wall and the copy would be a lie. */
  await refuseWithQuota(page);
  await page.goto("/estimate");

  await page.getByRole("button", { name: /^Price it$/i }).click();

  await expect(
    page.getByText(/Cheapest/i).first(),
    "the form path must price without touching the metered route",
  ).toBeVisible({ timeout: 30_000 });
});
