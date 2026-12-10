"use client";

import { useEffect, useState } from "react";
import { isFestiveSeason } from "@/lib/season";
import { Snowfall } from "./Snowfall";

/**
 * The seasonal layer: what shows, when, and how to make it stop.
 *
 * Mounted once in the root layout. Three things decide whether anything
 * renders at all, and all three can veto:
 *
 *   - the date, from lib/season.ts, which is what makes this self-removing;
 *   - the reader, via a switch that persists;
 *   - prefers-reduced-motion, handled inside each animated piece.
 *
 * Why the switch exists. People choose a cloud-pricing tool to concentrate
 * on a bill, sometimes for work they are anxious about, and decoration they
 * cannot dismiss is the kind of charming idea that turns into a support
 * email. Seasonal and optional costs one line of localStorage; seasonal and
 * compulsory costs goodwill from exactly the readers who use the product
 * most.
 *
 * Nothing renders on the server. The date is read from the reader's clock
 * (see lib/season.ts for why), so a server-rendered guess would disagree
 * with the client and React would report a hydration mismatch — on every
 * page, for a snowflake. Mounting after hydration sidesteps that entirely,
 * at the cost of the snow starting a frame late, which nobody can see.
 */

const STORAGE_KEY = "whichcloud:seasonal-decor";

export function SeasonalDecor() {
  const [mounted, setMounted] = useState(false);
  const [enabled, setEnabled] = useState(true);
  const [greetingOpen, setGreetingOpen] = useState(false);

  useEffect(() => {
    setMounted(true);
    try {
      const saved = window.localStorage.getItem(STORAGE_KEY);
      /* Default on, off only if explicitly turned off. A missing key is a
         reader who has never expressed a preference, not one who said no. */
      if (saved === "off") setEnabled(false);
      /* The greeting is shown once per browser. Re-announcing the new year
         on every page view is nagging, not cheer. */
      if (window.sessionStorage.getItem(STORAGE_KEY + ":greeted") !== "1") {
        setGreetingOpen(true);
      }
    } catch {
      /* Private mode, or storage disabled. Decoration on, preference not
         remembered — never a reason to fail. */
    }
  }, []);

  function turnOff() {
    setEnabled(false);
    setGreetingOpen(false);
    try {
      window.localStorage.setItem(STORAGE_KEY, "off");
    } catch {
      /* ignored: the preference holds for this page either way */
    }
  }

  function dismissGreeting() {
    setGreetingOpen(false);
    try {
      window.sessionStorage.setItem(STORAGE_KEY + ":greeted", "1");
    } catch {
      /* ignored */
    }
  }

  if (!mounted || !isFestiveSeason() || !enabled) return null;

  return (
    <>
      <Snowfall />

      {/* Santa, crossing occasionally rather than circling.
          A loop short enough to notice is a loop short enough to irritate:
          the keyframes below put him on screen for about eleven seconds of
          every fifty and off it the rest of the time. */}
      <div
        aria-hidden="true"
        data-testid="santa"
        className="pointer-events-none fixed left-0 top-20 z-10 select-none motion-reduce:hidden"
      >
        <div className="animate-[sleigh_50s_linear_infinite] text-[28px] leading-none will-change-transform">
          <span className="inline-block animate-[sleigh-bob_2.6s_ease-in-out_infinite]">
            🦌🛷🎅
          </span>
        </div>
      </div>

      {greetingOpen && (
        <div
          data-testid="festive-greeting"
          role="status"
          /* Solid bg-surface, not bg-surface/95. `--surface` is defined as
             `var(--paper)`, and Tailwind's opacity modifier cannot split a
             nested var into channels -- it emits an invalid colour and the
             panel renders fully transparent, which it did: the greeting sat
             unreadable on top of the cost chart behind it.
             z-40 puts it above the header (z-30). */
          className="fixed bottom-4 right-4 z-40 max-w-[min(20rem,calc(100vw-2rem))] rounded-xl border border-accent-line bg-surface px-4 py-3 shadow-lg motion-safe:animate-[fadeIn_240ms_ease-out]"
        >
          <p className="text-[13px] font-semibold text-ink">
            <span aria-hidden="true">🍬</span> Happy New Year from WhichCloud
          </p>
          <p className="mt-1 text-[12px] leading-relaxed text-ink-2">
            Here&apos;s to a year of smaller bills. The prices underneath are
            the same real ones — only the snow is seasonal.
          </p>
          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={dismissGreeting}
              className="rounded-lg bg-accent px-2.5 py-1 text-[12px] font-semibold text-canvas transition-opacity hover:opacity-90"
            >
              Thanks
            </button>
            <button
              type="button"
              onClick={turnOff}
              className="rounded-lg px-2 py-1 text-[12px] font-medium text-ink-2 underline-offset-2 transition-colors hover:text-ink hover:underline"
            >
              Turn off decorations
            </button>
          </div>
        </div>
      )}
    </>
  );
}
