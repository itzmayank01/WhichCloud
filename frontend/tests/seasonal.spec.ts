import { test, expect } from "@playwright/test";
import {
  SEASON_START,
  SEASON_END,
  REMOVAL_GRACE_DAYS,
  isFestiveSeason,
  isOverdueForRemoval,
} from "@/lib/season";

/**
 * Seasonal decoration, and the thing that actually matters about it: that it
 * goes away.
 *
 * Snow on a cloud-pricing tool in March does not read as festive. It reads
 * as a site nobody maintains, on a product whose entire claim is that its
 * numbers are current. So most of this file is about absence rather than
 * presence — the decoration appearing is the easy half, and it is the half
 * anyone would notice was broken.
 *
 * The clock is mocked rather than read, so these results do not change
 * depending on the day the suite runs. The one test that deliberately uses
 * the real clock is the last one, and its job is to fail.
 */

const DURING = new Date(SEASON_START + 3 * 86_400_000); // a few days in
const AFTER = new Date(SEASON_END + 3 * 86_400_000);
const BEFORE = new Date(SEASON_START - 3 * 86_400_000);

const SNOW = '[data-testid="snowfall"]';
const SANTA = '[data-testid="santa"]';

async function visitAt(
  page: import("@playwright/test").Page,
  when: Date,
  path = "/",
) {
  /* Installed before navigation: the component decides once, on mount, so a
     clock set afterwards would be read too late to matter. */
  await page.clock.install({ time: when });
  await page.goto(path);
}

test.describe("during the season", () => {
  test("snow and Santa are there, and neither can be clicked", async ({
    page,
  }) => {
    await visitAt(page, DURING);

    await expect(page.locator(SNOW)).toBeAttached({ timeout: 15_000 });
    await expect(page.locator(SANTA)).toBeAttached();

    /* The one way decoration can do real harm: intercepting a click meant
       for the product. The canvas covers the entire viewport, so if this
       regresses, every control under it stops working. */
    for (const sel of [SNOW, SANTA]) {
      await expect(page.locator(sel)).toHaveCSS("pointer-events", "none");
    }
  });

  test("the hero still works with decoration on top of it", async ({
    page,
  }) => {
    /* Asserting the CSS property is not the same as proving a click lands.
       This drives the primary action through the overlay. */
    await visitAt(page, DURING);
    await expect(page.locator(SNOW)).toBeAttached({ timeout: 15_000 });

    const box = page.getByRole("textbox", {
      name: /describe your app in a sentence/i,
    });
    await box.fill("A retail billing system for 40 stores");
    await box.press("Enter");

    await page.waitForURL(/[?&]describe=/, { timeout: 15_000 });
  });

  test("decoration is hidden from assistive technology", async ({ page }) => {
    await visitAt(page, DURING);
    await expect(page.locator(SNOW)).toBeAttached({ timeout: 15_000 });

    /* A screen reader announcing a snowflake canvas is noise in the middle
       of someone's pricing task. */
    for (const sel of [SNOW, SANTA]) {
      await expect(page.locator(sel)).toHaveAttribute("aria-hidden", "true");
    }
  });

  test("a reader who turns it off stays turned off", async ({ page }) => {
    await visitAt(page, DURING);

    const greeting = page.getByTestId("festive-greeting");
    await expect(greeting).toBeVisible({ timeout: 15_000 });
    await greeting.getByRole("button", { name: /Turn off decorations/i }).click();

    await expect(page.locator(SNOW)).toHaveCount(0);

    /* The point of the switch is that it is not re-asked on every page. */
    await page.clock.install({ time: DURING });
    await page.goto("/prices");
    await expect(page.locator(SNOW)).toHaveCount(0);
    await expect(page.getByTestId("festive-greeting")).toHaveCount(0);
  });

  test("prefers-reduced-motion means no moving decoration", async ({
    browser,
  }) => {
    const context = await browser.newContext({ reducedMotion: "reduce" });
    const page = await context.newPage();
    await visitAt(page, DURING);

    /* Santa is hidden outright. The snow canvas may mount, but its effect
       returns before it ever starts an animation frame, so nothing moves --
       assert on what a reader would perceive: a blank canvas. */
    await expect(page.locator(SANTA)).toBeHidden();

    const painted = await page.evaluate(() => {
      const c = document.querySelector<HTMLCanvasElement>(
        '[data-testid="snowfall"]',
      );
      if (!c) return false;
      const ctx = c.getContext("2d");
      if (!ctx || c.width === 0) return false;
      const { data } = ctx.getImageData(0, 0, c.width, c.height);
      for (let i = 3; i < data.length; i += 4) if (data[i] !== 0) return true;
      return false;
    });
    expect(painted, "nothing may be drawn under reduced motion").toBe(false);

    await context.close();
  });
});

test.describe("outside the season", () => {
  test("nothing is rendered after it ends", async ({ page }) => {
    await visitAt(page, AFTER);
    /* Given a moment: a bug here would be the decoration mounting late
       rather than never, and toHaveCount(0) passes instantly on a page that
       simply has not hydrated yet. */
    await page.waitForTimeout(1500);

    await expect(page.locator(SNOW)).toHaveCount(0);
    await expect(page.locator(SANTA)).toHaveCount(0);
    await expect(page.getByTestId("festive-greeting")).toHaveCount(0);
  });

  test("nothing is rendered before it starts", async ({ page }) => {
    await visitAt(page, BEFORE);
    await page.waitForTimeout(1500);

    await expect(page.locator(SNOW)).toHaveCount(0);
    await expect(page.locator(SANTA)).toHaveCount(0);
  });

  test("the page is otherwise unchanged once the season ends", async ({
    page,
  }) => {
    /* The decoration must leave nothing behind: no reserved space, no
       stray overlay, no shifted hero. */
    await visitAt(page, AFTER);
    await expect(
      page.getByRole("textbox", { name: /describe your app in a sentence/i }),
    ).toBeVisible();
    await expect(page.locator(".fixed.inset-0.z-10")).toHaveCount(0);
  });
});

test.describe("the window itself", () => {
  test("starts before it ends, and is a season rather than a year", () => {
    expect(SEASON_START).toBeLessThan(SEASON_END);

    const days = (SEASON_END - SEASON_START) / 86_400_000;
    expect(
      days,
      "a 'seasonal' window longer than two months is just the site now",
    ).toBeLessThanOrEqual(62);
  });

  test("isFestiveSeason is inclusive at the start and exclusive at the end", () => {
    expect(isFestiveSeason(SEASON_START)).toBe(true);
    expect(isFestiveSeason(SEASON_START - 1)).toBe(false);
    /* Exclusive end, so New Year's Day is whole and 2 January is clean. */
    expect(isFestiveSeason(SEASON_END - 1)).toBe(true);
    expect(isFestiveSeason(SEASON_END)).toBe(false);
  });

  test("overdue begins only after the grace period", () => {
    const grace = REMOVAL_GRACE_DAYS * 86_400_000;
    expect(isOverdueForRemoval(SEASON_END)).toBe(false);
    expect(isOverdueForRemoval(SEASON_END + grace - 1)).toBe(false);
    expect(isOverdueForRemoval(SEASON_END + grace)).toBe(true);
  });
});

/**
 * The forcing function. Everything above runs on a mocked clock; this one
 * runs on the real one, and it exists to fail.
 *
 * The decoration already switches itself off on the end date, so a reader
 * is never affected by this. What this catches is the other half: seasonal
 * code that nobody deleted, sitting in the bundle for years because it
 * stopped being visible and therefore stopped being remembered.
 */
test("seasonal code is deleted once the season is well past", () => {
  expect(
    isOverdueForRemoval(),
    [
      "The festive season ended more than " + REMOVAL_GRACE_DAYS + " days ago.",
      "Nothing is rendering (lib/season.ts switched it off on time), but the",
      "code is still here. Delete it now:",
      "",
      "  rm -r frontend/components/seasonal",
      "  rm frontend/lib/season.ts",
      "  rm frontend/tests/seasonal.spec.ts",
      "",
      "then remove the <SeasonalDecor /> line and its import from",
      "frontend/app/layout.tsx, and the 'Seasonal' @keyframes block",
      "(sleigh, sleigh-bob) from frontend/app/globals.css.",
      "",
      "To run it again next year, move SEASON_START/SEASON_END forward",
      "instead.",
    ].join("\n"),
  ).toBe(false);
});
