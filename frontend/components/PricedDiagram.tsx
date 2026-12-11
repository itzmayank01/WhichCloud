"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Icon } from "@iconify/react";
import { ServiceIcon } from "@/components/ServiceIcon";
import { money, sharePct, type Node as ApiNode, type Option } from "@/lib/api";
import { serviceName } from "@/lib/services";
import { HoverBoard } from "@/components/HoverBoard";

const useIsomorphicLayoutEffect =
  typeof window !== "undefined" ? useLayoutEffect : useEffect;

/**
 * The priced architecture, drawn on the same fixed canvas as the showcase.
 *
 * Same visual system — absolute boxes over an SVG arrow layer, elbow routing,
 * tier groups, a cloud boundary — but every box carries what that service
 * actually costs, and the layout adapts to whichever services a provider
 * publishes a price for.
 *
 * A provider that prices fewer services gets a sparser diagram. That is the
 * honest rendering: GCP's gaps are visible as gaps rather than smoothed over.
 */

const W = 1180;
const MIN_SCALE = 0.62;
/** Height of the main flow (users -> edge -> app -> data -> ops). */
const H_CORE = 560;
const BOX_W = 168;
const BOX_H = 104;

/* Everything the bill carries that is not on the main request path -- NAT,
   DNS, keys, secrets, backups, tracing, audit. These used to be filtered out
   of the drawing entirely, so the boxes summed to roughly half the bill and
   every percentage was a share of the wrong total. They sit in their own band
   inside the cloud boundary, smaller, ordered by what they cost. */
const BAND_X = 222;
const BAND_W = W - BAND_X - 24;
const CHIP_W = 178;
const CHIP_H = 70;
const CHIP_GAP = 10;
const PER_ROW = Math.floor((BAND_W + CHIP_GAP) / (CHIP_W + CHIP_GAP));

/** Where each service role sits. Fixed, so a cloud with fewer services
    produces a sparser diagram rather than a re-flowed one. */
const SLOT: Record<string, { x: number; y: number }> = {
  client: { x: 10, y: 228 },
  network: { x: 226, y: 118 },
  loadbalancer: { x: 226, y: 300 },
  compute: { x: 470, y: 210 },
  cache: { x: 716, y: 80 },
  database: { x: 716, y: 228 },
  storage: { x: 716, y: 376 },
  monitoring: { x: 962, y: 228 },
};

const GROUPS = [
  { kinds: ["network", "loadbalancer"], x: 208, y: 84, w: 204, h: 340, label: "Edge" },
  { kinds: ["compute"], x: 452, y: 176, w: 204, h: 172, label: "Application tier" },
  { kinds: ["cache", "database", "storage"], x: 698, y: 46, w: 204, h: 490, label: "Data tier" },
  { kinds: ["monitoring"], x: 944, y: 194, w: 204, h: 172, label: "Operations" },
];

const FLOW: [string, string][] = [
  ["client", "network"],
  ["client", "loadbalancer"],
  ["network", "compute"],
  ["loadbalancer", "compute"],
  ["compute", "cache"],
  ["compute", "database"],
  ["compute", "storage"],
  ["compute", "monitoring"],
];

const CHROME: Record<string, { label: string; logo: string; border: string }> = {
  aws: { label: "AWS Cloud", logo: "logos:aws", border: "#232F3E" },
  azure: { label: "Microsoft Azure", logo: "logos:microsoft-azure", border: "#0078D4" },
  gcp: { label: "Google Cloud", logo: "logos:google-cloud", border: "#1A73E8" },
};

function elbow(a: { x: number; y: number }, b: { x: number; y: number }): string {
  const ax = a.x + BOX_W;
  const ay = a.y + BOX_H / 2;
  const bx = b.x;
  const by = b.y + BOX_H / 2;
  if (Math.abs(ay - by) < 4) return `M${ax} ${ay} H${bx - 9}`;
  const mid = ax + (bx - ax) / 2;
  return `M${ax} ${ay} H${mid} V${by} H${bx - 9}`;
}

export function PricedDiagram({
  option,
  provider,
}: {
  option: Option;
  provider: string;
}) {
  const [hovered, setHovered] = useState<string | null>(null);
  const chrome = CHROME[provider] ?? CHROME.aws;

  /* The layout is authored on a fixed canvas so arrows can be routed to exact
     coordinates. Rather than make the reader scroll it sideways, measure the
     available width and scale the whole thing down to fit — the diagram stays
     one piece and the geometry stays exact. */
  const shell = useRef<HTMLDivElement>(null);
  const [scale, setScale] = useState(1);

  const lastWidth = useRef(-1);

  /* Measuring in useEffect runs *after* the browser has painted, so the first
     frame of any mount shows the canvas at its authored size before it snaps
     down — a visible jolt, and a layout jump too, since the sizer's height
     follows the scale. useLayoutEffect measures before that paint. It has no
     server equivalent, hence the module-level guard above. */
  useIsomorphicLayoutEffect(() => {
    const el = shell.current;
    if (!el) return;

    /* Only width matters, and only width may be reacted to. Scaling changes
       this element's own height, so responding to height would feed straight
       back into the observer — a loop the browser resolves by dropping
       notifications, which silently freezes the diagram at its first size.
       Gating on width keeps the observer stable. */
    const fit = () => {
      const style = getComputedStyle(el);
      const pad =
        parseFloat(style.paddingLeft || "0") + parseFloat(style.paddingRight || "0");
      const available = el.clientWidth - pad;
      /* Below sm the canvas is display:none and the list below stands in
         for it, so there is nothing to measure. Without this the scale went
         negative and the sizer collapsed. */
      if (available <= 0) return;
      if (available === lastWidth.current) return;
      lastWidth.current = available;

      // Never shrink past the point where the labels stop being readable —
      // below that a scrollbar is the honest answer, since an illegible
      // diagram that happens to fit is worse than one you have to pan.
      //
      // Below `sm` the floor is dropped so the whole drawing fits: on a phone
      // the pane is ~293px against a 1180px canvas, and holding the floor
      // showed about a third of the diagram, which pans into blank gaps and
      // reads as an empty panel. Same reasoning as ShowcaseDiagram.
      const floor = window.innerWidth < 640 ? available / W : MIN_SCALE;
      setScale(Math.max(floor, Math.min(1, available / W)));
    };

    fit();

    // Window resize is the fallback: ResizeObserver is the precise signal,
    // but it is not delivered in every environment, and a diagram that never
    // re-fits is worse than one that re-fits a little coarsely.
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    window.addEventListener("resize", fit);
    return () => {
      ro.disconnect();
      window.removeEventListener("resize", fit);
    };
  }, []);

  // The component is deliberately not remounted when the provider changes,
  // so the hover has to be cleared by hand -- otherwise a box that was lit
  // under the cursor stays lit for a service that is no longer on screen.
  useEffect(() => setHovered(null), [provider]);

  /* A CDN occupies the edge slot: it is what the users reach first. Plain
     data transfer ("network") only takes that slot when there is no CDN. */
  const roleOf = (kind: string) => (kind === "cdn" ? "network" : kind);
  const all = option?.topology?.nodes ?? [];
  const taken = new Set<string>();
  const nodes: (ApiNode & { role: string })[] = [];
  const extras: ApiNode[] = [];
  for (const n of [...all].sort((a, b) => (a.kind === "cdn" ? -1 : b.kind === "cdn" ? 1 : 0))) {
    const role = roleOf(n.kind);
    if (SLOT[role] && !taken.has(role)) {
      taken.add(role);
      nodes.push({ ...n, role });
    } else {
      extras.push(n);
    }
  }
  extras.sort((a, b) => b.monthly_usd - a.monthly_usd);
  const present = taken;
  /* Shares are of the whole bill, not of whatever happened to be drawn. */
  const total = all.reduce((s, n) => s + (n.monthly_usd || 0), 0);

  const bandRows = Math.ceil(extras.length / PER_ROW);
  const bandTop = H_CORE + 6;
  const H = extras.length ? bandTop + 34 + bandRows * (CHIP_H + CHIP_GAP) + 10 : H_CORE;

  const groups = GROUPS.filter((g) => g.kinds.some((k) => present.has(k)));
  const flows = FLOW.filter(([a, b]) => present.has(a) && present.has(b));

  /* The diagram already knew which box was under the cursor and did nothing
     with it beyond lighting the arrows. HoverBoard was written for exactly
     this and had never been put on the page: it answers the next question --
     what is this costing me, what share of the bill is it, did an
     optimization touch it -- without navigating away from the shape being
     read. It occupies fixed space so the diagram never reflows underneath
     the cursor. */
  const active = all.find((n) => n.id === hovered) ?? null;

  return (
    <div className="flex flex-col gap-3">
    {/* A phone gets the same figures as a list, not the drawing shrunk.
        The canvas is 1180px wide and the pane on a 390px phone is ~342px:
        fitting it whole put 13px labels at under 4px, so the section that
        exists to show what each service costs showed a grey smudge, and
        "hover any service" is not an instruction a touchscreen can follow.
        Panning instead is no better -- the canvas has deliberate empty
        space, so a third of it at a time reads as an empty panel. */}
    <div className="sm:hidden">
      <PricedList
        chrome={chrome}
        groups={groups}
        nodes={nodes}
        extras={extras}
        provider={provider}
        total={total}
      />
    </div>
    <div ref={shell} className="hidden rounded-xl border border-line bg-surface p-4 sm:block">
      <div style={{ overflowX: "auto", overflowY: "hidden" }}>
      {/* A CSS transform does not change an element's layout box: the canvas
          below still occupies its authored width whatever it is scaled to,
          which would leave a scrollbar permanently on. This sizer carries the
          *scaled* dimensions so the layout agrees with what is drawn, and the
          scrollbar appears only when the floor really has been hit. */}
      <div style={{ width: W * scale, height: H * scale }}>
      <div
        className="relative origin-top-left"
        style={{ width: W, height: H, transform: `scale(${scale})` }}
      >
        <div
          className="absolute rounded-lg border bg-surface/40"
          style={{
            left: 198,
            top: 20,
            width: W - 210,
            height: H - 36,
            borderColor: chrome.border,
          }}
        />
        <span
          className="absolute flex items-center gap-2 rounded-md border border-line bg-surface px-2.5 py-1.5 shadow-xs"
          style={{ left: 210, top: 6 }}
        >
          <Icon icon={chrome.logo} width={20} height={20} aria-hidden />
          <span className="text-[14px] font-semibold text-ink-2">{chrome.label}</span>
        </span>

        {groups.map((g) => (
          <div key={g.label}>
            <div
              className="absolute rounded-lg border border-dashed border-line-strong/60"
              style={{ left: g.x, top: g.y, width: g.w, height: g.h }}
            />
            <span
              className="absolute whitespace-nowrap rounded bg-surface px-2 text-[13.5px] font-semibold text-ink-2"
              style={{ left: g.x + 12, top: g.y - 10 }}
            >
              {g.label}
            </span>
          </div>
        ))}

        <svg
          className="absolute inset-0"
          width={W}
          height={H}
          viewBox={`0 0 ${W} ${H}`}
          fill="none"
          aria-hidden
        >
          <defs>
            <marker
              id={`priced-head-${provider}`}
              viewBox="0 0 10 10"
              refX="9"
              refY="5"
              markerWidth="8"
              markerHeight="8"
              orient="auto-start-reverse"
              markerUnits="userSpaceOnUse"
            >
              <path d="M1.5 1.5 L9 5 L1.5 8.5 Z" fill="currentColor" className="text-ink-3" />
            </marker>
          </defs>
          {flows.map(([a, b]) => {
            const lit =
              hovered === nodes.find((n) => n.role === a)?.id ||
              hovered === nodes.find((n) => n.role === b)?.id;
            return (
              <path
                key={`${a}-${b}`}
                d={elbow(SLOT[a], SLOT[b])}
                stroke={lit ? "var(--ink)" : "var(--color-ink-3)"}
                strokeWidth={lit ? 2 : 1.4}
                markerEnd={`url(#priced-head-${provider})`}
                className="transition-all duration-200"
              />
            );
          })}
        </svg>

        {nodes.map((n) => {
          const slot = SLOT[n.role];
          const active = hovered === n.id;
          return (
            <div
              key={n.id}
              onMouseEnter={() => setHovered(n.id)}
              onMouseLeave={() => setHovered(null)}
              onFocus={() => setHovered(n.id)}
              onBlur={() => setHovered(null)}
              tabIndex={0}
              className={`absolute flex flex-col items-center justify-center rounded-lg border bg-surface px-2 text-center outline-none transition-all duration-200 ${
                active
                  ? "-translate-y-0.5 border-line-strong elev-3"
                  : "border-line elev-1 hover:border-line-strong"
              }`}
              style={{ left: slot.x, top: slot.y, width: BOX_W, height: BOX_H }}
            >
              <ServiceIcon
                provider={provider}
                kind={n.kind}
                size={30}
                faded={!n.priced}
              />
              <div className="mt-1 text-[13px] font-semibold leading-tight text-ink">
                {serviceName(provider, n.kind, n.label)}
              </div>
              {n.kind === "client" ? (
                <div className="mt-0.5 text-[12px] text-ink-3">web and mobile</div>
              ) : n.priced ? (
                <div className="mt-1 flex items-baseline gap-1.5">
                  <span className="tnum font-mono text-[15px] font-semibold text-ink">
                    {money(n.monthly_usd)}
                  </span>
                  <span className="tnum font-mono text-[12px] text-ink-3">
                    {sharePct(total > 0 ? n.monthly_usd / total : 0)}
                  </span>
                </div>
              ) : (
                <div className="mt-1 font-mono text-[12px] text-caution">not priced</div>
              )}

            </div>
          );
        })}

        {extras.length > 0 && (
          <>
            <div
              className="absolute rounded-lg border border-dashed border-line-strong/60"
              style={{ left: BAND_X - 14, top: bandTop + 10, width: BAND_W + 28, height: H - bandTop - 30 }}
            />
            <span
              className="absolute whitespace-nowrap rounded bg-surface px-2 text-[13.5px] font-semibold text-ink-2"
              style={{ left: BAND_X - 2, top: bandTop }}
            >
              Supporting services
            </span>
            {extras.map((n, i) => {
              const lit = hovered === n.id;
              return (
                <div
                  key={n.id}
                  onMouseEnter={() => setHovered(n.id)}
                  onMouseLeave={() => setHovered(null)}
                  onFocus={() => setHovered(n.id)}
                  onBlur={() => setHovered(null)}
                  tabIndex={0}
                  className={`absolute flex items-center gap-2 rounded-lg border bg-surface px-2 outline-none transition-all duration-200 ${
                    lit ? "-translate-y-0.5 border-line-strong elev-3" : "border-line elev-1 hover:border-line-strong"
                  }`}
                  style={{
                    left: BAND_X + (i % PER_ROW) * (CHIP_W + CHIP_GAP),
                    top: bandTop + 30 + Math.floor(i / PER_ROW) * (CHIP_H + CHIP_GAP),
                    width: CHIP_W,
                    height: CHIP_H,
                  }}
                >
                  <span className="shrink-0">
                    <ServiceIcon provider={provider} kind={n.kind} size={24} faded={!n.priced} />
                  </span>
                  <span className="min-w-0">
                    <span className="block truncate text-[12px] font-semibold leading-tight text-ink" title={n.label}>
                      {serviceName(provider, n.kind, n.label)}
                    </span>
                    {n.priced ? (
                      <span className="mt-0.5 flex items-baseline gap-1">
                        <span className="tnum font-mono text-[13px] font-semibold text-ink">{money(n.monthly_usd)}</span>
                        <span className="tnum font-mono text-[11px] text-ink-3">
                          {sharePct(total > 0 ? n.monthly_usd / total : 0)}
                        </span>
                      </span>
                    ) : (
                      <span className="mt-0.5 block font-mono text-[11px] text-caution">not priced</span>
                    )}
                  </span>
                </div>
              );
            })}
          </>
        )}
      </div>
      </div>
      </div>
    </div>

      {/* "Hover any service" is not an instruction a touchscreen can
          follow, and the list above already carries every figure the board
          would have revealed. */}
      <div className="hidden sm:block">
        <HoverBoard node={active} provider={provider} total={total} />
      </div>
    </div>
  );
}

/**
 * The priced architecture as a list, for viewports too narrow to draw it on.
 *
 * Same nodes, same order, same shares -- read off the same props the canvas
 * uses, so the two cannot drift. The tier labels carry the structure the
 * arrows carry on the drawing: a reader still sees that the database sits
 * in the data tier and the load balancer at the edge, which is most of what
 * the picture was saying.
 */
function PricedList({
  chrome,
  groups,
  nodes,
  extras,
  provider,
  total,
}: {
  chrome: { label: string; logo: string; border: string };
  groups: { kinds: string[]; label: string }[];
  nodes: (ApiNode & { role: string })[];
  extras: ApiNode[];
  provider: string;
  total: number;
}) {
  const row = (n: ApiNode, key: string) => (
    <div
      key={key}
      className="flex items-center gap-2.5 border-b border-line py-2.5 last:border-0"
    >
      <ServiceIcon provider={provider} kind={n.kind} size={22} faded={!n.priced} />
      <span className="min-w-0 flex-1 truncate text-[13.5px] font-medium text-ink">
        {serviceName(provider, n.kind, n.label)}
      </span>
      {n.priced ? (
        <>
          <span className="tnum shrink-0 font-mono text-[13.5px] font-semibold text-ink">
            {money(n.monthly_usd)}
          </span>
          <span className="tnum w-10 shrink-0 text-right font-mono text-[11.5px] text-ink-3">
            {sharePct(total > 0 ? n.monthly_usd / total : 0)}
          </span>
        </>
      ) : (
        <span className="shrink-0 font-mono text-[11.5px] text-caution">
          not priced
        </span>
      )}
    </div>
  );

  return (
    <div className="rounded-xl border border-line bg-surface p-4">
      <div className="flex items-center gap-2 border-b border-line pb-3">
        <Icon icon={chrome.logo} width={18} height={18} aria-hidden />
        <span className="text-[13.5px] font-semibold text-ink-2">
          {chrome.label}
        </span>
      </div>

      {groups.map((g) => {
        const inTier = nodes.filter((n) => g.kinds.includes(n.role));
        if (!inTier.length) return null;
        return (
          <div key={g.label} className="mt-3">
            <div className="font-mono text-[11px] uppercase tracking-[0.1em] text-ink-3">
              {g.label}
            </div>
            <div className="mt-0.5">
              {inTier.map((n) => row(n, n.id))}
            </div>
          </div>
        );
      })}

      {extras.length > 0 && (
        <div className="mt-3">
          <div className="font-mono text-[11px] uppercase tracking-[0.1em] text-ink-3">
            Supporting services
          </div>
          <div className="mt-0.5">{extras.map((n) => row(n, n.id))}</div>
        </div>
      )}
    </div>
  );
}
