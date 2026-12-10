"use client";

import { useEffect, useState } from "react";
import { isFestiveSeason } from "@/lib/season";

/**
 * The one answer to "should anything festive render right now?".
 *
 * It was in two places before this and on its way to a third:
 * SeasonalDecor kept it in component state and JingleBells re-read the
 * same localStorage key. Copies of a rule that has to agree, with only
 * one of them owning the switch -- so turning decoration off updated
 * whichever piece held the state and left the rest running until a
 * reload. One answer, and an event so every piece hears the switch at
 * once, in this tab and in any other.
 *
 * Three vetoes, any one of which is final:
 *   - the date, from lib/season.ts, which is what makes this self-removing;
 *   - the reader's switch, which persists;
 *   - never during the server render, because the date comes from the
 *     reader's clock and a server-rendered guess is a hydration mismatch
 *     on every page, for a snowflake.
 *
 * `prefers-reduced-motion` is deliberately NOT one of them. It means no
 * MOTION; a drift of snow sitting still on a card is not motion, and the
 * pieces that do move check it themselves.
 */

export const DECOR_KEY = "whichcloud:seasonal-decor";

/** Fired when the switch is thrown, so every piece hears it at once. */
const CHANGED = "whichcloud:seasonal-change";

export function seasonalDecorEnabled(): boolean {
  try {
    return window.localStorage.getItem(DECOR_KEY) !== "off";
  } catch {
    /* Private mode, or storage disabled. Decoration on, preference not
       remembered -- never a reason to fail. */
    return true;
  }
}

/** Turn it off everywhere, now and on the next visit. */
export function turnOffSeasonalDecor(): void {
  try {
    window.localStorage.setItem(DECOR_KEY, "off");
  } catch {
    /* ignored: the event below still holds for this page */
  }
  window.dispatchEvent(new Event(CHANGED));
}

export function useSeasonalDecor(): boolean {
  const [on, setOn] = useState(false);

  useEffect(() => {
    const read = () => setOn(isFestiveSeason() && seasonalDecorEnabled());
    read();
    window.addEventListener(CHANGED, read);
    // `storage` fires in OTHER tabs: turning decoration off in one should
    // not leave a second tab snowing.
    window.addEventListener("storage", read);
    return () => {
      window.removeEventListener(CHANGED, read);
      window.removeEventListener("storage", read);
    };
  }, []);

  return on;
}
