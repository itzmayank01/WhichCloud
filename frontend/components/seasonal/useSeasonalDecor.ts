"use client";

import { useEffect, useState } from "react";
import { isFestiveSeason } from "@/lib/season";

/**
 * The one answer to "should anything festive render right now?".
 *
 * It existed three times over before this: SeasonalDecor kept it in
 * component state, JingleBells re-read the same localStorage key, and
 * SnowCap needed it in a third place entirely -- on the other side of the
 * tree, under the hero. Three copies of a rule that has to agree, and one
 * of them owned the switch, so turning decoration off updated the snow
 * and left the drifts sitting on the buttons until a reload.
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
