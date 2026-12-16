import { test, type Page } from "@playwright/test";

/**
 * Stand aside when the shared anonymous estimate allowance is spent.
 *
 * A signed-out caller gets a few architecture estimates a month per IP.
 * Once they are gone, a test about the UI cannot reach the UI it is about,
 * and that is not a defect — so it skips rather than going red for a reason
 * nobody can read off the result.
 *
 * This lives in one file because it previously lived in two, and both
 * copies matched the notice by its prose:
 *
 *     /used all \d+ architecture estimates/i
 *
 * The notice was later rewritten to "Allowance spent … the free allowance
 * without an account is used up here". Neither copy matched any more, so
 * the guard quietly stopped guarding and the tests began failing on a
 * spent allowance instead of skipping — which is worse than having no
 * guard, because a suite that goes red for non-defects is a suite people
 * learn to ignore.
 *
 * So it keys on `data-testid`, which exists for this and changes only
 * deliberately. The prose patterns are kept as a fallback for any gate
 * that does not render through AllowanceNotice, and are deliberately
 * loose.
 */
export async function skipIfAllowanceSpent(page: Page): Promise<void> {
  const byTestId = page.getByTestId("allowance-notice").first();
  const byProse = page
    .getByText(
      /allowance spent|free allowance without an account|used all \d+ architecture estimates/i,
    )
    .first();

  for (const locator of [byTestId, byProse]) {
    if (await locator.isVisible().catch(() => false)) {
      test.skip(
        true,
        "anonymous estimate allowance is spent on this machine — not a UI failure",
      );
      return;
    }
  }
}
