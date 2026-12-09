import { test, expect } from "@playwright/test";

/**
 * A finished estimate has to lead somewhere.
 *
 * The page used to stop at three priced architectures and a sentence about
 * how they were sized. Everything a reader might reasonably want next --
 * the Terraform for the architecture they just picked, their own workspace,
 * a link to send a colleague -- already existed, and all of it was reachable
 * only by knowing it was there, navigating by hand, and retyping the
 * description on arrival.
 *
 * These tests pin the two claims the new controls make, because both are
 * easy to break silently: that the Terraform link carries the architecture
 * the reader actually selected, and that a "copy link" is only offered when
 * the link really rebuilds the result.
 */

import recommendation from "./fixtures/describe-retail.json" with { type: "json" };

const SENTENCE = "A retail billing system for 40 stores, cannot go down";

/* A captured response from the real service, not a hand-written shape.
   Driving these through a live /describe meant waiting on a model, and
   on the archetype question it asks first when a sentence is ambiguous --
   slow, and able to fail for reasons that have nothing to do with the
   controls under test. What is being tested here is what the page does
   with an answer, so the answer is a fixture and the test is about the
   page. Re-capture with:
     curl -s -X POST http://127.0.0.1:8010/describe \
       -H 'Content-Type: application/json' \
       -d '{"description":"...","archetype":"web_app"}' */
async function priceIt(page: import("@playwright/test").Page) {
  await page.route("**/describe", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(recommendation),
    }),
  );
  await page.goto(`/estimate?describe=${encodeURIComponent(SENTENCE)}&run=1`);
  await expect(page.getByText(/^Next$/)).toBeVisible({ timeout: 30_000 });
}


test("the Terraform link carries the option the reader selected", async ({
  page,
}) => {
  await priceIt(page);

  const tabs = page.getByRole("tab");
  await expect(tabs.first()).toBeVisible();

  /* Select a non-default option, so a link built from page defaults rather
     than from the selection fails here instead of looking fine. */
  const chosen = tabs.nth(1);
  const label = ((await chosen.textContent()) ?? "").trim();
  await chosen.click();

  const link = page.getByRole("link", { name: /Build the Terraform/i });
  const href = await link.getAttribute("href");

  expect(href, "the link must exist on a finished estimate").toBeTruthy();
  const params = new URL(href!, "http://x").searchParams;

  expect(
    params.get("description"),
    "Terraform must be handed the same workload, not an empty form",
  ).toContain("retail billing");

  expect(
    label.startsWith(params.get("option") ?? "\u0000"),
    `selected "${label}" but the link asks for "${params.get("option")}"`,
  ).toBe(true);

  expect(
    ["aws", "gcp", "azure"],
    "the cloud has to be one the Terraform page understands",
  ).toContain(params.get("cloud"));
});

test("the shareable link rebuilds the estimate it came from", async ({
  page,
  context,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await priceIt(page);

  await page.getByRole("button", { name: /Copy link to this estimate/i }).click();
  await expect(page.getByRole("button", { name: /Link copied/i })).toBeVisible();

  const copied = await page.evaluate(() => navigator.clipboard.readText());
  const url = new URL(copied);

  expect(url.pathname).toBe("/estimate");
  expect(url.searchParams.get("describe")).toBe(SENTENCE);
  expect(
    url.searchParams.get("run"),
    "a shared link must price on arrival, not land on a filled-in box",
  ).toBe("1");
});

test("no copy-link is offered for a result the URL cannot rebuild", async ({
  page,
}) => {
  /* The form's answer lives in component state, not the URL. Offering to
     copy a link here would hand someone a link to an empty page -- the kind
     of small lie that teaches people not to trust the rest of the output. */
  await page.goto("/estimate");
  await page.getByRole("button", { name: /^Price it$/i }).click();
  await expect(page.getByText(/^Next$/)).toBeVisible({ timeout: 60_000 });

  await expect(
    page.getByRole("button", { name: /Copy link to this estimate/i }),
  ).toHaveCount(0);

  /* But the Terraform step still has to work from the form's own goal --
     the deterministic path is the one that always works, so it must not be
     the one that leads nowhere. */
  const href = await page
    .getByRole("link", { name: /Build the Terraform/i })
    .getAttribute("href");
  expect(new URL(href!, "http://x").searchParams.get("description")).toBeTruthy();
});
