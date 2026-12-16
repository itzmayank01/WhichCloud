"use client";

import Link from "next/link";
import { SignInButton, useAuth } from "@clerk/nextjs";
import type { UpgradePrompt } from "@/lib/api";

/**
 * A spent allowance, said once and offering the step that actually helps.
 *
 * Five places rendered this and all five were hand-rolled: the cost rail,
 * the audit workbench, and both banners on /terraform, in three different
 * colour schemes and four type sizes. Two things were wrong in all of them.
 *
 * The first was tone. A plan limit arrives as a 402 and was dressed as a
 * failure -- amber rules, a warning glyph, the whole sentence set in the
 * caution colour at medium weight. Nothing has gone wrong: the request was
 * understood, the workload is fine, and the account is simply out of
 * allowance. That is an offer, and it reads as one here.
 *
 * The second was the button, and it mattered more. The API's own wording
 * for an anonymous caller is "Signing in gives you your own allowance" --
 * and the only control under it said "Upgrade to Pro Engineer". It asked
 * someone with no account to buy a plan, skipping the free step its own
 * sentence had just recommended, which is both the wrong favour and the
 * wrong order: nobody buys a plan before they have somewhere to put it.
 * So the primary action follows who is asking. Signed out, it is Sign in,
 * and the plans are the quieter second option. Signed in, the allowance
 * really is spent and the upgrade is the way forward, so it leads.
 *
 * The reset is stated once. The server's sentence already ends with "the
 * counter resets on the 1st"; the cost rail printed "Your allowance resets
 * at the start of next month." underneath it as well, which is the same
 * fact in different words, and the second telling makes a reader wonder
 * whether it is a different deadline.
 */
export function AllowanceNotice({
  upgrade,
  className = "",
}: {
  upgrade: UpgradePrompt;
  /** Spacing from the caller; this component owns nothing outside its box. */
  className?: string;
}) {
  const { isSignedIn } = useAuth();

  return (
    <div
      /* A stable hook for the tests that must stand aside when the shared
         anonymous allowance is spent. They used to match the prose, and
         when the prose was rewritten the guard stopped matching without
         anyone noticing: the tests then went red for a reason that is not
         a defect, which is the fastest way to teach a team to ignore a red
         suite. Copy is for readers and changes; this is for the suite. */
      data-testid="allowance-notice"
      role="status"
      className={`rounded-lg border border-accent-line border-l-2 border-l-accent bg-accent-wash px-3.5 py-3 ${className}`}
    >
      <p className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.13em] text-accent">
        Allowance spent
      </p>

      {/* The service's own wording, not a paraphrase: it is the only part
          that knows which allowance ran out and what the number was. */}
      <p className="mt-1.5 text-[12.5px] leading-relaxed text-ink-2">
        {upgrade.detail}
      </p>

      <div className="mt-2.5 flex flex-wrap items-center gap-2">
        {isSignedIn ? (
          <Link
            href={upgrade.upgrade_url}
            className="inline-flex items-center gap-1.5 rounded-lg bg-accent px-3 py-1.5 text-[12px] font-semibold text-canvas transition-opacity hover:opacity-90"
          >
            Upgrade to {upgrade.plan_name}
          </Link>
        ) : (
          <>
            <SignInButton mode="modal">
              <button
                type="button"
                className="inline-flex items-center gap-1.5 rounded-lg bg-accent px-3 py-1.5 text-[12px] font-semibold text-canvas transition-opacity hover:opacity-90"
              >
                Sign in — it&apos;s free
              </button>
            </SignInButton>
            <Link
              href={upgrade.upgrade_url}
              className="inline-flex items-center gap-1 rounded-lg px-2 py-1.5 text-[12px] font-medium text-ink-2 underline-offset-2 transition-colors hover:text-ink hover:underline"
            >
              See plans
              <span aria-hidden>→</span>
            </Link>
          </>
        )}
      </div>
    </div>
  );
}
