"use client";

import { useState } from "react";
import Link from "next/link";
import {
  money,
  type ArchetypeChoice,
  type UpgradePrompt,
  type CloudId,
  type LineItem,
  type Node,
  type Option,
  type Recommendation,
} from "@/lib/api";
import { PROVIDER_SERVICES } from "@/lib/providerServices";
import { Notices } from "@/components/workspace/Notices";

/**
 * The rail beside the canvas: what was asked, what it costs, and why.
 *
 * Everything here is what the diagram cannot say for itself. It is one
 * scrolling column rather than a page, so the canvas keeps the viewport and
 * the numbers stay reachable without moving it.
 */

type Bucket = { key: string; label: string; value: number };

const BUCKETS: { key: string; label: string; kinds: string[] }[] = [
  // Lambda and API Gateway are compute (they run the app); DynamoDB is the
  // database. Bucketing them here rather than into "Other" is what keeps a
  // serverless bill's largest lines from hiding behind a label that says
  // nothing about what is being paid for.
  {
    key: "compute",
    label: "Compute",
    kinds: ["compute", "compute_fargate", "cache", "lambda", "apigateway"],
  },
  // Timestream is a purpose-built database, not "Other" -- on an IoT bill it
  // is one of the largest lines and belongs where the reader looks for the
  // store.
  { key: "database", label: "Database", kinds: ["database", "database_replica", "dynamodb", "timestream"] },
  { key: "storage", label: "Storage", kinds: ["storage", "backup"] },
  {
    key: "network",
    label: "Networking",
    kinds: ["network", "loadbalancer", "nat", "dns", "tls", "flowlogs"],
  },
  {
    key: "security",
    label: "Security & ops",
    kinds: ["waf", "audit", "kms", "secrets", "auth", "threat", "posture", "monitoring", "tracing"],
  },
  /* Named rather than left to the catch-all. On the top tier a warehouse is
     routinely the single largest line on the bill -- reporting it as "Other"
     put $631/mo, more than the database, behind a label that says nothing
     about what is being paid for. */
  {
    key: "ai",
    label: "AI / ML",
    kinds: ["rekognition", "comprehend"],
  },
  // The event pipeline's front door: device connectivity and the stream that
  // carries events in. Distinct from the analytics that query them.
  {
    key: "ingest",
    label: "Ingest / streaming",
    kinds: ["iot", "streaming", "kafka", "firehose"],
  },
  {
    key: "analytics",
    label: "Analytics & search",
    kinds: ["warehouse", "search", "athena", "glue"],
  },
  {
    key: "messaging",
    label: "Messaging",
    kinds: ["email", "queue", "notification"],
  },
  { key: "other", label: "Other", kinds: [] },
];

/** The dataviz skill's validated categorical palette (light mode), in its
 *  documented slot order. Validated with the skill's own checker against the
 *  adjacent pairlist, which is the one a stacked bar and its legend use.
 *  Three of these sit under 3:1 contrast on this surface, so the relief rule
 *  applies -- the legend below states every value directly rather than
 *  leaving the colour to carry it. */
/* One desaturated ramp off the accent navy, not the default chart set.
 *
 * Blue/orange/green/yellow/pink says "chart" and drags four unrelated hues
 * into an interface that has to host three provider brand palettes without
 * fighting them. A single ramp keeps the chrome neutral and still separates
 * the categories, which is the only job the colour has here.
 *
 * The amber is LAST and belongs to the LARGEST category, so the eye lands on
 * whatever is actually driving the bill rather than on whichever slice
 * happened to be first. */
const RAMP = ["#1b3a6b", "#3e6491", "#6c8fb5", "#9cb6d2", "#c7d6e5"];
const LARGEST = "#b4530a";

function bucketize(nodes: Node[]): Bucket[] {
  const totals = new Map<string, number>();
  for (const node of nodes) {
    if (!node.priced || node.kind === "client") continue;
    const bucket =
      BUCKETS.find((b) => b.kinds.includes(node.kind)) ?? BUCKETS[BUCKETS.length - 1];
    totals.set(bucket.key, (totals.get(bucket.key) ?? 0) + node.monthly_usd);
  }
  return BUCKETS.map((b) => ({ key: b.key, label: b.label, value: totals.get(b.key) ?? 0 }))
    .filter((b) => b.value > 0)
    .sort((a, b) => b.value - a.value);
}

function Section({
  title,
  children,
  defaultOpen = true,
}: {
  title: string;
  children: React.ReactNode;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="border-b border-line">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between px-4 py-3 text-left transition-colors hover:bg-sunk"
      >
        {/* Sentence case, sans, in ink. The mono-uppercase-tracked eyebrow
            is the single most recognisable tell of a generated interface, and
            five of them stacked down one panel read as decoration rather than
            structure. */}
        <span className="text-[15px] font-semibold text-ink">{title}</span>
        <svg
          viewBox="0 0 20 20"
          className={`h-3.5 w-3.5 text-ink-3 transition-transform ${open ? "" : "-rotate-90"}`}
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden
        >
          <path d="M5 8l5 5 5-5" />
        </svg>
      </button>
      {open && <div className="px-4 pb-4">{children}</div>}
    </div>
  );
}

/** 1_200_000 -> "1.2M". A quantity column has to stay narrow enough that the
 *  figures beside it still line up. */
function compact(n: number): string {
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)}B`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e4) return `${(n / 1e3).toFixed(0)}k`;
  return n % 1 === 0 ? n.toLocaleString() : n.toFixed(1);
}

/** Line items gathered under the diagram node they pay for, biggest first.
 *
 *  The backend tags each line with the node KIND it belongs to, so this is a
 *  grouping rather than a guess: "Cloud SQL" gathers its instance, standby and
 *  storage rows instead of scattering them as three siblings sorted by price.
 *  The provider's own product name comes from the same catalog the diagram
 *  uses, which is why the sheet and the picture agree on what a thing is
 *  called. */
function groupedItems(option: Option, cloud: CloudId) {
  const by = new Map<string, LineItem[]>();
  for (const item of option.items) {
    const key = item.group || item.label;
    by.set(key, [...(by.get(key) ?? []), item]);
  }
  return [...by.entries()]
    .map(([key, items]) => ({
      key,
      label:
        PROVIDER_SERVICES[cloud]?.[key]?.name ??
        (items[0].group_label || items[0].label),
      sku: items.length === 1 ? items[0].sku : items[0].sku.split(":")[0],
      total: items.reduce((sum, i) => sum + i.monthly_usd, 0),
      items,
    }))
    .sort((a, b) => b.total - a.total);
}

/**
 * A refusal, given a shape instead of a wall.
 *
 * The engine's refusals are deliberately detailed -- they name the gate, the
 * evidence behind it, and why withholding beats guessing -- and the panel
 * printed all of it as one tinted paragraph. The result was five lines of
 * orange that became the loudest object on the screen, louder than the
 * primary action, while the sentence a reader actually needs ("this shape
 * isn't supported yet") was buried mid-paragraph next to "confidence 1.00,
 * 0 supporting span(s)".
 *
 * Nothing is dropped. The same three facts are ranked: what happened, why,
 * and the machine evidence last and quietest.
 */
/** A list a person would read out: "a, b, and c". */
function serial(items: string[]): string {
  if (items.length < 2) return items[0] ?? "";
  if (items.length === 2) return `${items[0]} and ${items[1]}`;
  return `${items.slice(0, -1).join(", ")}, and ${items[items.length - 1]}`;
}

function splitRefusal(raw: string) {
  const parenAt = raw.indexOf(" (");
  const head = parenAt > -1 ? raw.slice(0, parenAt) : raw;
  const detail =
    parenAt > -1 ? raw.slice(parenAt + 2).replace(/\)\s*$/, "").trim() : "";
  const found = head.match(/confidence [\d.]+, \d+ supporting span\(s\)/);
  const lead = (
    found
      ? head.replace(/:?\s*confidence [\d.]+, \d+ supporting span\(s\)\.?/, "")
      : head
  )
    .replace(/[:\s]+$/, "")
    .trim();
  return { lead, detail, evidence: found ? found[0] : "" };
}

function PanelError({
  text,
  choices,
  onPick,
  busy,
  upgrade,
}: {
  text: string;
  /* The shapes the service offered, when it refused a description covering
     several workloads. Its last sentence is "or tell us which to cost
     first", and these are what makes that a thing the reader can do. */
  choices?: ArchetypeChoice[];
  onPick?: (id: string) => void;
  busy?: boolean;
  /* Set only when the service refused on a PLAN LIMIT rather than on the
     description. A different kind of "no": the workload is fine, the
     account is out of allowance -- so it gets a way forward instead of a
     re-word-your-prompt message it cannot act on. */
  upgrade?: UpgradePrompt | null;
}) {
  const { lead, detail, evidence } = splitRefusal(text);
  const offer = onPick ? (choices ?? []) : [];
  return (
    <div
      role="status"
      className="mt-2.5 rounded-lg border border-caution/30 bg-caution-wash px-3 py-2.5"
    >
      <div className="flex gap-2">
        <svg
          viewBox="0 0 24 24"
          className="mt-[1px] h-3.5 w-3.5 shrink-0 text-caution"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.9"
          strokeLinecap="round"
          aria-hidden
        >
          <circle cx="12" cy="12" r="9" />
          <path d="M12 7.5v5M12 16h.01" />
        </svg>
        <p className="text-[12.5px] font-medium leading-snug text-caution">
          {lead}
        </p>
      </div>
      {detail && (
        <p className="mt-1.5 pl-[22px] text-[12px] leading-relaxed text-ink-2">
          {detail}
        </p>
      )}
      {evidence && (
        <p className="mt-1.5 pl-[22px] font-mono text-[11px] text-ink-3">
          {evidence}
        </p>
      )}
      {upgrade && (
        <div className="mt-2.5 pl-[22px]">
          <Link
            href={upgrade.upgrade_url}
            className="inline-flex items-center gap-1.5 rounded-lg bg-accent px-2.5 py-1.5 text-[11.5px] font-semibold text-canvas transition-opacity hover:opacity-90"
          >
            Upgrade to {upgrade.plan_name}
          </Link>
          <p className="mt-1.5 text-[11px] text-ink-3">
            Your allowance resets at the start of next month.
          </p>
        </div>
      )}
      {offer.length > 0 && (
        <div className="mt-2.5 pl-[22px]">
          <p className="text-[11.5px] font-medium text-ink-2">Cost which first?</p>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {offer.map((c) => (
              <button
                key={c.id}
                type="button"
                disabled={busy}
                onClick={() => onPick?.(c.id)}
                className="rounded-md border border-line bg-surface px-2 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:bg-sunk disabled:opacity-50"
              >
                {c.label}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function CostRail({
  description,
  setDescription,
  onAsk,
  onUseExample,
  busy,
  error,
  choices,
  onPickShape,
  upgrade,
  result,
  option,
  because,
  cloud = "aws",
  highlightGroup = null,
  onHoverGroup,
  onSelectGroup,
  onSelectOption,
}: {
  description: string;
  setDescription: (value: string) => void;
  onAsk: () => void;
  onUseExample: () => void;
  busy: boolean;
  error: string | null;
  /* Set only when the refusal above came with a choice attached. */
  choices?: ArchetypeChoice[];
  onPickShape?: (id: string) => void;
  upgrade?: UpgradePrompt | null;
  result: Recommendation | null;
  option: Option | null;
  because: string | null;
  cloud?: CloudId;
  /** Node <-> cost are the same object. The sheet reports which resource the
   *  reader is pointing at so the diagram can answer, and highlights whichever
   *  the diagram reports back. */
  highlightGroup?: string | null;
  onHoverGroup?: (group: string | null) => void;
  onSelectGroup?: (group: string) => void;
  /** Switch tiers. The rail names the cheapest shape that meets the brief
   *  when the shown one does not, and naming it without being able to go
   *  there leaves the reader to hunt for the tab. */
  onSelectOption?: (label: string) => void;
}) {
  const [active, setActive] = useState<string | null>(null);
  /* Whether the brief is open for editing. Not derived from `option`, because
     it has to survive an answer arriving: someone who opens the form to change
     their description should not have it shut under them the moment a slow
     request from BEFORE they opened it comes back. */
  const [editing, setEditing] = useState(false);
  const buckets = option ? bucketize(option.topology.nodes) : [];
  const total = buckets.reduce((sum, b) => sum + b.value, 0);
  // What the compliant alternative actually costs. Naming it without its
  // price asks the reader to click to find out whether they can afford it.
  // On-demand first, matching the tier tabs. Quoting the committed price
  // here put $387.12 in the rail against $447.13 on the tab for the same
  // option -- two numbers for one thing, and the reader has no way to know
  // which one they would pay.
  const compliantOption = result?.options.find(
    (o) => o.label === result.cheapest_compliant,
  );
  const cheapestCompliantCost =
    compliantOption?.ondemand_monthly_usd ?? compliantOption?.monthly_usd ?? null;
  // buckets arrive largest-first, so index 0 is the one to flag.
  const colorFor = (key: string) => {
    const i = buckets.findIndex((b) => b.key === key);
    if (i === 0) return LARGEST;
    return RAMP[i] ?? RAMP[RAMP.length - 1];
  };

  return (
    <aside className="flex w-full shrink-0 flex-col overflow-y-auto border-line bg-surface lg:h-full lg:w-[380px] lg:border-r">
      {/* ── describe ──
          Collapses once there is an answer. A five-row textarea holding text
          the reader wrote themselves was the first third of the panel,
          permanently, and it pushed the price -- the thing they came back for
          -- below the fold on a phone. Answered, the brief becomes one line
          they can reopen; unanswered, the form is the whole point and opens
          on its own. */}
      {option && !editing ? (
        <div className="flex items-start gap-2 border-b border-line px-4 py-3">
          <p className="min-w-0 flex-1 truncate text-[13px] text-ink-2" title={description}>
            {description.trim() || "No description"}
          </p>
          <button
            type="button"
            onClick={() => setEditing(true)}
            className="shrink-0 rounded-md border border-line px-2 py-0.5 text-[12px] font-medium text-ink-2 transition-colors hover:bg-sunk"
          >
            Edit
          </button>
        </div>
      ) : (
        <div className="border-b border-line p-4">
          <label
            htmlFor="workspace-description"
            className="text-[15px] font-semibold text-ink"
          >
            Describe your app
          </label>
          <textarea
            id="workspace-description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            rows={5}
            placeholder="What the system is for, how many people use it, what happens if it stops, and what you can spend."
            className="mt-2 w-full resize-y rounded-lg border border-line bg-canvas p-3 text-[13.5px] leading-relaxed text-ink outline-none transition-colors placeholder:text-ink-3 focus:border-accent"
          />
          <div className="mt-2.5 flex items-center gap-2">
            <button
              onClick={() => {
                setEditing(false);
                onAsk();
              }}
              disabled={busy}
              className="flex-1 rounded-lg bg-accent px-4 py-2 text-[13.5px] font-medium text-canvas transition-opacity hover:opacity-90 disabled:opacity-40"
            >
              {busy ? "Working…" : "Price it"}
            </button>
            {!description.trim() && (
              <button
                onClick={onUseExample}
                className="shrink-0 rounded-lg border border-line px-3 py-2 text-[12.5px] text-ink-2 transition-colors hover:bg-sunk"
              >
                Example
              </button>
            )}
            {/* Only once there is something to go back TO. Offering "cancel"
              before a first answer exists would close the form and leave an
              empty panel. */}
            {option && (
              <button
                onClick={() => setEditing(false)}
                className="shrink-0 rounded-lg border border-line px-3 py-2 text-[12.5px] text-ink-2 transition-colors hover:bg-sunk"
              >
                Cancel
              </button>
            )}
          </div>
          {error && (
            <PanelError
              text={error}
              choices={choices}
              onPick={onPickShape}
              busy={busy}
              upgrade={upgrade}
            />
          )}
        </div>
      )}

      {!option ? null : (
        <>
          {/* ── a figure we could not use ──
              This was a line inside the collapsed "What was assumed"
              accordion at the foot of the panel, in 12px grey. The case it
              exists for is a budget the description states in a currency
              this tool does not price in: the figure cannot be converted,
              so it is dropped, and the reader is shown three prices that
              were never checked against the limit they typed. Folding that
              away under a heading about assumptions, below the prices it
              qualifies, told them nothing. It sits against the price now. */}
          {result?.clarifying_question && (
            <div className="border-b border-line bg-flag/[0.07] px-4 py-3">
              <p className="text-[12.5px] leading-relaxed text-ink-2">
                {result.clarifying_question}
              </p>
            </div>
          )}

          {/* ── what this price does NOT cover ──
              Only set when the reader chose one workload out of several.
              The engine refuses a composite description precisely because
              costing one half and presenting it as the whole is a confident
              wrong answer; letting them pick one puts that answer back on
              screen, so it has to carry what it left out. */}
          {result?.costed_shape && (
            <div className="border-b border-line bg-flag/[0.07] px-4 py-3">
              <p className="text-[12.5px] leading-relaxed text-ink-2">
                <span className="font-semibold text-flag">
                  Costing {result.costed_shape} only.
                </span>{" "}
                {(result.other_shapes ?? []).length > 0 ? (
                  <>
                    Your description also covered{" "}
                    {serial(result.other_shapes ?? [])} — nothing below
                    includes{" "}
                    {(result.other_shapes ?? []).length > 1 ? "them" : "it"}.
                  </>
                ) : (
                  <>Your description covered more than this one shape.</>
                )}
              </p>
            </div>
          )}

          {/* ── headline ── */}
          <div className="border-b border-line bg-canvas px-4 py-4">
            {/* The goal is NOT repeated here. It sits in the collapsed brief
                directly above, and printing it twice in a row -- once as the
                reader's own sentence, once as an uppercase eyebrow -- said the
                same thing to the same person two lines apart. The eyebrow also
                had to go on its own account: mono-uppercase-tracked labels are
                the single most recognisable tell of a generated interface,
                which the Section headings in this file already avoid. */}
            {/* The headline is the ON-DEMAND price: what you pay if you sign
                nothing. `monthly_usd` may include committed rates on compute
                and database, which is a price nobody can obtain today -- it
                needs a one-year term they have not agreed to. Leading with a
                blend of the two would be a number no user could act on. */}
            {/* Price and the two figures that qualify it, as one unit. The
                commitment and the measured saving used to sit several
                paragraphs below, separated from the headline by the shape
                table -- so the three numbers a reader compares were the three
                furthest apart on the panel. */}
            {/* Two prices, one comparison.
                These were three separate treatments -- a 40px number, a green
                chip, and a green sentence -- scattered down the panel, so the
                reader had to assemble "pay this now, or this if you commit"
                from parts that did not look related. Side by side, with the
                one you can actually pay today given the weight, it is a
                decision rather than a list of figures. */}
            <div className="mt-2.5">
              <div className="flex items-baseline gap-2">
                <span className="tnum font-mono text-[38px] font-semibold leading-none tracking-[-0.025em] text-ink">
                  {money(option.ondemand_monthly_usd ?? option.monthly_usd)}
                </span>
                <span className="text-[13px] text-ink-muted">/mo</span>
              </div>
              <p className="mt-1 text-[12px] text-ink-muted">
                on-demand · nothing signed
              </p>

              {option.ondemand_monthly_usd != null &&
                option.commitment_covers.length > 0 && (
                  <div className="mt-2.5 border-t border-line pt-2.5">
                    <div className="flex items-baseline gap-2">
                      <span className="tnum font-mono text-[17px] font-semibold text-save">
                        {money(option.monthly_usd)}
                      </span>
                      <span className="text-[12px] leading-snug text-ink-2">
                        /mo on a 1-year commitment
                      </span>
                    </div>
                    {/* Directly under the figure it qualifies. It had drifted
                        below the spec list, where "covers compute, database"
                        read as a stray fact about the architecture rather than
                        as the terms of the price three rows above it. */}
                    <p className="mt-0.5 text-[11.5px] leading-snug text-ink-3">
                      covers {option.commitment_covers.join(", ").toLowerCase()}
                    </p>
                  </div>
                )}

              {option.measured_saving_usd > 0 && (
                <p className="mt-2.5 inline-flex items-center gap-1.5 rounded-md bg-save/10 px-2 py-1 font-mono text-[11.5px] font-semibold text-save">
                  −{money(option.measured_saving_usd)}/mo already optimised
                </p>
              )}
              {/* What this NUMBER buys, not why it was picked -- `because`
                  below answers a different question and only appears under
                  the recommended tier. Without this, switching to "Most
                  optimized" showed a price several times "Most reliable"'s
                  with nothing on screen to say what the extra money bought:
                  a real jump (a full analytics path, edge protection, warm
                  capacity) read as an unexplained, possibly broken number. */}
              {option.rationale && (
                <p className="mt-2.5 text-[12.5px] leading-relaxed text-ink-2">
                  {option.rationale}
                </p>
              )}
            </div>
            {/* The shape as an aligned definition list. Labels in one column,
                values in another, values in mono so figures and identifiers
                line up down the page -- the same discipline as the cost sheet
                below, which is what makes the panel read as one document. */}
            {option.shape_parts?.length > 0 && (
              <dl className="mt-3 flex flex-col gap-1 border-t border-line pt-3">
                {option.shape_parts.map((part) => (
                  <div
                    key={part.label}
                    className="flex items-baseline justify-between gap-3"
                  >
                    <dt className="shrink-0 text-[12.5px] text-ink-muted">
                      {part.label}
                    </dt>
                    {/* Right-aligned against the label rather than sitting in
                        a second column. A fixed column sized to the widest
                        label left a ragged gutter on every other row, which is
                        what made this read as debug output. */}
                    <dd className="min-w-0 truncate text-right font-mono text-[12.5px] text-ink">
                      {part.value}
                    </dd>
                  </div>
                ))}
              </dl>
            )}
            {option.steady_monthly_usd != null &&
              option.steady_monthly_usd < option.monthly_usd && (
                <p className="mt-1 font-mono text-[11.5px] text-ink-3">
                  spiky traffic · steady {money(option.steady_monthly_usd)} –
                  peak {money(option.monthly_usd)}/mo
                </p>
              )}
            {because && (
              <p className="mt-2.5 text-[12.5px] leading-relaxed text-ink-2">{because}</p>
            )}
            {/* Everything qualifying the number, in one band with a severity
                stripe each -- above the cost sheet, not filed under "what this
                gives up". A price only means something once you know whether
                the thing priced is the thing you asked for. */}
            <Notices
              option={option}
              result={result}
              cheapestCompliantCost={cheapestCompliantCost}
              onSelectOption={onSelectOption}
            />
          </div>

          {/* ── cost distribution ── */}
          {total > 0 && (
            <Section title="Cost distribution">
              <div
                className="flex h-7 w-full overflow-hidden rounded-md"
                role="img"
                aria-label={`Cost by category: ${buckets
                  .map((b) => `${b.label} ${money(b.value, 2)}`)
                  .join(", ")}`}
              >
                {buckets.map((b) => {
                  const pct = (b.value / total) * 100;
                  const on = active === b.key;
                  return (
                    <div
                      key={b.key}
                      tabIndex={0}
                      onMouseEnter={() => setActive(b.key)}
                      onMouseLeave={() => setActive(null)}
                      onFocus={() => setActive(b.key)}
                      onBlur={() => setActive(null)}
                      title={`${b.label} ${money(b.value, 2)} (${Math.round(pct)}%)`}
                      className="flex items-center justify-center outline-none transition-[filter]"
                      style={{
                        width: `${pct}%`,
                        background: colorFor(b.key),
                        filter: on ? "brightness(1.1)" : undefined,
                        boxShadow: on ? "inset 0 0 0 2px rgba(255,255,255,.65)" : undefined,
                      }}
                    >
                      {pct >= 14 && (
                        <span className="select-none font-mono text-[10px] font-bold text-white/95">
                          {Math.round(pct)}%
                        </span>
                      )}
                    </div>
                  );
                })}
              </div>

              <div className="mt-3 space-y-1">
                {buckets.map((b) => (
                  <div
                    key={b.key}
                    onMouseEnter={() => setActive(b.key)}
                    onMouseLeave={() => setActive(null)}
                    className="flex items-center gap-2 rounded px-1 py-1 transition-colors hover:bg-sunk"
                  >
                    <span
                      className="h-2.5 w-2.5 shrink-0 rounded-[2px] transition-opacity"
                      style={{
                        background: colorFor(b.key),
                        opacity: active && active !== b.key ? 0.35 : 1,
                      }}
                    />
                    <span className="flex-1 truncate text-[12.5px] text-ink-2">
                      {b.label}
                    </span>
                    <span className="tnum shrink-0 font-mono text-[12px] font-semibold text-ink">
                      {money(b.value)}
                    </span>
                  </div>
                ))}
              </div>
            </Section>
          )}

          {/* ── the cost sheet ──
              A quotation's shape, not a list: resource, then its components
              indented beneath, figures right-aligned on one edge so decimals
              stack. That shared right edge is the spine of the whole design --
              it is what makes a column of numbers readable as a rate sheet
              rather than as a pile of values. */}
          <Section title="Cost sheet" defaultOpen={false}>
            <div>
              {groupedItems(option, cloud).map((g) => (
                <div
                  key={g.key}
                  data-cost-group={g.key}
                  onMouseEnter={() => onHoverGroup?.(g.key)}
                  onMouseLeave={() => onHoverGroup?.(null)}
                  onClick={() => onSelectGroup?.(g.key)}
                  className={`cursor-pointer border-t border-rule py-2 transition-colors first:border-t-0 ${highlightGroup === g.key ? "bg-accent-wash" : ""
                    }`}
                >
                  <div className="flex items-baseline gap-3">
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[13px] text-ink">{g.label}</div>
                      {g.sku && (
                        <div className="truncate font-mono text-[11px] text-ink-muted">
                          {g.sku}
                        </div>
                      )}
                    </div>
                    <span className="tnum shrink-0 font-mono text-[13px] font-semibold text-ink">
                      {money(g.total)}
                    </span>
                  </div>

                  {/* Components. No rule between them -- they belong to the
                      resource above, and ruling each one would break the group
                      back into the flat list this replaced. */}
                  {g.items.length > 1 &&
                    g.items.map((item) => (
                      <div
                        key={item.label + item.sku}
                        className="mt-1 flex items-baseline gap-2 pl-3"
                      >
                        <span className="min-w-0 flex-1 truncate text-[12px] text-ink-muted">
                          {item.label}
                        </span>
                        {/* Quantity is DERIVED by our engine; the rate is
                            published fact. They are set apart so a reader can
                            see which half of a number is an assumption -- when
                            someone disputes a figure it is almost always the
                            quantity, not the rate. */}
                        <span className="tnum shrink-0 font-mono text-[11px] text-ink-muted">
                          {compact(item.quantity)} {item.unit}
                        </span>
                        <span className="tnum w-[68px] shrink-0 text-right font-mono text-[11px] text-ink-muted">
                          ${item.unit_price < 0.01 ? item.unit_price.toFixed(6) : item.unit_price.toFixed(4)}
                        </span>
                        <span className="tnum w-[72px] shrink-0 text-right font-mono text-[12px] text-ink">
                          {money(item.monthly_usd)}
                        </span>
                      </div>
                    ))}
                </div>
              ))}
            </div>
          </Section>

          {/* ── why ── */}
          {(option.applied.length > 0 ||
            option.advisory.length > 0 ||
            (result?.not_applied.length ?? 0) > 0) && (
              <Section title="Why these choices" defaultOpen={false}>
                {/* WHAT IS HERE, AND WHY IT IS HERE.
                  Every derived role traces to something the description said.
                  Before this the panel explained the OPTIMIZATIONS but never
                  the components, so a reader could see that ARM saved $19 and
                  still have no way to find out why they were being sold a web
                  firewall for an internal tool. Baseline roles are grouped at
                  the end rather than each repeating the same policy line. */}
                {option.topology.nodes.some((n) => n.because) && (
                  <div className="mb-3">
                    <p className="text-[11.5px] font-medium text-ink-3">
                      What this architecture contains
                    </p>
                    <ul className="mt-1 space-y-1">
                      {option.topology.nodes
                        .filter((n) => n.because && !n.baseline)
                        .map((n) => (
                          <li
                            key={n.id}
                            className="text-[12px] leading-relaxed text-ink-2"
                          >
                            <span className="font-medium text-ink">{n.label}</span>
                            {" — "}
                            {n.because}
                          </li>
                        ))}
                    </ul>
                    {option.topology.nodes.some((n) => n.baseline && n.kind !== "client") && (
                      <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-3">
                        Present on every architecture by policy, not derived from
                        this workload:{" "}
                        {option.topology.nodes
                          .filter((n) => n.baseline && n.kind !== "client")
                          .map((n) => n.label)
                          .join(", ")}
                        .
                      </p>
                    )}
                  </div>
                )}
                {option.applied.length > 0 && (
                  <div className="space-y-2">
                    {option.applied.map((t) => (
                      <div key={t.id} className="rounded-lg bg-sunk px-2.5 py-2">
                        <div className="flex items-baseline justify-between gap-2">
                          <span className="text-[12.5px] font-medium leading-snug text-ink">
                            {t.name}
                          </span>
                          {t.saved_monthly_usd != null && (
                            <span className="shrink-0 font-mono text-[12px] font-semibold text-save">
                              −{money(t.saved_monthly_usd)}
                            </span>
                          )}
                        </div>
                        {t.versus_sku && (
                          <p className="mt-0.5 font-mono text-[10.5px] text-ink-3">
                            vs {t.versus_sku}
                          </p>
                        )}
                        {t.reasons.map((r) => (
                          <p key={r} className="mt-1 text-[12px] leading-relaxed text-ink-2">
                            · {r}
                          </p>
                        ))}
                      </div>
                    ))}
                  </div>
                )}

                {option.advisory.length > 0 && (
                  <div className="mt-3">
                    <p className="text-[11.5px] font-medium text-ink-3">
                      Also worth doing, not priceable
                    </p>
                    <ul className="mt-1 space-y-0.5">
                      {option.advisory.map((t) => (
                        <li key={t.id} className="text-[12px] leading-relaxed text-ink-2">
                          {t.name}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {(result?.not_applied.length ?? 0) > 0 && (
                  <div className="mt-3">
                    <p className="text-[11.5px] font-medium text-ink-3">Ruled out</p>
                    <ul className="mt-1 space-y-0.5">
                      {result?.not_applied.map((n) => (
                        <li key={n.id} className="text-[11.5px] leading-relaxed text-ink-3">
                          <span className="text-ink-2">{n.name}</span> — {n.reason}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </Section>
            )}

          {/* ── what it gives up ── */}
          {option.tradeoffs.length > 0 && (
            <Section title="What this gives up" defaultOpen={false}>
              <ul className="space-y-1">
                {option.tradeoffs.map((t) => (
                  <li key={t} className="text-[12.5px] leading-relaxed text-ink-2">
                    {t}
                  </li>
                ))}
              </ul>
            </Section>
          )}

          {/* ── what was guessed ── */}
          {result && (result.assumed.length > 0 || result.sizing_basis) && (
            <Section title="What was assumed" defaultOpen={false}>
              {result.assumed.length > 0 && (
                <p className="text-[12px] leading-relaxed text-ink-2">
                  Guessed, because the description did not say:{" "}
                  {result.assumed.join(", ")}.
                </p>
              )}
              <p className="mt-2 text-[11.5px] leading-relaxed text-ink-3">
                {result.sizing_basis}
              </p>
            </Section>
          )}
        </>
      )}
    </aside>
  );
}
