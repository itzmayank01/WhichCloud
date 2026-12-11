"use client";

import { useEffect, useState } from "react";
import { festiveGreeting, SEASON_START } from "@/lib/season";
import { Snowfall } from "./Snowfall";
import {
  DECOR_KEY,
  turnOffSeasonalDecor,
  useSeasonalDecor,
} from "./useSeasonalDecor";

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

const STORAGE_KEY = DECOR_KEY;
/** Keyed to the season, so a dismissal does not outlive the decoration. */
const GREETED_KEY = `${STORAGE_KEY}:greeted:${SEASON_START}`;

export function SeasonalDecor() {
  /* The date, the switch and "not on the server" now live in one hook,
     shared with the snow caps under the hero -- see useSeasonalDecor. They
     were three copies of the same rule, and the copy that owned the switch
     left the others running until a reload. */
  const enabled = useSeasonalDecor();
  const [greetingOpen, setGreetingOpen] = useState(false);
  /* Read on the client only, like everything else here: the wording depends
     on the date and the date comes from the reader's clock. */
  const [greeting, setGreeting] = useState("");

  useEffect(() => {
    setGreeting(festiveGreeting());
    try {
      /* Once per browser per season. This said "once per browser" and used
         sessionStorage, which is once per TAB: saying Thanks dismissed it
         until the next tab, and a panel that covers the bottom-right corner
         of every page came back all day. The season is in the key so next
         December greets again rather than staying silent forever. */
      if (window.localStorage.getItem(GREETED_KEY) !== "1") {
        setGreetingOpen(true);
      }
    } catch {
      /* Private mode, or storage disabled. Never a reason to fail. */
    }
  }, []);

  function turnOff() {
    setGreetingOpen(false);
    // Tells every seasonal piece at once, this tab and any other.
    turnOffSeasonalDecor();
  }

  function dismissGreeting() {
    setGreetingOpen(false);
    try {
      window.localStorage.setItem(GREETED_KEY, "1");
    } catch {
      /* ignored */
    }
  }

  if (!enabled) return null;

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
        className="pointer-events-none fixed left-0 top-20 z-10 select-none text-ink-2 motion-reduce:hidden"
      >
        <div className="animate-[sleigh_50s_linear_infinite] will-change-transform">
          <div className="animate-[sleigh-bob_5.2s_ease-in-out_infinite]">
            <Sleigh />
          </div>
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
            <span aria-hidden="true">🍬</span> {greeting}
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

/**
 * Line-art sleigh in the site's own ink, with one red accent and a trail of
 * fading sparkles. Drawn as SVG rather than emoji: emoji render differently
 * on every platform, face the wrong way when mirrored, and cannot pick up the
 * theme. Strokes use currentColor, so it reads in light and dark alike.
 */
function Sleigh() {
  return (
    <svg
      viewBox="0 0 260 80"
      className="h-[56px] w-[182px] overflow-visible md:h-[72px] md:w-[234px]"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {/* sparkle trail */}
      <g stroke="none" fill="#e8b84a">
        <circle cx="10" cy="46" r="1.6" opacity=".25" />
        <circle cx="26" cy="40" r="2" opacity=".4" />
        <path d="M44 36l1.6 3.4 3.4 1.6-3.4 1.6L44 46l-1.6-3.4L39 41l3.4-1.6z" opacity=".65" />
        <circle cx="62" cy="50" r="1.6" opacity=".5" />
      </g>
      {/* reins */}
      <path d="M118 44C140 38 160 36 178 38" strokeWidth="1.2" opacity=".7" />
      {/* lead reindeer */}
      <g>
        <path d="M184 40c8-1 16 0 22 2l8-8" />
        <path d="M214 34l6-6 8 2-3 6-6 3" />
        <path d="M222 28l-2-9m2 9l5-8m-5 8l-7-5" strokeWidth="1.6" />
        <circle cx="229" cy="31" r="1.5" fill="#d64545" stroke="none" />
        <path d="M188 42l-10 12-6 6m16-18l-2 14 2 8m22-16l6 12 7 4m-9-18l-6 8-8 6" />
      </g>
      {/* sleigh */}
      <g>
        <path d="M70 58c-14 0-18-10-12-14" strokeWidth="2.4" />
        <path d="M70 58h56c8 0 12-6 10-12" strokeWidth="2.4" />
        <path d="M80 56V44c0-4 3-6 7-6h38c4 0 7 2 7 6l-3 12" fill="#d64545" fillOpacity=".92" stroke="#b83232" />
        <path d="M84 58v-4m34 4v-4" />
        {/* Santa and sack */}
        <circle cx="106" cy="36" r="5.2" fill="currentColor" fillOpacity=".08" />
        <path d="M101 33c1-8 9-9 12-3l3-4-3-1" fill="#d64545" stroke="#b83232" />
        <circle cx="116" cy="25.5" r="2" fill="#fff" stroke="currentColor" strokeWidth="1" />
        <path d="M86 40c-6-8 2-16 8-12 3 2 4 6 2 10z" fill="#e8b84a" fillOpacity=".85" stroke="#b9892a" />
      </g>
    </svg>
  );
}
