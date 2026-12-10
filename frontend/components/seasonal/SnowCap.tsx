"use client";

import { useEffect, useState } from "react";
import { useSeasonalDecor } from "./useSeasonalDecor";

/**
 * Snow settled along the top edge of something.
 *
 * Falling snow passes behind the page and reads as a filter over it.
 * Snow that has LANDED reads as weather the page is actually in, which is
 * the difference between a seasonal effect and a seasonal overlay -- so
 * this goes on the surfaces a reader is already looking at: the primary
 * button, the tops of the preview cards.
 *
 * WHY A TILED BACKGROUND AND NOT AN <svg> STRETCHED TO WIDTH. The drift
 * has to sit on a 120px button and a 420px card. A single SVG scaled to
 * each would give the button fat lumps and the card thin ones -- the same
 * drawing stretched, which is exactly what fake snow looks like. A tile
 * repeated along x keeps every lump the same size whatever it sits on,
 * and the path's start and end heights match so the seam does not show.
 *
 * It cannot touch anything: `pointer-events: none` and aria-hidden. A
 * decoration that intercepts a click on "Price it" is not a decoration,
 * it is a bug on the primary action.
 */

/** One tile of drift. Flat along the bottom, lumpy along the top.
 *
 *  The first version filled 9px of solid white below the lumps, which on
 *  a 40px button is not snow, it is a white bar with a wavy edge. The
 *  body is thin now: the lumps ride between y=1 and y=8, and only the
 *  last 5px are solid -- that solid part is the bit that overlaps the
 *  surface, so it reads as snow resting ON the edge rather than a shape
 *  floating above it.
 *
 *  Starts and ends at y=6 so consecutive tiles meet at the same height
 *  and the seam does not show. */
const TILE =
  "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 120 16'>" +
  "<path fill='#000' d='M0 16 L0 8 C8 3 16 9 26 6 C36 3 44 10 54 7 " +
  "C64 4 72 1 82 5 C92 9 100 4 110 7 C114 8 117 8 120 8 L120 16 Z'/>" +
  "</svg>";

/* Used as a MASK, not as an image, so the colour is `var(--snow)` in CSS
   and follows the theme. Baking a fill into the data URL meant one fixed
   colour: near-white, which is correct on the dark theme and invisible in
   light mode, where the cards are white too -- the drifts simply were not
   there. The token already existed for the falling snow (#ffffff dark,
   #a9bdd6 light); this just uses it. */
const TILE_MASK = `url("data:image/svg+xml,${encodeURIComponent(TILE)}")`;

/** Thins the drift out at both ends.
 *
 *  Without it the tile is cut off square, so snow stops dead in mid-air
 *  at each end and sits as a rectangle over a rounded corner. Real snow
 *  on an edge peters out; this is that, in one gradient. */
const FADE_ENDS =
  "linear-gradient(to right, transparent 0, #000 12%, #000 88%, transparent 100%)";

/** How deep the drift lies, and how wide one lump is.
 *
 *  Two sizes rather than one, because a 16px crust that looks like snow
 *  on a 97px button looks like a pencil line on a 480px card. The tile
 *  widens with the depth so the lumps keep their proportions instead of
 *  stretching. */
const DEPTH = {
  sm: { h: 16, top: 11, tile: 52 },
  md: { h: 20, top: 14, tile: 70 },
} as const;

export function SnowCap({
  /** How far in from each end the drift stops, so corners stay rounded. */
  inset = "0.5rem",
  /** `md` for a wide surface such as a card, `sm` for a button. */
  depth = "sm",
  /** Any CSS colour. The default follows the theme. */
  color = "var(--snow)",
  className = "",
}: {
  inset?: string;
  depth?: keyof typeof DEPTH;
  color?: string;
  className?: string;
}) {
  const size = DEPTH[depth];
  const show = useSeasonalDecor();
  const [settled, setSettled] = useState(false);

  useEffect(() => {
    if (!show) return;
    let reduced = false;
    try {
      reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    } catch {
      /* no matchMedia: treat as no preference and animate */
    }
    /* It accumulates rather than appearing, so the flip to "settled" is a
       frame or two late on purpose: the browser needs a start value to
       animate FROM, and setting both in one paint is a jump rather than a
       transition. Reduced motion skips the wait, and the class list below
       drops the transition entirely, so it is simply already there. */
    const t = setTimeout(() => setSettled(true), reduced ? 0 : 120);
    return () => clearTimeout(t);
  }, [show]);

  if (!show) return null;

  return (
    <span
      aria-hidden="true"
      data-testid="snow-cap"
      className={`pointer-events-none absolute left-0 right-0 z-[1] select-none motion-safe:transition-[transform,opacity] motion-safe:duration-[1400ms] motion-safe:ease-out ${className}`}
      style={{
        top: `-${size.top}px`,
        height: `${size.h}px`,
        marginLeft: inset,
        marginRight: inset,
        /* The fade lives on this element and the drift on the one inside.
           Two elements with one mask each, rather than two mask layers and
           `mask-composite`, which older Safari does not understand -- and a
           mask it does not understand is a mask it ignores, which would put
           a solid bar across the top of every card. */
        maskImage: FADE_ENDS,
        WebkitMaskImage: FADE_ENDS,
        // Grows up from the edge it rests on, so it reads as snow piling
        // rather than a shape fading in.
        transformOrigin: "bottom",
        transform: settled ? "scaleY(1)" : "scaleY(0.05)",
        opacity: settled ? 1 : 0,
      }}
    >
      <span
        className="block h-full w-full"
        style={{
          backgroundColor: color,
          maskImage: TILE_MASK,
          WebkitMaskImage: TILE_MASK,
          maskRepeat: "repeat-x",
          WebkitMaskRepeat: "repeat-x",
          /* Small enough that a 97px button gets more than two lumps,
             large enough that a 480px card does not read as serrated. */
          maskSize: `${size.tile}px ${size.h}px`,
          WebkitMaskSize: `${size.tile}px ${size.h}px`,
          maskPosition: "bottom left",
          WebkitMaskPosition: "bottom left",
        }}
      />
    </span>
  );
}
