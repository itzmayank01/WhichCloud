import { test, expect } from "@playwright/test";
import {
  SEASON_START,
  SEASON_END,
  REMOVAL_GRACE_DAYS,
  isFestiveSeason,
  isOverdueForRemoval,
  festiveGreeting,
  NEW_YEAR_FROM,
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
const JINGLE = '[data-testid="jingle-toggle"]';
const JINGLE_START = '[data-testid="jingle-start"]';
const SCENE = '[data-testid="winter-scene"]';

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

/**
 * The jingle. Tested through the mute button, which is the only thing it
 * renders -- there is no way to assert from here that a speaker made a
 * noise, but the button exists exactly as long as the audio graph is
 * running, so its presence is the audible state made visible.
 *
 * Playwright's clicks are trusted gestures, which is what makes this
 * testable at all: a synthetic `dispatchEvent` does NOT unblock audio in
 * Chrome, and an earlier version of this check passed against a page that
 * was in fact silent.
 */
test.describe("the winter band", () => {
  test("a train crosses a snowbound mountain line at the foot of the page", async ({
    page,
  }) => {
    await visitAt(page, DURING);
    const scene = page.locator(SCENE);
    await expect(scene).toBeAttached({ timeout: 15_000 });

    /* The train is a <g> inside the same SVG rather than an element
       layered on top, which is what keeps it on the rails at every
       width. If it ever stops animating, the band becomes a static
       picture and nobody notices for a season. */
    const train = scene.locator(".wc-train");
    await expect(train).toBeAttached();
    await expect(train).toHaveCSS("animation-name", "wc-train");

    // Decoration: never clickable, never announced.
    await expect(scene).toHaveCSS("pointer-events", "none");
    await expect(scene).toHaveAttribute("aria-hidden", "true");
  });

  test("the train stays on the rails, not beside them", async ({ page }) => {
    await visitAt(page, DURING);
    await expect(page.locator(SCENE)).toBeAttached({ timeout: 15_000 });
    const offset = await page.locator(SCENE).evaluate((el) => {
      const svg = el.querySelector("svg") as SVGSVGElement;
      const rail = svg.querySelector("line") as SVGLineElement;
      const train = svg.querySelector(".wc-train") as SVGGElement;
      // Both in screen pixels, so this compares what a reader sees
      // rather than what the markup claims.
      return Math.round(
        train.getBoundingClientRect().bottom - rail.getBoundingClientRect().bottom,
      );
    });
    // Wheels on the rail, give or take the rail's own thickness.
    expect(Math.abs(offset)).toBeLessThan(10);
  });

  test("the band never widens the page", async ({ page }) => {
    /* The train parks outside the viewBox between runs. If the wrapper
       ever stops clipping, that becomes a horizontal scrollbar across
       the whole landing page -- a far worse bug than no train. */
    await visitAt(page, DURING);
    await expect(page.locator(SCENE)).toBeAttached({ timeout: 15_000 });
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(250);
      const overflow = await page.evaluate(
        () =>
          document.documentElement.scrollWidth -
          document.documentElement.clientWidth,
      );
      expect(overflow, `overflow at ${width}px`).toBeLessThanOrEqual(4);
    }
  });

  test("it is the landing page only, and only in season", async ({ page }) => {
    await visitAt(page, DURING, "/pricing");
    await page.waitForTimeout(400);
    await expect(page.locator(SCENE)).toHaveCount(0);

    await visitAt(page, AFTER);
    await page.waitForTimeout(400);
    await expect(page.locator(SCENE)).toHaveCount(0);
  });

  test("turning the decorations off takes the band with it", async ({
    page,
  }) => {
    await visitAt(page, DURING);
    await expect(page.locator(SCENE)).toBeAttached({ timeout: 15_000 });
    await page.getByRole("button", { name: /Turn off decorations/i }).click();
    await expect(page.locator(SCENE)).toHaveCount(0);
    await expect(page.locator(SNOW)).toHaveCount(0);
  });
});

test.describe("the jingle", () => {
  test("plays on the landing page after a click, and offers a way to stop", async ({
    page,
  }) => {
    await visitAt(page, DURING);
    await expect(page.locator(SNOW)).toBeAttached({ timeout: 15_000 });

    /* Two advances, on either side of the click, and the order is the
       whole trick. The mocked clock does not tick on its own, so the
       component's own setup has to be let through BEFORE the gesture --
       otherwise it arms its listener after the click has already gone by
       and then waits for a second one that never comes. Nothing in the
       product depends on a clock that does not tick; this is the price of
       freezing it to test the calendar. */
    await page.clock.runFor(300);
    await page.clock.runFor(300);
    await page.mouse.click(10, 400);
    await page.clock.runFor(600);
    await expect(page.locator(JINGLE)).toBeVisible({ timeout: 5_000 });
    await expect(page.locator(JINGLE)).toHaveAttribute(
      "aria-label",
      /stop/i,
    );
  });

  test("a visit that touches nothing is never silent with no way to play", async ({
    page,
  }) => {
    /* The complaint this exists for: open the site, and nothing happens.
       Browsers will not start audio before a gesture and no code changes
       that, so the honest contract is an either/or -- it is playing, or
       there is a button offering to. Never neither. Both outcomes are
       legitimate and which one occurs depends on whether this browser has
       granted the origin media engagement, so the test asserts the
       disjunction rather than picking one. */
    await visitAt(page, DURING);
    await page.clock.runFor(1500);

    const playing = page.locator(JINGLE);
    const offered = page.locator(JINGLE_START);
    await expect(playing.or(offered).first()).toBeVisible({ timeout: 10_000 });
  });

  test("the offer starts it, and is not the only way out", async ({ page }) => {
    await visitAt(page, DURING);
    await page.clock.runFor(1500);
    const offered = page.locator(JINGLE_START);
    if ((await offered.count()) === 0) {
      // This browser autoplayed. Nothing to offer, nothing to test.
      await expect(page.locator(JINGLE)).toBeVisible();
      return;
    }
    await expect(offered).toContainText(/Play the jingle/i);
    /* The dismiss sits BESIDE the play button, not inside it. Nested, the
       browser fired the outer control too and "no thanks" started the
       music -- so this asserts the one that is easy to get wrong. */
    await offered.getByRole("button", { name: /stay quiet/i }).click();
    await expect(offered).toHaveCount(0);
    await expect(page.locator(JINGLE)).toHaveCount(0);
  });

  test("stops for good when told to, and stays stopped", async ({ page }) => {
    await visitAt(page, DURING);
    await page.clock.runFor(300);
    await page.clock.runFor(300);
    await page.mouse.click(10, 400);
    await page.clock.runFor(600);
    await page.locator(JINGLE).click();
    await expect(page.locator(JINGLE)).toHaveCount(0);

    // A reader says no once, not once per visit.
    await page.reload();
    await page.clock.runFor(300);
    await page.clock.runFor(300);
    await page.mouse.click(10, 400);
    await page.clock.runFor(600);
    await expect(page.locator(JINGLE)).toHaveCount(0);
  });

  test("is the landing page only", async ({ page }) => {
    /* Inside the product somebody is working on a bill. The front door is
       the one page where a flourish is a welcome rather than an
       interruption. */
    for (const path of ["/pricing", "/estimate"]) {
      await visitAt(page, DURING, path);
      await page.clock.runFor(300);
      await page.mouse.click(10, 400);
      await page.clock.runFor(600);
      await expect(page.locator(JINGLE)).toHaveCount(0);
    }
  });

  test("turning the decorations off takes the sound with it", async ({
    page,
  }) => {
    await visitAt(page, DURING);
    await page.evaluate(() =>
      localStorage.setItem("whichcloud:seasonal-decor", "off"),
    );
    await page.reload();
    await page.clock.runFor(300);
    await page.mouse.click(10, 400);
    await page.clock.runFor(600);
    await expect(page.locator(JINGLE)).toHaveCount(0);
    await expect(page.locator(SNOW)).toHaveCount(0);
  });

  test("is silent out of season, like everything else here", async ({
    page,
  }) => {
    await visitAt(page, AFTER);
    await page.clock.runFor(300);
    await page.mouse.click(10, 400);
    await page.clock.runFor(600);
    await expect(page.locator(JINGLE)).toHaveCount(0);
  });
});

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

  test("saying thanks to the greeting is not re-asked on the next page", async ({
    page,
  }) => {
    await visitAt(page, DURING);

    const greeting = page.getByTestId("festive-greeting");
    await expect(greeting).toBeVisible({ timeout: 15_000 });
    await greeting.getByRole("button", { name: /^Thanks$/ }).click();
    await expect(greeting).toHaveCount(0);

    /* It was dismissed in sessionStorage, so a second tab -- or anyone who
       closed the first -- got the panel over the bottom-right corner of
       every page again. The snow stays; only the panel is answered. */
    await page.clock.install({ time: DURING });
    await page.goto("/prices");
    await expect(page.locator(SNOW)).toBeAttached({ timeout: 15_000 });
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

  test("the greeting does not wish anyone a happy new year in mid-December", () => {
    /* The window opens on 10 December. "Happy New Year" from that morning
       reads as a template nobody checked. */
    expect(festiveGreeting(SEASON_START)).toMatch(/season/i);
    expect(festiveGreeting(NEW_YEAR_FROM - 1)).toMatch(/season/i);
    expect(festiveGreeting(NEW_YEAR_FROM)).toMatch(/new year/i);
    expect(festiveGreeting(SEASON_END - 1)).toMatch(/new year/i);
    expect(NEW_YEAR_FROM).toBeGreaterThan(SEASON_START);
    expect(NEW_YEAR_FROM).toBeLessThan(SEASON_END);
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
      "frontend/app/layout.tsx, the <JingleBells /> line and its import",
      "and the <WinterScene /> line from frontend/app/page.tsx, plus",
      "their imports, and the 'Seasonal' @keyframes block (sleigh,",
      "sleigh-bob, wc-train and the .wc-train rule) from",
      "frontend/app/globals.css.",
      "",
      "To run it again next year, move SEASON_START/SEASON_END forward",
      "instead.",
    ].join("\n"),
  ).toBe(false);
});
