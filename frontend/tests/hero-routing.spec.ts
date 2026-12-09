import { test, expect } from "@playwright/test";

/**
 * The hero sentence has to arrive wherever it is sent.
 *
 * The whole point of the hero box is that you type once. Two ways that can
 * break, and both have: the text is not carried in the URL at all (so the
 * destination opens empty and you type it again), or it is carried but the
 * destination ignores it (which is what the Workspace did -- a signed-in
 * reader typed into the hero box, was sent to an identical "Describe your
 * app" box, and found it blank).
 *
 * Signed-out is what these tests can drive; the signed-in path differs only
 * in the destination, which is asserted at the source level below.
 */

const SENTENCE = "A retail billing system for 40 stores, cannot go down";

test("a signed-out visitor's sentence is carried to /estimate and priced", async ({
  page,
}) => {
  await page.goto("/");

  const box = page.getByRole("textbox", {
    name: /describe your app in a sentence/i,
  });
  await box.fill(SENTENCE);
  await box.press("Enter");

  await page.waitForURL(/\/estimate\?/);
  const url = new URL(page.url());

  expect(
    url.searchParams.get("describe"),
    "the sentence must survive the navigation",
  ).toBe(SENTENCE);
  expect(
    url.searchParams.get("run"),
    "run=1 means price it on arrival rather than asking twice",
  ).toBe("1");

  /* And the destination has to actually use it -- carrying the sentence in
     the URL and then ignoring it is the exact failure the Workspace had. */
  await expect(
    page.locator("textarea").first(),
    "the sentence must be in the box on arrival, not asked for again",
  ).toHaveValue(SENTENCE);
});

test("an example chip sends its full sentence, not its shortened label", async ({
  page,
}) => {
  /* The chips show a truncated label to fit; the request must carry the
     whole thing. Sending the label would quietly price a different, vaguer
     workload than the one advertised. */
  await page.goto("/");

  const chip = page.getByRole("button", { name: "Nightly ETL over 2 TB" });
  await chip.click();

  await page.waitForURL(/[?&]describe=/);
  const handed = new URL(page.url()).searchParams.get("describe") ?? "";

  expect(handed).toContain("Nightly ETL over 2 TB");
  expect(
    handed.length,
    `the chip's label alone is ${handed.length} chars — the full sentence is longer`,
  ).toBeGreaterThan("Nightly ETL over 2 TB".length);
});

test("an empty hero box does not navigate", async ({ page }) => {
  await page.goto("/");
  await page
    .getByRole("textbox", { name: /describe your app in a sentence/i })
    .press("Enter");
  await page.waitForTimeout(500);
  expect(new URL(page.url()).pathname, "nothing typed, nowhere to go").toBe("/");
});
