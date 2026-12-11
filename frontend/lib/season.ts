/**
 * When the festive decoration exists, and — more importantly — when it stops.
 *
 * Seasonal decoration has one failure mode that matters: it outlives its
 * season. Snow falling on a cloud-pricing tool in March does not read as
 * festive, it reads as abandoned, and it quietly undermines the thing this
 * product is actually selling, which is that its numbers are current. So the
 * end date is not a reminder to someone — it is the mechanism. Outside this
 * window every seasonal component returns null and ships nothing: no canvas,
 * no listeners, no animation frames.
 *
 * `tests/seasonal.spec.ts` additionally fails once the window is a month
 * gone, naming the files to delete. The code disabling itself is what keeps
 * the site correct; that test is what keeps the repository clean, because
 * dead decoration nobody can see is exactly the kind of thing that survives
 * for years.
 *
 * UTC on both ends, deliberately. A window in local time begins and ends at
 * a different instant for every reader, and "is it over?" stops having one
 * answer — which is awkward for a decoration and genuinely bad for the test
 * that decides whether this code should still be here.
 */

/** First instant the decoration may appear. */
export const SEASON_START = Date.UTC(2026, 11, 10, 0, 0, 0); // 10 Dec 2026

/**
 * First instant it must not. Exclusive, so New Year's Day is included in
 * full and the site is plain again on 2 January.
 */
export const SEASON_END = Date.UTC(2027, 0, 2, 0, 0, 0); // 2 Jan 2027

/**
 * First instant "Happy New Year" is a greeting rather than a prediction.
 *
 * The window opens on 10 December and the panel wished everyone a happy new
 * year from that morning on -- three weeks early, which reads as a template
 * nobody checked rather than as a greeting. Christmas week is where the two
 * halves of the season meet, so that is where the wording turns over.
 */
export const NEW_YEAR_FROM = Date.UTC(2026, 11, 27, 0, 0, 0); // 27 Dec 2026

/** What the festive panel says, given the date. */
export function festiveGreeting(now: number = Date.now()): string {
  return now >= NEW_YEAR_FROM
    ? "Happy New Year from WhichCloud"
    : "Season's greetings from WhichCloud";
}

/** How long after the end the code may linger before the test complains. */
export const REMOVAL_GRACE_DAYS = 30;

/**
 * Note this is evaluated against the READER's clock, not the server's.
 *
 * That is a deliberate trade, not an oversight. The pages this mounts on are
 * statically generated and served from the CDN edge — the comment in
 * proxy.ts explains how much work went into keeping them that way — and
 * asking the server for the date would make every one of them dynamic, so a
 * decoration would cost the whole site its edge caching.
 *
 * What it costs instead: someone whose clock is wrong by weeks sees snow at
 * the wrong time. That is cosmetic, affects one reader, and is worth far
 * less than the caching. Nothing about correctness, pricing or billing is
 * decided here.
 */
export function isFestiveSeason(now: number = Date.now()): boolean {
  return now >= SEASON_START && now < SEASON_END;
}

/** True once the grace period after the season has also passed. */
export function isOverdueForRemoval(now: number = Date.now()): boolean {
  return now >= SEASON_END + REMOVAL_GRACE_DAYS * 86_400_000;
}
