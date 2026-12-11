"use client";

import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import { useAuth } from "@clerk/nextjs";
import { PricedDiagram } from "@/components/PricedDiagram";
import { API_BASE, ApiError, money, postJson, sharePct, type ArchetypeChoice, type Option, type Recommendation, type UpgradePrompt } from "@/lib/api";
import { AllowanceNotice } from "@/components/ui/AllowanceNotice";

/**
 * The estimate page: requirements in, three priced architectures out.
 *
 * Two ways in, deliberately. The form needs no model and no key, returns in
 * milliseconds, and cannot be broken by a quota — so the page always works.
 * Plain English is the fast path on top, not the only path, and when it is
 * used the interface reports what the model assumed rather than presenting
 * guesses as though they were stated.
 */

const BASE = API_BASE;

const WORKLOADS = [
  ["web", "Web app"],
  ["api", "API"],
  ["batch", "Batch job"],
  ["ml", "ML / training"],
  ["storage", "Storage"],
] as const;

const SCALES = [
  ["low", "Low", "a few thousand users"],
  ["medium", "Medium", "tens of thousands"],
  ["high", "High", "hundreds of thousands"],
] as const;

type Form = {
  goal: string;
  workload_type: string;
  traffic_scale: string;
  traffic_pattern: string;
  budget_monthly_usd: number | null;
  storage_gb: number;
  egress_gb: number;
  interruptible: boolean;
  arm_compatible: boolean;
};

const DEFAULTS: Form = {
  goal: "an online shop",
  workload_type: "web",
  traffic_scale: "medium",
  traffic_pattern: "spiky",
  budget_monthly_usd: 400,
  storage_gb: 200,
  egress_gb: 500,
  interruptible: false,
  arm_compatible: true,
};

function Segmented({
  options,
  value,
  onChange,
}: {
  options: readonly (readonly [string, string, string?])[];
  value: string;
  onChange: (v: string) => void;
}) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {options.map(([v, label, hint]) => (
        <button
          key={v}
          type="button"
          onClick={() => onChange(v)}
          title={hint}
          className={`rounded-lg border px-3.5 py-2 text-[14px] font-medium transition-colors ${
            value === v
              ? "border-accent bg-accent-wash text-accent"
              : "border-line bg-surface text-ink-2 hover:border-line-strong hover:bg-sunk"
          }`}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="mb-2 text-[14px] font-medium">{label}</div>
      {children}
    </div>
  );
}

function NumberInput({
  value,
  onChange,
  suffix,
}: {
  value: number | null;
  onChange: (n: number | null) => void;
  suffix: string;
}) {
  return (
    <div className="flex w-fit items-center gap-2 rounded-lg border border-line-strong px-3 py-2">
      <input
        type="number"
        min={0}
        inputMode="numeric"
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))}
        className="tnum w-24 bg-transparent font-mono text-[15px] outline-none"
      />
      <span className="text-[13px] font-medium text-ink-3">{suffix}</span>
    </div>
  );
}

export function EstimateWorkbench() {
  /* Arriving from the hero. The landing page takes the sentence, so this
     page has to open on it -- otherwise the reader types a description,
     presses Price it, and lands on a form of dropdowns with their sentence
     nowhere in sight. `run=1` means price it on arrival; without it the
     text is prefilled and left for them to submit. */
  const searchParams = useSearchParams();
  /* Who is asking.
     This component never sent one. /plan and /terraform both do, and the
     backend meters /describe and /recommend per owner -- so every signed-in
     visitor to this page, paid plan included, was billed against the
     ANONYMOUS pool of 5/month shared across everyone on that IP. Once it
     ran out they were told "you have used all 5 available without an
     account this month. Signing in gives you your own allowance" while
     signed in, which is both wrong and impossible to act on. */
  const { getToken, isSignedIn } = useAuth();
  const handedDescription = searchParams.get("describe")?.trim() ?? "";
  const runOnArrival = searchParams.get("run") === "1" && handedDescription !== "";

  const [mode, setMode] = useState<"form" | "describe">(
    handedDescription ? "describe" : "form",
  );
  const [form, setForm] = useState<Form>(DEFAULTS);
  const [description, setDescription] = useState(handedDescription);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /* A spent allowance is not an error and must not be rendered as one.
     The 402 carries which plan would lift the limit; this page was the
     one place that threw that away and printed the bare sentence, so the
     main entry point to the product was also the only refusal with
     nothing to click. */
  const [upgrade, setUpgrade] = useState<UpgradePrompt | null>(null);
  /* "Copied" has to be visible feedback, not a hope: a button that copies
     silently is indistinguishable from one that is broken. */
  const [copied, setCopied] = useState(false);
  /* The kinds of system to choose from when the engine could not tell which
     this is. Choosing one is the reader stating the shape, which the API has
     always accepted; it used to be reachable only by rewording and hoping. */
  const [choices, setChoices] = useState<ArchetypeChoice[]>([]);
  const [result, setResult] = useState<Recommendation | null>(null);
  const [generatedFor, setGeneratedFor] = useState<{ label: string; time: string } | null>(null);
  const [active, setActive] = useState(1);
  const abortRef = useRef<AbortController | null>(null);
  const reqIdRef = useRef(0);
  /* Where the answer appears. The result renders below the input card, and
     on a laptop the card alone fills the viewport -- so pressing "Price it"
     left the page looking completely unchanged while the real answer sat
     off-screen. The button said "Pricing…" for a second and then went back
     to "Price it", which reads as "it tried and gave up". The first thing
     anyone did was press it again. */
  const resultRef = useRef<HTMLDivElement | null>(null);

  const set = <K extends keyof Form>(k: K, v: Form[K]) =>
    setForm((f) => ({ ...f, [k]: v }));

  /* Price the handed-in sentence once, on arrival.
     Keyed on the sentence itself rather than a bare mount, so a second
     visit with a different description runs again while React Strict Mode's
     double-invoke in development does not. `run()` aborts any in-flight
     request anyway, so a duplicate would be harmless, just wasteful of a
     metered LLM call. */
  const autoRanFor = useRef<string | null>(null);
  useEffect(() => {
    if (!runOnArrival) return;
    if (autoRanFor.current === handedDescription) return;
    autoRanFor.current = handedDescription;
    void run();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runOnArrival, handedDescription]);

  /* `start` rather than `center` keeps the three option tabs at the top of
     the view, which is where the choice is actually made. Honours
     prefers-reduced-motion: an instant jump still lands in the right place,
     and the animation is the part that causes trouble. */
  function scrollToResult() {
    const reduceMotion =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    resultRef.current?.scrollIntoView({
      behavior: reduceMotion ? "auto" : "smooth",
      block: "start",
    });
  }

  async function run(archetype?: string) {
    if (mode === "describe" && !description.trim()) {
      setError("Please describe your workload before pricing.");
      return;
    }
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const reqId = ++reqIdRef.current;

    const label =
      mode === "describe"
        ? description.trim()
        : `${form.goal} (${form.workload_type}, ${form.traffic_scale})`;

    setBusy(true);
    setError(null);
    setUpgrade(null);
    setChoices([]);
    setResult(null);
    setGeneratedFor(null);
    /* Move to the answer as soon as it is asked for, not when it arrives.
       The skeleton below renders while `busy`, so there is something at the
       destination the whole time: the reader watches the shape they asked
       for fill in, instead of staring at the form wondering whether the
       click registered. */
    requestAnimationFrame(() => scrollToResult());
    try {
      const [path, body] =
        mode === "describe"
          ? ["/describe", { description: description.trim(), ...(archetype ? { archetype } : {}) }]
          : ["/recommend", form];

      /* Through lib/api.ts rather than a bare fetch. The hand-rolled call
         that was here skipped the wake retry, so a request that arrived
         during a cold start simply failed, and it surfaced the browser's own
         TypeError -- "Failed to fetch" rendered beside the Price it button,
         which says nothing about whose fault it is or whether pressing it
         again would help. */
      /* `?? undefined` so a signed-out visitor still gets the anonymous
         allowance rather than an Authorization header saying "null". */
      const data = await postJson<Recommendation>(path, body, {
        signal: controller.signal,
        token: (await getToken()) ?? undefined,
      });
      if (controller.signal.aborted || reqId !== reqIdRef.current) return;

      setResult(data);
      const optsCount = data?.options?.length ?? 0;
      setActive(Math.max(0, Math.min(1, optsCount - 1)));
      setGeneratedFor({
        label,
        time: new Date().toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        }),
      });
    } catch (e) {
      if (controller.signal.aborted || reqId !== reqIdRef.current) return;
      setError(e instanceof Error ? e.message : "Something went wrong.");
      setUpgrade(e instanceof ApiError ? e.upgrade ?? null : null);
      setChoices(e instanceof ApiError && mode === "describe" ? e.choices : []);
      setResult(null);
    } finally {
      if (!controller.signal.aborted && reqId === reqIdRef.current) {
        setBusy(false);
      }
    }
  }

  const option: Option | null = result?.options[active] ?? null;

  return (
    <div className="flex flex-col gap-8">
      {/* ── input ── */}
      <div className="rounded-xl border border-line bg-surface p-6">
        <div className="mb-6 flex gap-1.5">
          {(["form", "describe"] as const).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setMode(m)}
              className={`rounded-lg px-4 py-2 text-[14px] font-medium transition-colors ${
                mode === m ? "bg-ink text-surface" : "text-ink-2 hover:bg-sunk"
              }`}
            >
              {m === "form" ? "Set the details" : "Describe it"}
            </button>
          ))}
        </div>

        {mode === "describe" ? (
          <div>
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={3}
              placeholder="A food delivery app for one city. About 80,000 customers, mostly ordering at lunch and dinner. Budget around $500 a month."
              className="w-full resize-none rounded-lg border border-line-strong px-4 py-3 text-[16px] leading-relaxed outline-none placeholder:text-ink-3 focus:border-accent"
            />
            <p className="mt-2 text-[13px] font-medium text-ink-3">
              Read by an AI model. If it can’t work out what you mean, use Set the details.
            </p>
          </div>
        ) : (
          <div className="grid gap-6 sm:grid-cols-2">
            <Field label="What are you building?">
              <Segmented
                options={WORKLOADS}
                value={form.workload_type}
                onChange={(v) => set("workload_type", v)}
              />
            </Field>

            <Field label="How much traffic?">
              <Segmented
                options={SCALES}
                value={form.traffic_scale}
                onChange={(v) => set("traffic_scale", v)}
              />
            </Field>

            <Field label="Traffic pattern">
              <Segmented
                options={[
                  ["spiky", "Spiky"],
                  ["steady", "Steady"],
                ]}
                value={form.traffic_pattern}
                onChange={(v) => set("traffic_pattern", v)}
              />
            </Field>

            <Field label="Can the work be restarted?">
              <Segmented
                options={[
                  ["no", "No, serves live users"],
                  ["yes", "Yes"],
                ]}
                value={form.interruptible ? "yes" : "no"}
                onChange={(v) => set("interruptible", v === "yes")}
              />
            </Field>

            <Field label="Monthly budget">
              <NumberInput
                value={form.budget_monthly_usd}
                onChange={(n) => set("budget_monthly_usd", n)}
                suffix="USD"
              />
            </Field>

            <Field label="Storage and egress">
              <div className="flex flex-wrap gap-2">
                <NumberInput
                  value={form.storage_gb}
                  onChange={(n) => set("storage_gb", n ?? 0)}
                  suffix="GB stored"
                />
                <NumberInput
                  value={form.egress_gb}
                  onChange={(n) => set("egress_gb", n ?? 0)}
                  suffix="GB out"
                />
              </div>
            </Field>
          </div>
        )}

        <div className="mt-6 flex items-center gap-4">
          <button
            type="button"
            onClick={() => run()}
            disabled={busy || (mode === "describe" && !description.trim())}
            /* shrink-0 and nowrap: a long error message beside it squeezed
               the button until "Price it" broke over two lines. */
            className="shrink-0 whitespace-nowrap rounded-lg bg-accent px-6 py-3 text-[15px] font-medium text-canvas transition-opacity hover:opacity-90 disabled:opacity-40"
          >
            {busy ? "Pricing…" : "Price it"}
          </button>
        </div>
        {/* Below the button, not beside it: beside it a long refusal squeezed
            into a narrow column on a phone and read as a wall of orange. */}
        {error && (
          <div role="alert" className="mt-4">
            {upgrade ? (
              <>
                {/* The same notice the cost rail, the audit workbench and
                    both Terraform banners show, rather than a sixth
                    hand-rolled wording. It knows to offer Sign in to a
                    signed-out reader and the upgrade to a signed-in one. */}
                <AllowanceNotice upgrade={upgrade} />

                {/* The part only this page can offer, and the reason a
                    spent allowance here is not a dead end at all: the
                    form beside this tab needs no model and no key, is
                    metered by nothing, and prices the same architectures.
                    Sending someone to /pricing without mentioning it
                    would be asking them to pay for what the next tab
                    does for free. */}
                {mode === "describe" && (
                  <div className="mt-3">
                    <button
                      type="button"
                      onClick={() => {
                        setMode("form");
                        setError(null);
                        setUpgrade(null);
                        setChoices([]);
                      }}
                      className="text-[13px] font-medium text-accent underline-offset-2 hover:underline"
                    >
                      Or set the details yourself — no limit, no sign-in
                    </button>
                  </div>
                )}
              </>
            ) : (
              <p className="text-[14px] leading-relaxed text-ink-2">{error}</p>
            )}
            {choices.length > 0 && (
              <div className="mt-3">
                <p className="text-[12px] font-semibold uppercase tracking-wider text-ink-3">Price it as</p>
                <div className="mt-2 flex flex-wrap gap-2">
                  {choices.map((c, i) => (
                    <button
                      key={c.id}
                      type="button"
                      disabled={busy}
                      onClick={() => run(c.id)}
                      className={`rounded-lg border px-3 py-1.5 text-[13px] font-medium transition disabled:opacity-40 ${
                        i === 0 ? "border-accent bg-accent text-canvas hover:opacity-90" : "border-line text-ink hover:bg-sunk"
                      }`}
                    >
                      {c.label.replace(/^an? /, "").replace(/^./, (ch) => ch.toUpperCase())}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      {/* ── waiting ──
          Stands in for the result at the same place on the page, so the
          scroll above has somewhere to land and the shape of the answer is
          visible before the answer is. Marked aria-busy and given a live
          status line, because a screen reader otherwise gets nothing at all
          from a click that takes several seconds. */}
      {busy && (
        <div
          ref={resultRef}
          data-testid="estimate-skeleton"
          aria-busy="true"
          className="flex flex-col gap-5 scroll-mt-6"
        >
          <p role="status" className="font-mono text-xs text-ink-3">
            Pricing three architectures against live provider rates…
          </p>
          <div className="grid gap-3 sm:grid-cols-3">
            {[0, 1, 2].map((i) => (
              <div
                key={i}
                className="animate-pulse rounded-xl border border-line bg-surface p-4"
                style={{ animationDelay: `${i * 120}ms` }}
              >
                <div className="h-3 w-20 rounded bg-ink-3/15" />
                <div className="mt-3 h-6 w-24 rounded bg-ink-3/20" />
                <div className="mt-2.5 h-2.5 w-32 rounded bg-ink-3/10" />
              </div>
            ))}
          </div>
          <div className="animate-pulse rounded-xl border border-line bg-surface p-6">
            <div className="h-3 w-28 rounded bg-ink-3/15" />
            <div className="mt-5 grid gap-3 sm:grid-cols-4">
              {[0, 1, 2, 3].map((i) => (
                <div key={i} className="space-y-2.5">
                  <div className="h-16 rounded-lg bg-ink-3/10" />
                  <div className="h-2.5 w-3/4 rounded bg-ink-3/10" />
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* ── result ── */}
      {result && option && (
        <div ref={resultRef} className="flex flex-col gap-5 scroll-mt-6">
          {generatedFor && (
            <div data-testid="generated-for-stamp" className="font-mono text-xs text-ink-3">
              Generated for: {generatedFor.label.slice(0, 60)}
              {generatedFor.label.length > 60 ? "…" : ""} at {generatedFor.time}
            </div>
          )}
          {(result.assumed.length > 0 || result.clarifying_question) && (
            <div className="rounded-xl border border-caution/30 bg-caution-wash px-5 py-4">
              {result.assumed.length > 0 && (
                <p className="text-[14.5px] font-medium text-ink-2">
                  <span className="text-caution">Assumed, not stated:</span>{" "}
                  {result.assumed.join(", ")}
                </p>
              )}
              {result.clarifying_question && (
                <p className="mt-1.5 text-[14.5px] font-medium text-ink-2">
                  <span className="text-caution">Worth answering:</span>{" "}
                  {result.clarifying_question}
                </p>
              )}
            </div>
          )}

          <div role="tablist" className="grid gap-3 sm:grid-cols-3">
            {result.options.map((o, i) => (
              <button
                key={o.label}
                role="tab"
                aria-selected={i === active}
                onClick={() => setActive(i)}
                className={`rounded-xl border px-5 py-4 text-left transition-all ${
                  i === active
                    ? "border-accent bg-accent-wash"
                    : "border-line bg-surface hover:border-line-strong hover:bg-sunk"
                }`}
              >
                <div className="flex items-center gap-2">
                  <span className="text-[16px] font-semibold">{o.label}</span>
                  {o.within_budget === true && (
                    <span className="rounded-full bg-accent px-2 py-0.5 text-[11px] font-semibold uppercase text-canvas">
                      In budget
                    </span>
                  )}
                  {o.within_budget === false && (
                    <span className="rounded-full bg-spend px-2 py-0.5 text-[11px] font-semibold uppercase text-canvas">
                      Over
                    </span>
                  )}
                </div>
                {/* Partial totals read as floors, not prices. */}
                <div
                  className={`tnum mt-1.5 font-mono text-[28px] font-semibold leading-none ${
                    o.complete ? "" : "text-ink-3"
                  }`}
                >
                  {!o.complete && (
                    <span className="mr-0.5 text-[21px] font-normal">&ge;</span>
                  )}
                  {money(o.monthly_usd, 0)}
                  <span className="ml-1 text-[15px] font-normal text-ink-3">/mo</span>
                </div>
                {o.measured_saving_usd > 0 && (
                  <div className="mt-2 font-mono text-[13px] font-medium text-accent">
                    {money(o.measured_saving_usd)} saved by {o.applied.length}{" "}
                    optimization{o.applied.length === 1 ? "" : "s"}
                  </div>
                )}
              </button>
            ))}
          </div>

          <PricedDiagram option={option} provider={option.provider} />

          {/* min-w-0 on both tracks. A grid item is at least as wide as its
              min-content, and a table's min-content is the sum of its
              columns' -- so on a 390px phone the breakdown card sat 27px
              wider than the 342px column it was in and took the page with
              it. */}
          <div className="grid gap-5 lg:grid-cols-2">
            <div className="min-w-0 rounded-xl border border-line bg-surface p-5">
              <h3 className="text-[16px] font-semibold">Cost breakdown</h3>
              {/* Dearest first, with each line's share of the bill. The
                  table used to print the engine's own order, which is the
                  order it builds a stack in, not the order anyone reads a
                  bill in: the $96 database sat second and the $0.00 TLS
                  certificate got the same weight as the $28 NAT gateway.
                  The workspace cost sheet has always sorted this way. */}
              <table className="mt-4 w-full">
                <tbody className="font-mono text-[14px]">
                  {[...option.items]
                    .sort(
                      (a, b) =>
                        b.monthly_usd - a.monthly_usd ||
                        a.label.localeCompare(b.label),
                    )
                    .map((i) => (
                    <tr key={i.label} className="border-b border-line last:border-0">
                      <td className="py-2.5 pr-3 font-medium">
                        {i.label}
                        {/* The SKU moves under the label on a phone. Three
                            columns plus a share do not fit 390px, and what
                            was being pushed off the right edge was the
                            money -- the one column nobody can do without. */}
                        <span className="mt-0.5 block break-all text-[12px] font-normal text-ink-3 sm:hidden">
                          {i.sku}
                        </span>
                      </td>
                      <td className="hidden py-2.5 pr-3 text-ink-3 sm:table-cell">
                        {i.sku}
                      </td>
                      <td className="tnum py-2.5 pr-3 text-right text-[12.5px] text-ink-3">
                        {sharePct(
                          option.monthly_usd > 0
                            ? i.monthly_usd / option.monthly_usd
                            : 0,
                        )}
                      </td>
                      <td className="tnum py-2.5 text-right font-medium">
                        {money(i.monthly_usd)}
                      </td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr className="border-t border-line-strong">
                    <td className="pt-3 text-[15px] font-semibold" colSpan={3}>
                      Total
                    </td>
                    <td className="tnum pt-3 text-right font-mono text-[17px] font-semibold">
                      {money(option.monthly_usd)}
                    </td>
                  </tr>
                </tfoot>
              </table>
              {option.missing.length > 0 && (
                <p className="mt-3 text-[13.5px] font-medium text-caution">
                  Not priced: {option.missing.join(", ")}
                </p>
              )}
            </div>

            <div className="flex min-w-0 flex-col gap-5">
              <div className="rounded-xl border border-line bg-surface p-5">
                <h3 className="text-[16px] font-semibold">Optimizations applied</h3>
                <div className="mt-4 space-y-3.5">
                  {option.applied.map((t) => (
                    <div key={t.id} className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="text-[14.5px] font-medium leading-snug">
                          {t.name}
                        </div>
                        <div className="mt-0.5 font-mono text-[13px] font-medium text-ink-3">
                          vs {t.versus_sku} · {t.tool}
                        </div>
                      </div>
                      <span className="tnum shrink-0 font-mono text-[14px] font-semibold text-accent">
                        −{money(t.saved_monthly_usd ?? 0)}
                      </span>
                    </div>
                  ))}
                  {option.advisory.map((t) => (
                    <div key={t.id} className="border-t border-line pt-3">
                      <div className="text-[14.5px] font-medium text-ink-2">{t.name}</div>
                      <div className="mt-0.5 font-mono text-[13px] font-medium text-caution">
                        not priced, depends on your workload
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {option.tradeoffs.length > 0 && (
                <div className="rounded-xl border border-line bg-sunk p-5">
                  <h3 className="text-[16px] font-semibold">What you give up</h3>
                  <ul className="mt-3 space-y-2">
                    {option.tradeoffs.map((t) => (
                      <li
                        key={t}
                        className="flex gap-2.5 text-[14px] font-medium leading-relaxed text-ink-2"
                      >
                        <span className="mt-[9px] h-1 w-1 shrink-0 rounded-full bg-ink-3" />
                        {t}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </div>

          {result.not_applied.length > 0 && (
            <div className="rounded-xl border border-line bg-surface p-5">
              <h3 className="text-[16px] font-semibold">Not applied, and why</h3>
              <div className="mt-3 space-y-2">
                {result.not_applied.map((t) => (
                  <p key={t.id} className="text-[14px] font-medium text-ink-2">
                    <span className="font-semibold text-ink">{t.name}</span>: {t.reason}
                  </p>
                ))}
              </div>
            </div>
          )}

          <p className="text-[13.5px] font-medium leading-relaxed text-ink-3">
            {result.sizing_basis}
          </p>

          {/* What to do with the answer.
              Until now the page stopped here: three priced architectures,
              a sentence about how they were sized, and nothing to do next.
              Everything a reader might want -- the Terraform, their own
              workspace, a link to send a colleague -- existed already and
              was reachable only by knowing it was there and navigating by
              hand, retyping the description on arrival. A tool you cannot
              act on or come back to is a calculator, not something anyone
              builds a habit around. */}
          <div className="mt-2 rounded-xl border border-line bg-sunk/40 p-4">
            <p className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.13em] text-ink-3">
              Next
            </p>
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              {/* Carries the chosen option and ITS provider, not the page
                  defaults: arriving at Terraform showing a different
                  architecture from the one just selected is worse than
                  not offering the link. */}
              <Link
                href={`/terraform?description=${encodeURIComponent(
                  description.trim() || result.goal,
                )}&option=${encodeURIComponent(
                  result.options[active]?.label ?? "Most optimized",
                )}&cloud=${result.options[active]?.provider ?? "aws"}`}
                className="inline-flex items-center gap-1.5 rounded-lg bg-accent px-3 py-1.5 text-[12.5px] font-semibold text-canvas transition-opacity hover:opacity-90"
              >
                Build the Terraform
                <span aria-hidden>→</span>
              </Link>

              {/* Signed in only. Signed out this bounces through a sign-in
                  the reader did not ask for and loses the estimate they
                  were looking at. No `run=1`: it arrives filled in, and
                  pricing it again is their decision to make, not a
                  metered call spent on their behalf. */}
              {isSignedIn && (description.trim() || result.goal) && (
                <Link
                  href={`/dashboard?describe=${encodeURIComponent(
                    description.trim() || result.goal,
                  )}`}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface px-3 py-1.5 text-[12.5px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:text-ink"
                >
                  Open in Workspace
                </Link>
              )}

              {/* Offered only when the link genuinely rebuilds this result.
                  The form's answer is not in the URL, so a "copy link" there
                  would hand someone a link to an empty page -- the kind of
                  small lie that teaches people not to trust the rest. */}
              {description.trim() !== "" && (
                <button
                  type="button"
                  onClick={async () => {
                    const url = `${window.location.origin}/estimate?describe=${encodeURIComponent(
                      description.trim(),
                    )}&run=1`;
                    try {
                      await navigator.clipboard.writeText(url);
                      setCopied(true);
                      window.setTimeout(() => setCopied(false), 2000);
                    } catch {
                      /* Clipboard refused (insecure origin, or the reader
                         denied it). Put the link in the address bar so it
                         can still be copied by hand rather than failing
                         silently and looking broken. */
                      window.history.replaceState(null, "", url);
                    }
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface px-3 py-1.5 text-[12.5px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:text-ink"
                >
                  {copied ? "Link copied" : "Copy link to this estimate"}
                </button>
              )}
            </div>
            <p className="mt-2.5 text-[12px] leading-relaxed text-ink-3">
              The link reprices from the same sentence, so it stays correct
              as rates move.
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
