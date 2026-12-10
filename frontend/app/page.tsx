import { Suspense } from "react";
import Link from "next/link";
import { CloudArchitectures } from "@/components/landing/CloudArchitectures";
import { ShowcaseDiagram } from "@/components/landing/ShowcaseDiagram";
import { PriceTicker } from "@/components/PriceTicker";
import { Reveal } from "@/components/landing/Reveal";
import { CountUp } from "@/components/landing/CountUp";
import { AskDemoSection } from "@/components/landing/AskDemoSection";
import { PipelineSection } from "@/components/landing/PipelineSection";
import { HeroPrompt } from "@/components/landing/HeroPrompt";
import { HeroShowcaseSection } from "@/components/landing/HeroShowcaseSection";
import { ShimmerBlock } from "@/components/ui/ShimmerBlock";
import { JingleBells } from "@/components/seasonal/JingleBells";
import { WinterScene } from "@/components/seasonal/WinterScene";
import { AskBadge, ChartBadge } from "@/components/landing/Badges";
import { Provenance } from "@/components/landing/Provenance";
import {
  FeatureBlock,
  Footer,
  ProviderBar,
  Stats,
} from "@/components/landing/Sections";

// 1-day ISR caching on Vercel Edge CDN so visitors get instant sub-50ms loads
export const revalidate = 86400;

/* ── small visuals used inside the feature blocks ── */

function DiffVisual() {
  return (
    <Reveal className="rounded-xl border border-line bg-surface p-5 elev-3">
      <div
        className="reveal-line font-mono text-[13px] uppercase tracking-[0.13em] text-ink-3 font-medium"
        style={{ "--i": 0 } as React.CSSProperties}
      >
        Balanced → Most reliable
      </div>
      <div className="mt-4 space-y-3 font-mono text-[15px]">
        <div
          className="reveal-line diff-flash -mx-2 flex items-baseline justify-between gap-3 rounded px-2"
          style={{ "--i": 1 } as React.CSSProperties}
        >
          <span className="text-ink-2">
            <span className="text-spend">~</span> Database
          </span>
          <CountUp value={121.91} prefix="+" delayMs={220} className="text-spend" />
        </div>
        <div
          className="reveal-line pl-3 text-[13.5px] text-ink-3 font-medium"
          style={{ "--i": 2 } as React.CSSProperties}
        >
          db.t4g.large →{" "}
          <span
            className="sku-new inline-block text-ink-2"
            style={{ "--i": 2 } as React.CSSProperties}
          >
            db.t4g.large:multi-az
          </span>
        </div>
        <div
          className="reveal-line flex items-baseline justify-between gap-3 border-t border-line pt-3"
          style={{ "--i": 3 } as React.CSSProperties}
        >
          <span className="text-ink-3">= Compute, storage, egress, LB</span>
          <span className="text-ink-3">unchanged</span>
        </div>
      </div>
      <div
        className="reveal-line mt-4 rounded-lg bg-caution-wash px-3 py-2.5"
        style={{ "--i": 4 } as React.CSSProperties}
      >
        <div className="font-mono text-[13px] uppercase tracking-[0.12em] text-caution font-medium">
          What you give up on Cheapest
        </div>
        <p className="mt-1.5 text-[15px] leading-relaxed text-ink-2">
          Single instance, so a restart is downtime. Single-zone database.
        </p>
      </div>
    </Reveal>
  );
}

function TerraformVisual() {
  /* Written out a line at a time rather than dropped in whole, so the panel
     reads as a file being generated. The lines are listed here instead of
     inlined in a <pre> because each one needs to carry its own delay. */
  /* Callbacks, not elements. Nothing here is a keyed list React
     reconciles -- it is one static block revealed a line at a time -- and
     holding bare JSX in an array made that ambiguous to read and to lint.
     Each line is rendered inside its own keyed wrapper below. */
  const LINES: (() => React.ReactNode)[] = [
    () => (
      <span className="text-zinc-500"># Graviton, measured 9% cheaper here</span>
    ),
    () => (
      <>
        <span className="text-white">module</span>{" "}
        <span className="text-amber-200">&quot;ecs_service&quot;</span> {"{"}
      </>
    ),
    () => (
      <>
        {"  source           = "}
        <span className="text-amber-200">
          &quot;terraform-aws-modules/ecs/aws&quot;
        </span>
      </>
    ),
    () => (
      <>
        {"  cpu_architecture = "}
        <span className="text-amber-200">&quot;ARM64&quot;</span>
      </>
    ),
    () => (
      <>
        {"  desired_count    = "}
        <span className="text-white">3</span>
      </>
    ),
    () => (
      <>
        {"  min_capacity     = "}
        <span className="text-white">1</span>{" "}
        <span className="text-zinc-500"># scale to zero</span>
      </>
    ),
    () => <>{"}"}</>,
  ];

  return (
    <Reveal className="overflow-hidden rounded-xl border border-line bg-[#12171a] elev-3">
      <div className="flex items-center gap-1.5 border-b border-white/8 px-4 py-2.5">
        <span className="h-2.5 w-2.5 rounded-full bg-white/15" />
        <span className="h-2.5 w-2.5 rounded-full bg-white/15" />
        <span className="h-2.5 w-2.5 rounded-full bg-white/15" />
        <span className="ml-2 font-mono text-[13.5px] text-white/40 font-medium">main.tf</span>
      </div>
      <pre className="overflow-x-auto p-5 font-mono text-[14.5px] leading-[1.75] text-zinc-400">
        {LINES.map((line, i) => (
          <div
            key={i}
            className="reveal-line"
            style={{ "--i": i } as React.CSSProperties}
          >
            {line()}
            {i === LINES.length - 1 && (
              <span
                className="reveal-caret ml-1 inline-block h-[1.05em] w-[0.55ch] translate-y-[0.18em] bg-zinc-500"
                style={{ "--i": LINES.length } as React.CSSProperties}
                aria-hidden
              />
            )}
          </div>
        ))}
      </pre>
    </Reveal>
  );
}

/* Placeholder used while a data-backed section is still being fetched. It
   reserves roughly the height of the real thing so the page does not jump
   when the content lands. */
function Loading({ height }: { height: number }) {
  return <ShimmerBlock height={height} />;
}

/* ─────────────────────────── page ─────────────────────────── */

export default function Home() {
  return (
    <>
      {/* The jingle, on the landing page only and in season only. It
          decides for itself whether to make a sound at all -- see the
          component, which checks the calendar, the decorations switch,
          prefers-reduced-motion and whether this session has already
          heard it. Renders nothing the rest of the year. */}
      <JingleBells />

      {/* hero */}
      <section className="px-6 pt-12 pb-14 text-center sm:pt-16">
        <h1 className="mx-auto max-w-3xl text-balance text-[clamp(2.125rem,4.6vw,3.25rem)] font-semibold leading-[1.05] tracking-[-0.03em]">
          Know what it costs{" "}
          <span className="text-accent">before</span> you build it
        </h1>

        <p className="mx-auto mt-5 max-w-xl text-balance text-[16px] leading-relaxed text-ink-2 sm:text-[17px]">
          Describe your app in a sentence. Get three priced architectures across
          AWS, Azure and Google, with the optimizations that lower the bill.
        </p>

        {/* The sentence the line above asks for, with somewhere to put it.
            This was two links, and the one that said "Price my app" landed
            on a form of six dropdowns -- so the first thing the product did
            with a promise of one sentence was ask for something else. */}
        <HeroPrompt />

        <div className="mt-5 flex flex-wrap items-center justify-center gap-3">
          <Link
            href="/estimate"
            className="text-[14px] font-medium text-ink-2 underline-offset-4 transition-colors hover:text-ink hover:underline"
          >
            Or set the details yourself
          </Link>
          <span className="text-ink-3">·</span>
          <Link
            href="/prices"
            className="text-[14px] font-medium text-ink-2 underline-offset-4 transition-colors hover:text-ink hover:underline"
          >
            Browse prices
          </Link>
        </div>

        {/* The hero's freshness line ("Prices from AWS, Azure and Google ·
            refreshed N days ago") was removed at the user's request.

            Keep in mind what it was doing: it is the only place the landing
            page said how old the catalog is, and it renders that age in
            orange once it grows. It currently reads 85 days because the
            production ingest has never run -- the GitHub Actions workflow
            stops at its WHICHCLOUD_DSN guard. Removing the line hides that;
            it does not change it. The same age is still shown on /prices,
            which is the page the claim actually rests on.

            HeroFreshness is left in the tree (components/landing) so this
            can be put back in one line once the catalog is current, where
            it reads "refreshed 2 days ago" and argues for the product
            rather than against it. */}
      </section>

      {/* the product, as three panels, directly under the hero */}
      <section className="px-6 pb-20">
        <HeroShowcaseSection />
      </section>

      {/* live prices, moving */}
      <PriceTicker />

      {/* priced comparison — the first thing after the hero */}
      <section id="pricing" className="px-6 pb-24 pt-16">
        <div className="mx-auto max-w-6xl">
          <div className="mb-8 max-w-2xl">
            <div className="flex items-center gap-2.5 font-mono text-[13.5px] uppercase tracking-[0.14em] text-accent font-medium">
              <ChartBadge />
              Priced, across three clouds
            </div>
            <h2 className="mt-3 text-balance text-[clamp(1.5rem,2.9vw,2rem)] font-semibold leading-tight tracking-[-0.025em]">
              The same workload, costed on each provider
            </h2>
            <p className="mt-4 text-[16px] leading-relaxed text-ink-2">
              Real figures. Pick a cloud to see its own services and what each
              one costs. Every number is fetched from that provider&apos;s
              published rates.
            </p>
          </div>
          <Suspense fallback={<Loading height={560} />}>
            <CloudArchitectures />
          </Suspense>
        </div>
      </section>

      {/* provider bar — our version of a logo wall */}
      <section className="border-y border-line bg-sunk px-6 py-16">
        <ProviderBar />
      </section>

      {/* the gap */}
      <section className="px-6 py-24">
        <div className="mx-auto max-w-3xl text-center">
          <h2 className="text-balance text-[clamp(1.75rem,3.4vw,2.375rem)] font-semibold leading-[1.08] tracking-[-0.03em]">
            One machine. Three prices.{" "}
            {/* The second half was set in the tertiary ink, which is scaled
                for small print. At heading size it read as faded rather than
                secondary, and it carries the actual point of the sentence. */}
            <span className="text-ink-2">
              Multiply that across every service you run, for a year.
            </span>
          </h2>
          <p className="mx-auto mt-6 max-w-xl text-[18px] leading-relaxed text-ink-2">
            Cost tools tell you what you already spent. This one tells you what
            you would spend, while the decision is still cheap to change.
          </p>
        </div>
      </section>

      {/* architecture, all three clouds */}
      <section id="architecture" className="px-6 pb-24">
        <div className="mx-auto max-w-6xl">
          <div className="mb-8 max-w-2xl">
            <div className="font-mono text-[13.5px] uppercase tracking-[0.14em] text-accent font-medium">
              Architecture
            </div>
            <h2 className="mt-3 text-balance text-[clamp(1.5rem,2.9vw,2rem)] font-semibold leading-tight tracking-[-0.025em]">
              The same system, drawn on all three clouds
            </h2>
            <p className="mt-4 text-[16px] leading-relaxed text-ink-2">
              WhichCloud reads systems like this one: every service, every
              tier, every dependency. It prices each part against live
              provider rates.
            </p>
          </div>

          <ShowcaseDiagram />

        </div>
      </section>

      {/* plain-English intake, playing itself */}
      <section className="border-t border-line bg-canvas px-6 py-24">
        <div className="mx-auto grid max-w-6xl items-center gap-12 [&>*]:min-w-0 lg:grid-cols-2">
          <div>
            <div className="flex items-center gap-2.5 font-mono text-[13.5px] uppercase tracking-[0.14em] text-accent font-medium">
              <AskBadge />
              Plain English
            </div>
            <h2 className="mt-3 text-balance text-[clamp(1.5rem,2.9vw,2rem)] font-semibold leading-tight tracking-[-0.025em]">
              Describe it in a sentence, get it priced
            </h2>
            <p className="mt-4 max-w-md text-[17px] leading-relaxed text-ink-2">
              A reader turns your description into a requirement: workload,
              traffic shape, scale, region. The engine prices that requirement
              against every cloud and shows its working.
            </p>
            <ul className="mt-5 space-y-2.5">
              {[
                "The model reads the request. It never sets a price.",
                "Every figure comes from the provider's published rates",
                "Prefer a form? It is the default, and needs no model at all",
              ].map((b) => (
                <li key={b} className="flex gap-2.5 text-[15.5px] text-ink-2">
                  <span className="mt-[9px] h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />
                  {b}
                </li>
              ))}
            </ul>
            <Link
              href="/estimate"
              className="mt-6 inline-flex items-center gap-2 text-[15px] font-medium text-accent hover:underline"
            >
              Try it on your own app
            </Link>
          </div>
          <Suspense fallback={<Loading height={520} />}>
            <AskDemoSection />
          </Suspense>
        </div>
      </section>

      {/* feature blocks */}
      {/* how the automation actually runs */}
      <section className="border-t border-line px-6 py-24">
        <div className="mx-auto max-w-6xl">
          <div className="mx-auto mb-10 max-w-2xl text-center">
            <div className="font-mono text-[13.5px] uppercase tracking-[0.14em] text-accent font-medium">
              How it works
            </div>
            <h2 className="mt-3 text-balance text-[clamp(1.5rem,2.9vw,2rem)] font-semibold leading-tight tracking-[-0.025em]">
              You write one sentence. It does the rest.
            </h2>
            <p className="mt-4 text-[16px] leading-relaxed text-ink-2">
              Five steps, and you only do the first one. The numbers under each
              step are live, read from the service as this page loaded.
            </p>
          </div>
          <Suspense fallback={<Loading height={240} />}>
            <PipelineSection />
          </Suspense>
        </div>
      </section>

      <section id="optimizations" className="px-6 pb-24">
        <div className="mx-auto flex max-w-6xl flex-col gap-6">
          <FeatureBlock
            eyebrow="Trade-offs"
            title="Know what the extra money actually buys"
            body="Switching options does not just show a bigger number. It shows which line changed, what it changed to, and what stayed the same, plus what the cheaper option gives up."
            bullets={[
              "One upgrade reported as one change, not two events",
              "Every cheap option states its cost in reliability",
            ]}
            tint="bg-sunk"
            reverse
            visual={<DiffVisual />}
          />

          <FeatureBlock
            eyebrow="Infrastructure as code"
            eyebrowIcon="logos:terraform-icon"
            title="Advice you can actually run"
            body="Every recommendation comes out as Terraform built from vetted modules, with the optimizations already applied and a comment explaining why each one is there."
            bullets={[
              "Built from terraform-aws-modules, not generated from scratch",
              "Optimizations applied and annotated",
            ]}
            tint="bg-sunk border border-line"
            visual={<TerraformVisual />}
          />
        </div>
      </section>

      {/* stats band */}
      <section className="bg-[#0d1414] px-6 py-24">
        <Suspense fallback={<Loading height={260} />}>
            <Stats />
          </Suspense>
      </section>

      {/* the working behind the claim the stats band just made */}
      <section id="provenance" className="border-t border-line px-6 py-24">
        <Suspense fallback={<Loading height={620} />}>
          <Provenance />
        </Suspense>
      </section>

      {/* honest limits */}
      <section className="px-6 py-20">
        <div className="mx-auto max-w-2xl text-center">
          <h2 className="font-mono text-[13.5px] uppercase tracking-[0.14em] text-ink-3 font-medium">
            What we don&apos;t do
          </h2>
          <p className="mt-5 text-[17px] leading-relaxed text-ink-2">
            Sizing is a documented heuristic, not measured from your workload.
            Catalog depth is broadest on AWS; GCP and Azure price core compute,
            database, storage and networking and openly flag any unpriced line
            items. Prices are public list rates, with no negotiated discounts.
            Spot rates move continuously, so treat them as indicative. These are
            estimates, not quotes.
          </p>
        </div>
      </section>

      {/* pricing preview */}
      <section className="border-t border-line px-6 py-20 bg-surface/40">
        <div className="mx-auto max-w-5xl text-center">
          <div className="font-mono text-[13.5px] uppercase tracking-[0.14em] text-accent font-medium">
            Plans & ROI
          </div>
          <h2 className="mt-3 text-balance text-[clamp(1.5rem,2.9vw,2rem)] font-semibold tracking-tight">
            Predictable pricing for engineers & growing teams
          </h2>
          <p className="mt-3 text-[16px] text-ink-2 max-w-2xl mx-auto">
            Get started for free, or unlock production multi-module Terraform ZIPs, STS live AWS waste telemetry, and multi-environment drift management.
          </p>

          <div className="mt-10 grid gap-6 sm:grid-cols-3 text-left">
            <div className="rounded-2xl border border-line bg-surface p-6 flex flex-col justify-between">
              <div>
                <span className="font-mono text-[12px] uppercase tracking-wider text-ink-3 font-semibold">Starter</span>
                <div className="mt-2 font-mono text-[28px] font-bold text-ink">$0</div>
                <p className="mt-2 text-[14px] text-ink-2">Free exploration, 3 architecture estimates/mo, catalog index lookup.</p>
              </div>
              <Link href="/estimate" className="mt-6 block text-center rounded-xl border border-line py-2 text-[14px] font-medium text-ink hover:bg-sunk">
                Try Free
              </Link>
            </div>

            <div className="rounded-2xl border-2 border-accent bg-surface p-6 flex flex-col justify-between shadow-lg relative">
              <span className="absolute -top-3 left-1/2 -translate-x-1/2 rounded-full bg-accent px-3 py-0.5 text-[11px] font-bold uppercase tracking-wider text-canvas">
                Most Popular
              </span>
              <div>
                <span className="font-mono text-[12px] uppercase tracking-wider text-accent font-semibold">Pro Engineer</span>
                <div className="mt-2 font-mono text-[28px] font-bold text-ink">$29<span className="text-[14px] text-ink-3 font-normal">/mo</span></div>
                <p className="mt-2 text-[14px] text-ink-2">Unlimited architectures, production Terraform ZIP with KMS/IAM, 1 live AWS account FinOps waste monitor.</p>
              </div>
              <Link href="/pricing" className="mt-6 block text-center rounded-xl bg-accent py-2 text-[14px] font-semibold text-canvas hover:opacity-90">
                View Pro Details
              </Link>
            </div>

            <div className="rounded-2xl border border-line bg-surface p-6 flex flex-col justify-between">
              <div>
                <span className="font-mono text-[12px] uppercase tracking-wider text-ink-3 font-semibold">Team & Scale</span>
                <div className="mt-2 font-mono text-[28px] font-bold text-ink">$99<span className="text-[14px] text-ink-3 font-normal">/mo</span></div>
                <p className="mt-2 text-[14px] text-ink-2">Up to 5 cloud accounts, multi-env IaC drift sync, unlimited saved projects, team workspaces.</p>
              </div>
              <Link href="/pricing" className="mt-6 block text-center rounded-xl border border-line py-2 text-[14px] font-medium text-ink hover:bg-sunk">
                Explore Team
              </Link>
            </div>
          </div>

          <div className="mt-8">
            <Link
              href="/pricing"
              className="inline-flex items-center gap-2 text-[15px] font-medium text-accent hover:underline"
            >
              Compare full feature matrix & calculate your cloud savings →
            </Link>
          </div>
        </div>
      </section>

      {/* final CTA */}
      <section className="border-t border-line px-6 py-24 text-center">
        <h2 className="mx-auto max-w-3xl text-balance text-[clamp(1.75rem,3.6vw,2.5rem)] font-semibold leading-[1.05] tracking-[-0.03em]">
          Price it before you build it
        </h2>
        <div className="mt-9 flex flex-wrap items-center justify-center gap-3">
          <Link
            href="/estimate"
            className="rounded-lg bg-accent px-7 py-3.5 text-[17px] font-medium text-canvas transition-all hover:opacity-90 active:scale-[.98]"
          >
            Price my app
          </Link>
          <Link
            href="/prices"
            className="rounded-lg border border-line-strong bg-surface px-7 py-3.5 text-[17px] font-medium text-ink transition-colors hover:bg-sunk active:bg-line"
          >
            Browse prices
          </Link>
        </div>
        <p className="mt-8 font-mono text-[14.5px] text-ink-3">
          Takes one sentence. Needs no cloud account.
        </p>
      </section>

      {/* A band of winter between the last call to action and the footer,
          in season only -- the component checks the date and the reader's
          switch itself and renders nothing the rest of the year. Here
          rather than anywhere higher because it is openly a picture: it
          gets its own strip, below the product, where it cannot be
          mistaken for part of the interface. */}
      <WinterScene />

      <Footer />
    </>
  );
}
