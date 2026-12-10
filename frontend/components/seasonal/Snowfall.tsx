"use client";

import { useEffect, useRef } from "react";

/**
 * Snow, on a single canvas.
 *
 * The obvious implementation is a few hundred absolutely-positioned divs
 * with CSS animations. It looks the same and costs far more: every flake is
 * a composited layer the browser tracks, and on a page that already draws an
 * architecture diagram it competes with the thing people came for. One
 * canvas is one element, one animation frame, and a loop that can simply be
 * stopped.
 *
 * Three rules this follows, in order of how much they matter:
 *
 *   1. It cannot touch anything. `pointer-events: none` and aria-hidden —
 *      decoration that intercepts a click on "Price it" is not decoration,
 *      it is a bug on the primary action.
 *   2. It stops when unwatched. A background tab running an animation frame
 *      loop forever is a laptop battery complaint nobody will trace back
 *      here.
 *   3. It yields to the reader. prefers-reduced-motion means no canvas at
 *      all, not a slower one.
 */

/** Flakes at 1280px wide, scaled by viewport and capped at both ends. */
const BASE_DENSITY = 70;
const MIN_FLAKES = 25;
const MAX_FLAKES = 140;

type Flake = {
  x: number;
  y: number;
  r: number;
  /** Fall speed, px/sec. */
  vy: number;
  /** Sideways drift, px/sec. */
  vx: number;
  /** Phase offset so flakes do not sway in unison. */
  phase: number;
  alpha: number;
};

export function Snowfall() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
    if (reduced.matches) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let flakes: Flake[] = [];
    let frame = 0;
    let width = 0;
    let height = 0;
    /* Timestamp of the previous frame. Movement is computed from elapsed
       time rather than per-frame constants so the snow falls at the same
       speed on a 60Hz panel and a 144Hz one. */
    let last = performance.now();

    /* Resolved from --snow rather than hardcoded. White flakes are right on
       the dark theme and invisible on the light one, where the paper is
       also #ffffff -- the decoration would simply not appear, which is a
       worse failure than not shipping it, because it looks like nothing is
       wrong. Read once and refreshed on theme change, not per frame:
       getComputedStyle forces style resolution and this runs 60 times a
       second. */
    let colour = "#ffffff";

    function readColour() {
      const value = getComputedStyle(document.documentElement)
        .getPropertyValue("--snow")
        .trim();
      if (value) colour = value;
    }

    function makeFlake(randomY: boolean): Flake {
      const r = 0.8 + Math.random() * 2.2;
      return {
        x: Math.random() * width,
        /* On the first fill, scatter down the whole height; afterwards a
           replacement enters just above the top edge. Starting them all at
           y=0 produces a visible horizontal band marching down the page. */
        y: randomY ? Math.random() * height : -10 - Math.random() * 40,
        r,
        /* Bigger flakes read as nearer, so they fall faster. */
        vy: 14 + r * 11 + Math.random() * 12,
        vx: (Math.random() - 0.5) * 14,
        phase: Math.random() * Math.PI * 2,
        alpha: 0.35 + Math.random() * 0.45,
      };
    }

    function resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = window.innerWidth;
      height = window.innerHeight;
      canvas!.width = Math.floor(width * dpr);
      canvas!.height = Math.floor(height * dpr);
      canvas!.style.width = `${width}px`;
      canvas!.style.height = `${height}px`;
      ctx!.setTransform(dpr, 0, 0, dpr, 0, 0);

      const target = Math.round(
        Math.min(
          MAX_FLAKES,
          Math.max(MIN_FLAKES, (width / 1280) * BASE_DENSITY),
        ),
      );
      /* Grow and shrink in place rather than rebuilding: a rebuild on every
         resize event makes the snow visibly restart while a window is being
         dragged. */
      while (flakes.length < target) flakes.push(makeFlake(true));
      flakes.length = Math.min(flakes.length, target);
    }

    function draw(now: number) {
      /* Clamped: returning to a backgrounded tab hands us a gap of minutes,
         and an unclamped delta teleports every flake off the bottom at once,
         emptying the screen. */
      const dt = Math.min((now - last) / 1000, 0.05);
      last = now;

      ctx!.clearRect(0, 0, width, height);
      ctx!.fillStyle = colour;

      for (const f of flakes) {
        f.y += f.vy * dt;
        /* The sway is the drift plus a slow sine, so flakes wander instead
           of falling on rails. */
        f.x += (f.vx + Math.sin(now / 1400 + f.phase) * 10) * dt;

        if (f.y - f.r > height) {
          Object.assign(f, makeFlake(false));
        } else if (f.x < -20) {
          f.x = width + 20;
        } else if (f.x > width + 20) {
          f.x = -20;
        }

        ctx!.globalAlpha = f.alpha;
        ctx!.beginPath();
        ctx!.arc(f.x, f.y, f.r, 0, Math.PI * 2);
        ctx!.fill();
      }

      ctx!.globalAlpha = 1;
      frame = requestAnimationFrame(draw);
    }

    function start() {
      if (frame) return;
      last = performance.now();
      frame = requestAnimationFrame(draw);
    }

    function stop() {
      if (!frame) return;
      cancelAnimationFrame(frame);
      frame = 0;
    }

    function onVisibility() {
      if (document.hidden) stop();
      else start();
    }

    /* If the reader turns reduced-motion on while the page is open, the snow
       has to stop then, not at the next navigation. */
    function onReducedChange(event: MediaQueryListEvent) {
      if (event.matches) {
        stop();
        ctx!.clearRect(0, 0, width, height);
      } else {
        start();
      }
    }

    /* The toggle stamps data-theme on <html> and swaps the dark/light
       classes, so watch both: a reader switching theme mid-snowfall would
       otherwise keep the old colour until navigation, which on the light
       theme means the snow vanishing. */
    const themeWatch = new MutationObserver(readColour);
    themeWatch.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme", "class"],
    });
    /* And the system-preference path, which changes no attribute at all. */
    const scheme = window.matchMedia("(prefers-color-scheme: dark)");
    scheme.addEventListener("change", readColour);

    readColour();
    resize();
    start();
    window.addEventListener("resize", resize);
    document.addEventListener("visibilitychange", onVisibility);
    reduced.addEventListener("change", onReducedChange);

    return () => {
      stop();
      themeWatch.disconnect();
      scheme.removeEventListener("change", readColour);
      window.removeEventListener("resize", resize);
      document.removeEventListener("visibilitychange", onVisibility);
      reduced.removeEventListener("change", onReducedChange);
      flakes = [];
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      data-testid="snowfall"
      /* z-10 keeps it under the header (z-30) and the mobile nav scrim
         (z-20): snow over an open menu would look like a rendering fault. */
      className="pointer-events-none fixed inset-0 z-10 select-none"
    />
  );
}
