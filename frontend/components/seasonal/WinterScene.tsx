"use client";

import { useSeasonalDecor } from "./useSeasonalDecor";

/**
 * A snowbound mountain line with a train crossing it, along the foot of
 * the landing page.
 *
 * This replaces the drifts that used to sit on the buttons and cards.
 * Those failed for a reason worth keeping in mind: they pretended to be
 * part of the interface, and a hard-edged silhouette pretending to be
 * snow on a real button reads as a mistake. A scene does not pretend. It
 * is openly a picture, in its own band, below everything -- so it can be
 * as stylised as it likes and still read as deliberate.
 *
 * ONE SVG, NOT TWO. The train could be a separate absolutely-positioned
 * element layered on top, and it would be marginally cheaper to animate.
 * It would also drift off the rails at every viewport width, because the
 * scene scales with the box and a DOM element beside it does not. Inside
 * the same viewBox, the train is in the scene's own coordinate space and
 * sits on the track at any size, for free.
 *
 * Colour comes from `--snow` at a handful of opacities rather than a
 * palette. That token is #ffffff on the dark theme and #a9bdd6 on the
 * light one, so the same markup gives pale hills on white paper and soft
 * grey-blue ones against near-black, with no theme branching here at
 * all. The train is the exception: it is the one thing meant to be
 * noticed, so it keeps its own red.
 */

/** Where the rails sit, in viewBox units. Everything stands on this. */
const TRACK = 196;

/** A pine. `s` scales it about its base, so trees shrink with distance. */
function Pine({ x, s = 1, o = 0.5 }: { x: number; s?: number; o?: number }) {
  return (
    <g
      transform={`translate(${x} ${TRACK}) scale(${s})`}
      fill="var(--snow)"
      opacity={o}
    >
      <rect x={-1.6} y={-6} width={3.2} height={6} />
      <path d="M0 -46 L13 -18 L-13 -18 Z" />
      <path d="M0 -58 L10 -32 L-10 -32 Z" />
      <path d="M0 -68 L7 -48 L-7 -48 Z" />
    </g>
  );
}

/** Trees, back to front: small and faint behind, large and solid in front. */
const FAR_PINES = [
  { x: 150, s: 0.3 }, { x: 236, s: 0.24 }, { x: 318, s: 0.34 },
  { x: 455, s: 0.26 }, { x: 560, s: 0.32 }, { x: 690, s: 0.22 },
  { x: 815, s: 0.3 }, { x: 930, s: 0.26 }, { x: 1075, s: 0.33 },
  { x: 1210, s: 0.25 }, { x: 1350, s: 0.3 }, { x: 1470, s: 0.26 },
];

const NEAR_PINES = [
  { x: 62, s: 0.62 }, { x: 108, s: 0.44 }, { x: 395, s: 0.5 },
  { x: 742, s: 0.58 }, { x: 790, s: 0.4 }, { x: 1148, s: 0.66 },
  { x: 1196, s: 0.46 }, { x: 1540, s: 0.54 },
];

/** Window panes along a carriage, as individual lights.
 *
 *  One long pale rectangle per carriage was the first attempt and it
 *  read as a glowing strip rather than as a train: the thing the eye
 *  uses to tell a carriage from a container is the repetition. */
function Windows({ w }: { w: number }) {
  const pad = 7;
  const span = w - pad * 2;
  const count = Math.max(3, Math.round(span / 15));
  const gap = 3;
  const pane = (span - gap * (count - 1)) / count;
  return (
    <g fill="#ffeccb" opacity={0.92}>
      {Array.from({ length: count }, (_, i) => (
        <rect
          key={i}
          x={pad + i * (pane + gap)}
          y={-25}
          width={pane}
          height={7}
          rx={1.6}
        />
      ))}
    </g>
  );
}

/** A wheel. Dark, because a pale one on a pale rail reads as a bubble
 *  hanging under the carriage rather than as something bearing weight. */
function Wheel({ cx }: { cx: number }) {
  return (
    <g>
      <circle cx={cx} cy={-3.4} r={3.4} fill="#23272e" />
      <circle cx={cx} cy={-3.4} r={1.2} fill="var(--snow)" opacity={0.45} />
    </g>
  );
}

/** One carriage. The locomotive is the same shape with a raked nose. */
function Carriage({ x, w = 74 }: { x: number; w?: number }) {
  return (
    <g transform={`translate(${x} 0)`}>
      <rect x={0} y={-30} width={w} height={24} rx={5} fill="#c8484c" />
      <Windows w={w} />
      <rect x={0} y={-12} width={w} height={3} fill="#9c3338" />
      <Wheel cx={13} />
      <Wheel cx={w - 13} />
    </g>
  );
}

export function WinterScene() {
  const show = useSeasonalDecor();
  if (!show) return null;

  return (
    <div
      aria-hidden="true"
      data-testid="winter-scene"
      /* Decoration, so it cannot be clicked and is not announced. Clipped
         because the train parks outside the frame between runs and must
         not widen the page -- a horizontal scrollbar on the landing page
         would be a far worse bug than no train. */
      className="pointer-events-none relative w-full overflow-hidden select-none"
      style={{ height: "clamp(118px, 13vw, 182px)" }}
    >
      <svg
        viewBox="0 0 1600 240"
        preserveAspectRatio="xMidYMax slice"
        className="h-full w-full"
      >
        {/* ---- the ranges, faintest first ----
            Depth comes from opacity alone, and the order matters: the
            tallest peak is also the furthest away, so it is the palest.
            Reversing that -- a big, solid mountain behind a faint small
            one -- is what made the first attempt read as grey slabs
            stacked on the page rather than as distance. */}
        <g fill="var(--snow)">
          <path
            opacity={0.085}
            d="M620 240 Q840 196 980 96 Q1070 32 1160 96 Q1330 214 1600 240 L1600 240 Z"
          />
          <path
            opacity={0.12}
            d="M150 240 Q330 190 470 120 Q560 74 650 124 Q800 206 980 240 Z"
          />
          <path
            opacity={0.16}
            d="M0 240 Q90 206 170 162 Q230 130 290 166 Q380 220 470 240 Z"
          />
        </g>

        {/* ---- snow lying on the two peaks ---- */}
        <g fill="var(--snow)">
          <path opacity={0.16} d="M1070 44 Q1104 60 1126 86 Q1098 78 1080 90 Q1062 70 1040 72 Z" />
          <path opacity={0.2} d="M604 86 Q630 100 648 122 Q626 114 610 124 Q596 104 578 108 Z" />
        </g>

        {FAR_PINES.map((p) => (
          <Pine key={`f${p.x}`} x={p.x} s={p.s} o={0.2} />
        ))}

        {/* ---- the ground the rails are laid on ---- */}
        <path
          fill="var(--snow)"
          opacity={0.13}
          d={`M0 ${TRACK} Q200 ${TRACK - 11} 400 ${TRACK - 3} Q620 ${TRACK + 6} 820 ${TRACK - 7} Q1040 ${TRACK - 15} 1240 ${TRACK - 4} Q1430 ${TRACK + 5} 1600 ${TRACK - 6} L1600 240 L0 240 Z`}
        />

        {/* ---- the rails: sleepers, then the rail itself ---- */}
        <line
          x1={0} y1={TRACK} x2={1600} y2={TRACK}
          stroke="var(--snow)" strokeOpacity={0.42}
          strokeWidth={3} strokeDasharray="7 11"
        />
        <line
          x1={0} y1={TRACK - 2.6} x2={1600} y2={TRACK - 2.6}
          stroke="var(--snow)" strokeOpacity={0.3} strokeWidth={1.4}
        />

        {NEAR_PINES.map((p) => (
          <Pine key={`n${p.x}`} x={p.x} s={p.s} o={0.42} />
        ))}

        {/* ---- the train ----
            Animated with a CSS transform on this <g>. Inside the SVG the
            translate is in viewBox units, so it crosses the same distance
            whatever the band is scaled to. motion-reduce parks it at the
            left, where it reads as a train waiting rather than a train
            that has been deleted. */}
        <g className="wc-train motion-reduce:animate-none">
          {/* Scaled about the track line, so the wheels stay on the rail. */}
          <g transform={`translate(0 ${TRACK}) scale(1.22)`}>
            <Carriage x={0} w={70} />
            <Carriage x={76} w={70} />
            <Carriage x={152} w={70} />
            {/* The locomotive, nose raked forward. */}
            <g transform="translate(228 0)">
              <path
                fill="#c8484c"
                d="M0 -30 L62 -30 Q92 -30 100 -16 L100 -10 Q100 -6 96 -6 L0 -6 Z"
              />
              <Windows w={64} />
              {/* The cab glass, raked to follow the nose. */}
              <path fill="#ffeccb" opacity={0.92} d="M66 -25 L82 -25 Q92 -25 95 -18 L66 -18 Z" />
              <rect x={0} y={-12} width={100} height={3} fill="#9c3338" />
              <Wheel cx={16} />
              <Wheel cx={76} />
              {/* The lamp. */}
              <circle cx={95} cy={-13} r={2.6} fill="#fff3d6" />
            </g>
          </g>
        </g>
      </svg>
    </div>
  );
}
