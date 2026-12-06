"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@clerk/nextjs";
import { TierDiagram } from "@/components/plan/TierDiagram";
import { TerraformLogo } from "@/components/Logo";
import type { Plan, PlanTier } from "@/lib/api";
import { api, money, ApiError } from "@/lib/api";

/* The reasoning layer, rendered.
 *
 * Two decisions shape this file. The recommended tier is selected on load
 * rather than the cheapest, because whichever number a reader sees first
 * becomes the frame for every comparison after it. And the design that
 * fails a stated requirement is not one of the three — it sits collapsed
 * at the bottom with its violations, because a cheap figure placed beside
 * two dearer ones wins arguments on price alone. */

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-1">
      <span className="text-xs uppercase tracking-wide text-ink-3">{label}</span>
      <span className="font-mono text-sm text-ink">{value}</span>
    </div>
  );
}

function DownloadTerraformButton({
  description,
  tier,
}: {
  description: string;
  tier: string;
}) {
  const router = useRouter();
  const { getToken } = useAuth();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  function openStudio() {
    const params = new URLSearchParams();
    if (description) params.set("description", description);
    if (tier) params.set("option", tier);
    const targetUrl = `/terraform?${params.toString()}`;
    window.location.href = targetUrl;
  }

  async function download() {
    setBusy(true);
    setError("");
    try {
      // The route is Pro-gated, like /describe/export.tf: without the token
      // it refuses every caller, signed in or not.
      const blob = await api.planExportTf(
        { description, tier },
        (await getToken()) ?? undefined,
      );
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "whichcloud-terraform.zip";
      // Attached before the click and revoked on a delay -- see the same
      // fix in app/terraform/page.tsx's handleDownloadZip for why: some
      // browsers only honour a detached anchor's download inconsistently,
      // and revoking synchronously can free the blob before the browser
      // has finished reading it, which looks like a present-but-empty zip.
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      setTimeout(() => URL.revokeObjectURL(url), 30_000);
    } catch (cause) {
      /* Three different refusals, three different sentences. This reported
         "export failed: 401" to everybody; carrying the route's `detail`
         through instead then surfaced its developer message -- "Send the
         Clerk session token as `Authorization: Bearer <token>`" -- to
         someone who just wanted a zip. A plan limit is an offer, not an
         error, and gets the plan's own wording; 401 is a sign-in prompt.
         Matches app/terraform/page.tsx, which gates the same export. */
      if (cause instanceof ApiError && cause.needsUpgrade && cause.upgrade) {
        setError(cause.message);
      } else if (cause instanceof ApiError && cause.status === 401) {
        setError("Sign in to download the full Terraform project.");
      } else {
        setError(
          cause instanceof Error
            ? cause.message
            : "Could not build that Terraform project.",
        );
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <button
        type="button"
        onClick={openStudio}
        className="inline-flex items-center gap-1.5 rounded-lg border border-brand bg-brand/10 px-3 py-1.5 text-xs font-medium text-brand transition hover:bg-brand hover:text-white"
      >
        <TerraformLogo className="h-3.5 w-3.5" />
        <span>IaC Studio</span>
      </button>
      <button
        type="button"
        onClick={download}
        disabled={busy || !description}
        className="rounded-lg border border-line-strong bg-surface px-3 py-1.5 text-xs font-medium text-ink transition hover:bg-sunk disabled:opacity-60"
      >
        {busy ? "Generating…" : "Download ZIP"}
      </button>
      {error && <span className="text-xs text-red-700">{error}</span>}
    </div>
  );
}

function TierCard({
  tier,
  selected,
  onSelect,
}: {
  tier: PlanTier;
  selected: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={`flex flex-col gap-2 rounded-xl border p-4 text-left transition ${
        selected
          ? "border-indigo-500 bg-indigo-50/60 ring-1 ring-indigo-500"
          : "border-line bg-surface hover:border-line-strong"
      }`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-semibold text-ink">{tier.label}</span>
        {selected && (
          <span className="rounded bg-indigo-600 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-white">
            Recommended
          </span>
        )}
      </div>
      <div className="font-mono text-2xl font-semibold text-ink">
        {money(tier.monthly_total)}
        <span className="text-sm font-normal text-ink-3">/mo</span>
      </div>
      <p className="text-xs leading-relaxed text-ink-2">{tier.philosophy}</p>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2">
        <span>RTO {tier.rto}</span>
        <span>RPO {tier.rpo}</span>
      </div>
      {!tier.within_budget && (
        <span className="text-xs font-medium text-amber-700">Over budget</span>
      )}
    </button>
  );
}

/* Pricing withheld. Rendered as a deliberate answer rather than an empty
 * results page: the engine did classify the workload and did derive its
 * sizing, and both are shown — what is missing is only the number nothing
 * has validated. An empty tier list styled like a failure would read as a
 * bug and invite a retry, which is the opposite of the intent. */
function WithheldView({ plan }: { plan: Plan }) {
  const recognised = plan.archetype_state === "recognised_unpriced";
  return (
    <div className="flex flex-col gap-6">
      <section className="rounded-xl border border-amber-300 bg-amber-50 p-5">
        <h3 className="text-base font-semibold text-amber-900">
          {recognised
            ? `This looks like a ${plan.archetype.replace(/_/g, " ")} workload`
            : "We could not identify this workload"}
        </h3>
        <p className="mt-2 text-sm leading-relaxed text-amber-900/90">
          {plan.withheld_reason}
        </p>
        {plan.archetype_note && (
          <p className="mt-2 text-sm leading-relaxed text-amber-900/80">
            {plan.archetype_note}
          </p>
        )}
      </section>

      {/* A recognised shape can be described even when it cannot be
          priced — that is the whole reason the two states are separate. */}
      {recognised && plan.archetype_requirements && (
        <section className="rounded-xl border border-line bg-surface p-4">
          <h3 className="text-sm font-semibold text-ink">
            What this architecture needs
          </h3>
          <p className="mt-2 text-sm leading-relaxed text-ink-2">
            {plan.archetype_requirements}
          </p>
        </section>
      )}

      {/* The way forward. A recognised shape whose requirements we can
          describe is one we could price given its sizing driver, so the
          refusal ends with the specific figures rather than with "no". */}
      {recognised && plan.pricing_questions?.length > 0 && (
        <section className="rounded-xl border border-sky-300 bg-sky-50 p-4">
          <h3 className="text-sm font-semibold text-sky-950">
            What we would need to price it
          </h3>
          <ul className="mt-2 flex list-disc flex-col gap-1.5 pl-5">
            {plan.pricing_questions.map((q) => (
              <li key={q} className="text-sm leading-relaxed text-sky-900">
                {q}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="rounded-xl border border-line bg-surface p-4">
        <h3 className="text-sm font-semibold text-ink">
          What we read from your description
        </h3>
        <div className="mt-2 flex flex-wrap gap-x-8 gap-y-1">
          <Row label="average" value={`${plan.sizing_basis.avg_rps} req/sec`} />
          <Row label="peak" value={`${plan.sizing_basis.peak_rps} req/sec`} />
          <Row label="band" value={plan.sizing_basis.tier} />
        </div>
      </section>

      {plan.clarifying_questions.length > 0 && (
        <section className="rounded-xl border border-line bg-surface p-4">
          <h3 className="text-sm font-semibold text-ink">
            Answering any of these would let us classify it
          </h3>
          <ul className="mt-2 flex list-disc flex-col gap-1.5 pl-5">
            {plan.clarifying_questions.map((q) => (
              <li key={q} className="text-sm leading-relaxed text-ink-2">
                {q}
              </li>
            ))}
          </ul>
        </section>
      )}

      {plan.covered_archetypes.length > 0 && (
        <section className="rounded-xl border border-line bg-surface p-4">
          <h3 className="text-sm font-semibold text-ink">
            What this engine can price today
            {plan.coverage_summary && (
              <span className="ml-2 font-normal text-ink-3">
                — {plan.coverage_summary.shapes_priced} priced of{" "}
                {plan.coverage_summary.shapes_recognised} recognised
              </span>
            )}
          </h3>
          <ul className="mt-2 flex flex-col gap-2">
            {plan.covered_archetypes.map((a) => (
              <li key={a.archetype} className="text-sm text-ink-2">
                <span className="font-mono text-xs text-ink">
                  {a.archetype}
                </span>{" "}
                <span
                  className={
                    a.status === "priced"
                      ? "text-emerald-700"
                      : "text-ink-3"
                  }
                >
                  ({a.status})
                </span>
                <div className="text-ink-2">{a.description}</div>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

export function PlanView({
  plan,
  description,
}: {
  plan: Plan;
  description: string;
}) {
  const [selected, setSelected] = useState(plan.default_tier);
  const tier = plan.tiers.find((t) => t.name === selected) ?? plan.tiers[0];
  const [showBelow, setShowBelow] = useState(false);

  if (!plan.priced || plan.tiers.length === 0) {
    return <WithheldView plan={plan} />;
  }

  return (
    <div className="flex flex-col gap-8">
      {/* ── the assumption that moves the bill most, at the TOP ── */}
      {plan.dominant_driver_note && (
        <section className="rounded-xl border border-indigo-300 bg-indigo-50 p-5">
          <p className="text-base font-semibold leading-relaxed text-indigo-950">
            {plan.dominant_driver_note}
          </p>
          {plan.total_high > plan.total_low && (
            <p className="mt-2 font-mono text-sm text-indigo-900">
              {money(plan.total_low)} to {money(plan.total_high)} depending on
              the assumptions below.
            </p>
          )}
        </section>
      )}

      {/* ── order-of-magnitude smoke alarms ── */}
      {plan.guards.filter((g) => g.name !== "COST_PER_USER").length > 0 && (
        <section className="rounded-xl border border-amber-300 bg-amber-50 p-4">
          <h3 className="text-sm font-semibold text-amber-900">Worth a look</h3>
          <ul className="mt-2 flex flex-col gap-1.5">
            {plan.guards
              .filter((g) => g.name !== "COST_PER_USER")
              .map((g) => (
                <li
                  key={g.name}
                  className="text-sm leading-relaxed text-amber-900/90"
                >
                  {g.message}
                </li>
              ))}
          </ul>
        </section>
      )}

      {/* ── which assumptions move the number, ranked ── */}
      {plan.cost_drivers.length > 0 && (
        <section className="rounded-xl border border-line bg-surface p-4">
          <h3 className="text-sm font-semibold text-ink">
            What moves this estimate
          </h3>
          <table className="mt-2 w-full text-left text-sm">
            <thead>
              <tr className="text-xs uppercase tracking-wide text-ink-3">
                <th className="py-1 font-medium">assumption</th>
                <th className="py-1 text-right font-medium">at half</th>
                <th className="py-1 text-right font-medium">at double</th>
                <th className="py-1 text-right font-medium">swing</th>
              </tr>
            </thead>
            <tbody>
              {plan.cost_drivers.map((d) => (
                <tr key={d.field} className="border-t border-line">
                  <td className="py-1.5 text-ink">{d.label}</td>
                  <td className="py-1.5 text-right font-mono tabular-nums text-ink-2">
                    {money(d.low_total)}
                  </td>
                  <td className="py-1.5 text-right font-mono tabular-nums text-ink-2">
                    {money(d.high_total)}
                  </td>
                  <td className="py-1.5 text-right font-mono tabular-nums font-semibold text-ink">
                    {money(d.swing)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {/* ── priced, but on an assumption that would change the shape ── */}
      {plan.provisional && (
        <section className="rounded-xl border border-amber-300 bg-amber-50 p-4">
          <h3 className="text-sm font-semibold text-amber-900">
            Provisional — these numbers rest on an assumption
          </h3>
          <ul className="mt-2 flex flex-col gap-1.5">
            {plan.provisional_reasons.map((r) => (
              <li key={r} className="text-sm leading-relaxed text-amber-900/90">
                {r}
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* ── what it was sized from ── */}
      <section className="rounded-xl border border-line bg-surface p-4">
        <h3 className="text-sm font-semibold text-ink">Sized from</h3>
        <div className="mt-2 flex flex-wrap gap-x-8 gap-y-1">
          <Row label="average" value={`${plan.sizing_basis.avg_rps} req/sec`} />
          <Row label="peak" value={`${plan.sizing_basis.peak_rps} req/sec`} />
          <Row label="band" value={plan.sizing_basis.tier} />
        </div>
        <p className="mt-2 text-sm leading-relaxed text-ink-2">
          {plan.sizing_basis.sized_from}
        </p>
      </section>

      {/* ── the network shape, and why ── */}
      {plan.network_topology_reason && (
        <section className="rounded-xl border border-line bg-surface p-4">
          <h3 className="text-sm font-semibold text-ink">
            Network shape: {plan.network_topology}
          </h3>
          <p className="mt-2 text-sm leading-relaxed text-ink-2">
            {plan.network_topology_reason}
          </p>
        </section>
      )}

      {/* ── whether this description matched a known service shape ── */}
      {plan.archetype_note && (
        <section className="rounded-xl border border-line bg-surface p-4">
          <h3 className="text-sm font-semibold text-ink">
            Workload shape: {plan.archetype}
          </h3>
          <p className="mt-2 text-sm leading-relaxed text-ink-2">
            {plan.archetype_note}
          </p>
        </section>
      )}

      {/* ── the three compliant options ── */}
      <section className="flex flex-col gap-3">
        <h3 className="text-sm font-semibold text-ink">
          Three options, all meeting your stated requirements
        </h3>
        <div className="grid gap-3 sm:grid-cols-3">
          {plan.tiers.map((t) => (
            <TierCard
              key={t.name}
              tier={t}
              selected={t.name === selected}
              onSelect={() => setSelected(t.name)}
            />
          ))}
        </div>
      </section>

      {/* ── the selected tier's bill ── */}
      {tier.topology && tier.topology.nodes.length > 0 && (
        <section className="flex flex-col gap-2">
          <h3 className="text-sm font-semibold text-ink">
            {tier.label} — architecture
          </h3>
          <TierDiagram
            nodes={tier.topology.nodes}
            edges={tier.topology.edges}
            tierName={tier.name}
          />
        </section>
      )}

      <section className="rounded-xl border border-line bg-surface">
        <div className="flex items-center justify-between border-b border-line px-4 py-3">
          <h3 className="text-sm font-semibold text-ink">
            {tier.label} — line items
          </h3>
          <DownloadTerraformButton description={description} tier={tier.name} />
        </div>
        <div className="divide-y divide-line">
          {tier.components.map((c) => (
            <div key={c.label + c.sku} className="px-4 py-2">
              <div className="flex items-baseline justify-between gap-4">
                <div className="min-w-0">
                  <div className="truncate text-sm text-ink">{c.label}</div>
                  <div className="truncate font-mono text-xs text-ink-3">{c.sku}</div>
                </div>
                <div className="shrink-0 font-mono text-sm tabular-nums text-ink">
                  {money(c.monthly_usd)}
                </div>
              </div>
              {/* THE APPROXIMATION, WHERE THE NUMBER IS.
                  A derived rate, a single-sourced one, or a spot price
                  good for ranking but not for billing — disclosed on the
                  line rather than in a README, because the reader of a
                  bill sees a line and a figure and nothing else. */}
              {c.caveats && c.caveats.length > 0 && (
                <ul className="mt-1.5 flex flex-col gap-1 border-l-2 border-amber-300 pl-3">
                  {c.caveats.map((caveat) => (
                    <li key={caveat} className="text-xs leading-relaxed text-amber-800">
                      {caveat}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ))}
        </div>
        <div className="flex items-baseline justify-between border-t border-line px-4 py-3">
          <span className="text-sm font-semibold text-ink">Every month</span>
          <span className="font-mono text-lg font-semibold tabular-nums text-ink">
            {money(tier.monthly_total)}
          </span>
        </div>
        {tier.committed_use_note && (
          <p className="border-t border-line px-4 py-2 text-xs leading-relaxed text-ink-3">
            {tier.committed_use_note}
          </p>
        )}
      </section>

      {/* ── non-fatal findings from validation, e.g. NAT costing more than
           trivial compute -- a fact about small workloads, not an error ── */}
      {tier.warnings.length > 0 && (
        <section className="rounded-xl border border-amber-200 bg-amber-50/50 p-4">
          <ul className="flex flex-col gap-1.5">
            {tier.warnings.map((w) => (
              <li key={w} className="text-sm leading-relaxed text-amber-900/90">
                {w}
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* ── what changed vs. the tier below, and the risk each change removes ── */}
      {(tier.pattern_diff_vs_previous_tier.length > 0 || tier.no_further_improvement) && (
        <section className="flex flex-col gap-2">
          <h3 className="text-sm font-semibold text-ink">
            What changed from the tier below
          </h3>
          {tier.no_further_improvement ? (
            <p className="text-sm text-ink-2">{tier.no_further_improvement}</p>
          ) : (
            <ul className="flex flex-col gap-1.5">
              {tier.pattern_diff_vs_previous_tier.map((d) => (
                <li key={d} className="text-sm leading-relaxed text-ink-2">
                  {d}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {/* ── why each addition is there ── */}
      {Object.keys(tier.justifications).length > 0 && (
        <section className="flex flex-col gap-2">
          <h3 className="text-sm font-semibold text-ink">
            Why these were added
          </h3>
          <ul className="flex flex-col gap-1.5">
            {Object.entries(tier.justifications).map(([component, why]) => (
              <li key={component} className="text-sm text-ink-2">
                <span className="font-mono text-xs text-ink-3">{component}</span>{" "}
                — {why}
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* ── what was deliberately left out ──
           The differentiator: an architecture that quietly omits a CDN looks
           identical to one that never considered it. */}
      {plan.excluded_with_reason.length > 0 && (
        <section className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-4">
          <h3 className="text-sm font-semibold text-emerald-900">
            Left out on purpose
          </h3>
          <ul className="mt-2 flex flex-col gap-1.5">
            {plan.excluded_with_reason.map((line) => (
              <li key={line} className="text-sm leading-relaxed text-emerald-900/90">
                {line}
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* ── recovery objectives ── */}
      <section className="rounded-xl border border-line bg-surface p-4">
        <h3 className="text-sm font-semibold text-ink">If something fails</h3>
        <div className="mt-2 grid gap-x-8 sm:grid-cols-2">
          <Row label="zone loss — back in" value={tier.rto} />
          <Row label="zone loss — data lost" value={tier.rpo} />
          <Row label="region loss — back in" value={tier.region_rto} />
          <Row label="region loss — data lost" value={tier.region_rpo} />
        </div>
        {tier.gives_up.length > 0 && (
          <ul className="mt-3 flex flex-col gap-1.5 border-t border-line pt-3">
            {tier.gives_up.map((gap) => (
              <li key={gap} className="text-sm text-ink-2">{gap}</li>
            ))}
          </ul>
        )}
      </section>

      {/* ── obligations, by lookup ── */}
      {plan.compliance_notes.length > 0 && (
        <section className="flex flex-col gap-3">
          <h3 className="text-sm font-semibold text-ink">
            What applies to you
          </h3>
          {plan.compliance_notes.map((note) => (
            <div
              key={note.regulation}
              className="rounded-xl border border-line bg-surface p-4"
            >
              <div className="text-sm font-semibold text-ink">
                {note.regulation}
              </div>
              <p className="mt-1 text-sm text-ink-2">{note.obligation}</p>
              <p className="mt-2 text-sm text-ink">
                <span className="text-xs uppercase tracking-wide text-ink-3">
                  satisfied by{" "}
                </span>
                {note.control}
              </p>
            </div>
          ))}
        </section>
      )}

      {/* ── assumptions, each with the question that replaces it ── */}
      {plan.assumed_fields.length > 0 && (
        <section className="rounded-xl border border-amber-200 bg-amber-50/60 p-4">
          <h3 className="text-sm font-semibold text-amber-900">
            We had to assume {plan.assumed_fields.length}{" "}
            {plan.assumed_fields.length === 1 ? "thing" : "things"}
          </h3>
          <ul className="mt-2 flex flex-col gap-2">
            {plan.assumed_fields.map((a) => (
              <li key={a.field} className="text-sm text-amber-900/90">
                <span className="font-mono text-xs">{a.field}</span> ={" "}
                <span className="font-mono text-xs">{String(a.assumption)}</span>
                <div className="text-amber-900/70">{a.question}</div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* ── budget ── */}
      {plan.unspent_budget && (
        <section className="rounded-xl border border-line bg-surface p-4">
          <h3 className="text-sm font-semibold text-ink">
            {money(plan.unspent_budget.amount_usd)} unspent
          </h3>
          <p className="mt-1 text-sm leading-relaxed text-ink-2">
            {plan.unspent_budget.note}
          </p>
        </section>
      )}
      {plan.over_budget_note && (
        <section className="rounded-xl border border-amber-300 bg-amber-50 p-4">
          <p className="text-sm font-medium text-amber-900">{plan.over_budget_note}</p>
        </section>
      )}

      {/* ── the design that does not qualify ── */}
      {plan.below_requirements_panel && (
        <section className="rounded-xl border border-line bg-sunk">
          <button
            type="button"
            onClick={() => setShowBelow((v) => !v)}
            aria-expanded={showBelow}
            className="flex w-full items-center justify-between px-4 py-3 text-left"
          >
            <span className="text-sm font-medium text-ink-2">
              {plan.below_requirements_panel.label}
            </span>
            <span className="font-mono text-xs text-ink-3">
              {showBelow ? "hide" : "show"}
            </span>
          </button>
          {showBelow && (
            <div className="border-t border-line px-4 py-3">
              <ul className="flex flex-col gap-1.5">
                {plan.below_requirements_panel.violations.map((v) => (
                  <li key={v} className="text-sm text-ink-2">
                    It {v}
                  </li>
                ))}
              </ul>
              <p className="mt-3 text-sm text-ink-3">
                {plan.below_requirements_panel.note}
              </p>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
