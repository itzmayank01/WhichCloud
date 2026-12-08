import { test, expect } from "@playwright/test";

/**
 * The two pages a reader reaches when something has gone wrong, and the
 * menu they reach for when they want to leave.
 *
 * All three were dead ends. There was no `not-found.tsx` and no `error.tsx`
 * anywhere in the app, so a wrong URL got Next.js's stock "404 | This page
 * could not be found" and an unhandled error got the bare "Application
 * error: a client-side exception has occurred" -- no header, no navigation,
 * no way back. And the navigation menu closed only via its own X or by
 * following a link: Escape did nothing and clicking the page did nothing,
 * so opening it and changing your mind left it covering the screen.
 *
 * None of this shows up in a happy-path test, which is exactly why it
 * survived.
 */

test("a wrong URL lands on a branded page with somewhere to go", async ({ page }) => {
  const response = await page.goto("/no-such-page-exists-here");

  /* Still a real 404 to anything that cares. Rendering a nice page with a
     200 would be worse than the stock one. */
  expect(response?.status(), "a missing page must still answer 404").toBe(404);

  await expect(page.getByRole("heading", { level: 1 })).toContainText(
    /isn't here/i,
  );

  /* The site header, which the stock page does not have. */
  await expect(page.getByRole("link", { name: /WhichCloud home/i })).toBeVisible();

  /* And real destinations, not just "go back". */
  for (const href of ["/estimate", "/prices", "/terraform", "/pricing"]) {
    await expect(
      page.locator(`a[href="${href}"]`).first(),
      `the 404 page should offer ${href}`,
    ).toBeVisible();
  }
});

test("the stock Next.js 404 wording is gone", async ({ page }) => {
  await page.goto("/no-such-page-exists-here");
  await expect(page.locator("body")).not.toContainText(
    "This page could not be found",
  );
});

test("the nav menu closes on Escape and on an outside click", async ({ page }) => {
  /* The menu button only exists below the 1200px breakpoint, where the
     desktop nav bar is hidden -- which includes every phone and a good
     number of laptops. */
  await page.setViewportSize({ width: 1024, height: 800 });
  await page.goto("/");

  const toggle = page.getByRole("button", { name: /open menu/i });
  await expect(toggle).toBeVisible();

  // Escape
  await toggle.click();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(
    page.getByRole("navigation", { name: "Main" }),
    "Escape must close the menu",
  ).toBeHidden();

  // Outside click
  await toggle.click();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
  /* Low on the page, clear of the panel. force: true because the scrim
     covers it -- which is the point: the press should dismiss, and
     Playwright's actionability check would otherwise refuse the click for
     exactly the reason that makes it the right test. */
  await page.mouse.click(500, 700);
  await expect(
    page.getByRole("navigation", { name: "Main" }),
    "a click outside the panel must close the menu",
  ).toBeHidden();
});

test("the menu reopens after being dismissed", async ({ page }) => {
  /* Guards the toggle-vs-outside-click interaction: if the button's own
     press were treated as "outside", the handler would close the menu and
     the button's onClick would immediately reopen it -- or, with the order
     reversed, it would never open at all. */
  await page.setViewportSize({ width: 1024, height: 800 });
  await page.goto("/");

  const nav = page.getByRole("navigation", { name: "Main" });
  await page.getByRole("button", { name: /open menu/i }).click();
  await expect(nav).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(nav).toBeHidden();
  await page.getByRole("button", { name: /open menu/i }).click();
  await expect(nav, "the menu must still open after a dismiss").toBeVisible();
});
