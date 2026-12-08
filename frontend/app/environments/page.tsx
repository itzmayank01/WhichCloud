"use client";

import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Icon } from "@iconify/react";
import {
  iacApi,
  type IacEnvironmentConfig,
  type IacEnvironmentRecord,
} from "@/lib/api";
import { formatCurrency } from "@/lib/currency";
import { TerraformLogo } from "@/components/Logo";

/*
 * WHAT THIS PAGE IS FOR.
 *
 * It used to be a submitted assignment: a course name, a project ID, and a
 * roll number in the corner of a production page, wrapped around a wall of
 * invented infrastructure. "Active Cloud Resources" listed VPC ids and RDS
 * endpoints that do not exist. A DORA bar reported a deployment frequency
 * and an MTTR belonging to nobody. "Terraform Apply", "Rollback", "Detect
 * Drift" and a chaos lab all wrote confident logs about infrastructure that
 * was never created. A visitor could read every word of it and come away
 * believing something was running.
 *
 * None of that could be made true without a connected cloud account, and
 * the account flow already lives at /connect. So the page keeps only what
 * is real -- the Terraform modules in terraform/, which genuinely build
 * this stack, and the catalogue prices behind each environment's cost --
 * and answers the question those two things can honestly answer:
 *
 *     "An estimate prices one environment. I have to run three.
 *      What does that cost me, and where can I get it back?"
 *
 * Nobody else answers it. Every estimator on the market prices production
 * and stops, and then the bill arrives with dev and staging on it too.
 */

const HOURS_PER_WEEK = 168;

/** Promotion order, not alphabetical and not whatever the API returns. */
const STAGE_RANK: Record<string, number> = { dev: 0, staging: 1, prod: 2 };
const rank = (name: string) => STAGE_RANK[name] ?? 9;

const STAGE_LABEL: Record<string, string> = {
  dev: "Development",
  staging: "Staging",
  prod: "Production",
};

const usd = (n: number, decimals = 2) => formatCurrency(n, "USD", decimals);
const usd0 = (n: number) => formatCurrency(n, "USD", 0);

/*
 * The fallback the page renders before the API answers, and keeps if the
 * backend is asleep. It is the same blueprint the service seeds, copied
 * field for field -- the previous copy had drifted (t3.micro for t4g.small,
 * the staging and prod CIDRs swapped, three costs that matched nothing),
 * so the page contradicted itself depending on whether the fetch landed.
 */
const BLUEPRINT: IacEnvironmentRecord[] = [
  {
    name: "dev",
    status: "HEALTHY",
    active_version: "v1.0.0",
    is_locked: false,
    parameters: {
      name: "dev",
      cloud_provider: "aws",
      region: "ap-south-1",
      vpc_cidr: "10.0.0.0/16",
      availability_zones: ["ap-south-1a", "ap-south-1b"],
      enable_nat_gateway: true,
      single_nat_gateway: true,
      instance_type: "t4g.small",
      min_capacity: 1,
      max_capacity: 2,
      desired_capacity: 1,
      db_instance_class: "db.t4g.micro",
      db_allocated_storage: 20,
      db_multi_az: false,
      db_read_replica_count: 0,
      db_backup_retention_period: 1,
      db_deletion_protection: false,
      cache_node_type: "cache.t4g.micro",
      num_cache_nodes: 1,
      cache_automatic_failover: false,
      s3_versioning_status: "Suspended",
      monthly_estimated_cost: 48.5,
      cost_breakdown: { compute: 14.8, database: 16.5, networking: 12.0, cache: 4.2, storage: 1.0 },
    },
    live_resources: {},
    last_deployed_at: "",
    created_at: "",
    updated_at: "",
  },
  {
    name: "staging",
    status: "HEALTHY",
    active_version: "v1.0.0",
    is_locked: false,
    parameters: {
      name: "staging",
      cloud_provider: "aws",
      region: "ap-south-1",
      vpc_cidr: "10.2.0.0/16",
      availability_zones: ["ap-south-1a", "ap-south-1b"],
      enable_nat_gateway: true,
      single_nat_gateway: true,
      instance_type: "t4g.medium",
      min_capacity: 2,
      max_capacity: 4,
      desired_capacity: 2,
      db_instance_class: "db.t4g.small",
      db_allocated_storage: 50,
      db_multi_az: true,
      db_read_replica_count: 1,
      db_backup_retention_period: 7,
      db_deletion_protection: false,
      cache_node_type: "cache.t4g.small",
      num_cache_nodes: 2,
      cache_automatic_failover: true,
      s3_versioning_status: "Enabled",
      monthly_estimated_cost: 215.8,
      cost_breakdown: { compute: 59.2, database: 78.4, networking: 34.0, cache: 38.2, storage: 6.0 },
    },
    live_resources: {},
    last_deployed_at: "",
    created_at: "",
    updated_at: "",
  },
  {
    name: "prod",
    status: "HEALTHY",
    active_version: "v1.0.0",
    is_locked: false,
    parameters: {
      name: "prod",
      cloud_provider: "aws",
      region: "ap-south-1",
      vpc_cidr: "10.1.0.0/16",
      availability_zones: ["ap-south-1a", "ap-south-1b", "ap-south-1c"],
      enable_nat_gateway: true,
      single_nat_gateway: false,
      instance_type: "c6g.xlarge",
      min_capacity: 3,
      max_capacity: 12,
      desired_capacity: 3,
      db_instance_class: "db.m6g.large",
      db_allocated_storage: 100,
      db_multi_az: true,
      db_read_replica_count: 2,
      db_backup_retention_period: 30,
      db_deletion_protection: true,
      cache_node_type: "cache.m6g.large",
      num_cache_nodes: 3,
      cache_automatic_failover: true,
      s3_versioning_status: "Enabled",
      monthly_estimated_cost: 684.2,
      cost_breakdown: { compute: 284.0, database: 242.0, networking: 78.2, cache: 64.0, storage: 16.0 },
    },
    live_resources: {},
    last_deployed_at: "",
    created_at: "",
    updated_at: "",
  },
];

/*
 * Every row reads the environment's real parameters. The table this
 * replaces was hardcoded, and had drifted far enough from the data above it
 * that the same page showed two different costs for staging, two different
 * dev-to-prod ratios, and read replica counts that matched neither. A
 * derived row cannot disagree with the card it sits under.
 *
 * The "why" is the part a reader cannot look up: anyone can see that dev
 * uses a smaller instance. What they want to know is which cuts are safe.
 */
const ROWS: {
  label: string;
  why: string;
  value: (p: IacEnvironmentConfig) => string;
  flag?: (p: IacEnvironmentConfig) => "spend" | "save" | null;
}[] = [
  {
    label: "Network range",
    why: "Separate CIDRs so a misrouted dev service cannot reach production data.",
    value: (p) => p.vpc_cidr,
  },
  {
    label: "Availability zones",
    why: "A zone outage should not take production with it. Dev can wait for AWS.",
    value: (p) => `${p.availability_zones.length}`,
  },
  {
    label: "NAT gateways",
    why: "Roughly $32/mo each before a byte moves. One shared gateway is a single point of failure you can accept below production.",
    value: (p) =>
      !p.enable_nat_gateway
        ? "none"
        : p.single_nat_gateway
        ? "1, shared"
        : `${p.availability_zones.length}, one per zone`,
  },
  {
    label: "App instance",
    why: "Burstable ARM is fine for work that is idle most of the day; production needs CPU it is guaranteed to get.",
    value: (p) => p.instance_type,
  },
  {
    label: "Instances running",
    why: "What you pay for at rest, and the ceiling autoscaling may take you to.",
    value: (p) => `${p.desired_capacity} now, up to ${p.max_capacity}`,
  },
  {
    label: "Database",
    why: "Sized for the data you keep, not the traffic you serve — a dev copy is usually a fraction of production.",
    value: (p) => p.db_instance_class,
  },
  {
    label: "Standby replica",
    why: "A synchronous standby roughly doubles the database bill, and a Multi-AZ instance cannot be stopped overnight. Worth it in production; rarely worth it below.",
    value: (p) => (p.db_multi_az ? "yes, Multi-AZ" : "no"),
    flag: (p) => (p.db_multi_az && p.name !== "prod" ? "spend" : null),
  },
  {
    label: "Read replicas",
    why: "Only earn their cost where reads actually compete with writes.",
    value: (p) => `${p.db_read_replica_count}`,
  },
  {
    label: "Backup retention",
    why: "Snapshot storage is cheap; the recovery window is the real decision.",
    value: (p) => `${p.db_backup_retention_period} day${p.db_backup_retention_period === 1 ? "" : "s"}`,
  },
  {
    label: "Delete protection",
    why: "The one line that stops a stray terraform destroy from ending the company.",
    value: (p) => (p.db_deletion_protection ? "on" : "off"),
    flag: (p) => (p.name === "prod" && !p.db_deletion_protection ? "spend" : null),
  },
  {
    label: "Cache",
    why: "ElastiCache bills per node per hour and cannot be stopped — only resized or removed.",
    value: (p) => `${p.num_cache_nodes} × ${p.cache_node_type}`,
  },
  {
    label: "Monthly cost",
    why: "AWS list price for ap-south-1, from the same catalogue the estimator uses.",
    value: (p) => usd(p.monthly_estimated_cost),
  },
];

export default function EnvironmentsPage() {
  const [environments, setEnvironments] = useState<IacEnvironmentRecord[]>(BLUEPRINT);
  const [selectedEnvName, setSelectedEnvName] = useState("dev");
  const [tfFiles, setTfFiles] = useState<Record<string, string>>({});
  /* "Loading…" that never resolves is the worst thing a panel can say, and
     this one said it for months: the module tree was missing from the
     deployed image, so the fetch 404'd and nothing ever replaced the
     placeholder. Fixed in the image, but the panel still has to be able to
     admit it when the request does not come back. */
  const [tfError, setTfError] = useState<string | null>(null);
  const [selectedTfFile, setSelectedTfFile] = useState("terraform.tfvars");
  const [hoursPerWeek, setHoursPerWeek] = useState(50);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    iacApi
      .getEnvironments(controller.signal)
      .then((envs) => {
        if (envs && envs.length > 0) setEnvironments(envs);
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          console.warn("Showing the seeded blueprint while the catalog service wakes:", err);
        }
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!selectedEnvName) return;
    const controller = new AbortController();
    iacApi
      .getTerraformFiles(selectedEnvName, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        const files = res.files || {};
        setTfFiles(files);
        setTfError(Object.keys(files).length === 0 ? "empty" : null);
        if (!files[selectedTfFile]) {
          setSelectedTfFile(Object.keys(files)[0] ?? "terraform.tfvars");
        }
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        console.error("Could not fetch Terraform files", err);
        setTfError(err instanceof Error ? err.message : String(err));
      });
    return () => controller.abort();
    // selectedTfFile is read, not tracked: changing the open file must not refetch.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedEnvName]);

  const ordered = useMemo(
    () => [...environments].sort((a, b) => rank(a.name) - rank(b.name)),
    [environments],
  );

  const totals = useMemo(() => {
    const total = ordered.reduce((s, e) => s + e.parameters.monthly_estimated_cost, 0);
    const prod = ordered.find((e) => e.name === "prod");
    const prodCost = prod?.parameters.monthly_estimated_cost ?? 0;
    const belowProd = total - prodCost;
    return {
      total,
      prodCost,
      belowProd,
      overheadPct: prodCost > 0 ? Math.round((belowProd / prodCost) * 100) : 0,
    };
  }, [ordered]);

  /*
   * The saving is the hours you do not pay for, and only on the resources
   * AWS will actually stop and restart: an Auto Scaling group on a schedule,
   * and a single-AZ RDS instance. Storage, NAT gateways, load balancers and
   * ElastiCache keep billing while the instances are down, so they are left
   * out rather than rounded in -- an overstated saving is worse than none.
   */
  const schedule = useMemo(() => {
    const idleShare = 1 - hoursPerWeek / HOURS_PER_WEEK;
    const rows = ordered
      .filter((e) => e.name !== "prod")
      .map((env) => {
        const b = env.parameters.cost_breakdown || {};
        const compute = b.compute ?? 0;
        const database = b.database ?? 0;
        const dbStoppable = !env.parameters.db_multi_az;
        const stoppable = compute + (dbStoppable ? database : 0);
        return {
          env,
          compute,
          database,
          dbStoppable,
          stoppable,
          alwaysOn: env.parameters.monthly_estimated_cost - stoppable,
          saving: stoppable * idleShare,
        };
      });
    return {
      rows,
      saving: rows.reduce((s, r) => s + r.saving, 0),
      blocked: rows.filter((r) => !r.dbStoppable),
    };
  }, [ordered, hoursPerWeek]);

  const runCommand = `cd terraform/environments/${selectedEnvName}\nterraform init\nterraform plan`;

  /* Blanking the open file here rather than in the fetch effect: the panel
     must not show dev's tfvars under a prod heading while the next request
     is in flight, and doing it on the click keeps the effect to one job. */
  const selectEnvironment = (name: string) => {
    if (name === selectedEnvName) return;
    setTfFiles({});
    setTfError(null);
    setSelectedEnvName(name);
  };

  const copyRunCommand = async () => {
    try {
      await navigator.clipboard.writeText(runCommand);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  return (
    <main className="mx-auto max-w-6xl px-4 py-10 md:px-6">
      {/* ── What this is, and what it costs ───────────────────────────── */}
      <header className="flex flex-col gap-6 border-b border-line pb-8 md:flex-row md:items-end md:justify-between">
        <div className="max-w-2xl">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-accent-line bg-accent-wash px-2.5 py-1 font-mono text-[10.5px] font-semibold uppercase tracking-[0.12em] text-accent">
            <TerraformLogo className="h-3 w-3" />
            Reference blueprint
          </span>

          <h1 className="mt-3 text-balance text-[clamp(1.6rem,3.2vw,2.1rem)] font-semibold leading-[1.1] tracking-[-0.025em] text-ink">
            An estimate prices one environment. You have to run three.
          </h1>

          <p className="mt-3 text-[13.5px] leading-relaxed text-ink-2">
            Dev and staging never appear in a cost estimate, and always appear on the
            bill. This is a complete AWS web stack sized three ways — what each one
            costs, which cuts are safe to make below production, and the Terraform
            that builds all three from the same modules.
          </p>

          <p className="mt-2.5 text-[12px] leading-relaxed text-ink-3">
            Worked example priced from WhichCloud&apos;s AWS catalogue for ap-south-1. It is
            not a reading of your account and nothing here is deployed.{" "}
            <Link href="/estimate" className="text-accent underline-offset-2 hover:underline">
              Price your own architecture
            </Link>{" "}
            to get these numbers for the app you are actually building.
          </p>
        </div>

        <div className="shrink-0 rounded-xl border border-line bg-surface px-5 py-4 md:text-right">
          <div className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.13em] text-ink-3">
            All three, per month
          </div>
          <div className="mt-1.5 text-[2rem] font-semibold leading-none tracking-[-0.03em] text-ink">
            {usd0(totals.total)}
          </div>
          <div className="mt-2 text-[12px] text-ink-2">
            {usd0(totals.prodCost)} production
            <span className="text-ink-3"> + </span>
            {usd0(totals.belowProd)} below it
          </div>
        </div>
      </header>

      {/* ── The number people get wrong ───────────────────────────────── */}
      <section className="mt-8">
        <div className="grid grid-cols-1 gap-4 [&>*]:min-w-0 md:grid-cols-3">
          {ordered.map((env) => {
            const p = env.parameters;
            const share = totals.total > 0 ? (p.monthly_estimated_cost / totals.total) * 100 : 0;
            const isProd = env.name === "prod";
            const isSelected = env.name === selectedEnvName;

            return (
              <button
                key={env.name}
                type="button"
                onClick={() => selectEnvironment(env.name)}
                aria-pressed={isSelected}
                className={`rounded-xl border p-4 text-left transition-colors ${
                  isSelected
                    ? "border-accent-line bg-accent-wash"
                    : "border-line bg-surface hover:border-line-strong"
                }`}
              >
                <div className="flex items-baseline justify-between gap-2">
                  <h2 className="text-[13.5px] font-semibold text-ink">
                    {STAGE_LABEL[env.name] ?? env.name}
                  </h2>
                  <span className="font-mono text-[11px] text-ink-3">{Math.round(share)}%</span>
                </div>

                <div className="mt-2 text-[1.5rem] font-semibold leading-none tracking-[-0.02em] text-ink">
                  {usd(p.monthly_estimated_cost)}
                  <span className="ml-1 text-[12px] font-normal text-ink-3">/mo</span>
                </div>

                <div className="mt-3 h-1 w-full overflow-hidden rounded-full bg-sunk">
                  <div
                    className={`h-full rounded-full ${isProd ? "bg-spend" : "bg-accent"}`}
                    style={{ width: `${share}%` }}
                  />
                </div>

                <dl className="mt-3 space-y-1 text-[12px] text-ink-2">
                  <div className="flex items-center justify-between gap-3">
                    <dt className="text-ink-3">Compute</dt>
                    <dd className="truncate font-mono text-[11.5px]">
                      {p.desired_capacity} × {p.instance_type}
                    </dd>
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <dt className="text-ink-3">Database</dt>
                    <dd className="truncate font-mono text-[11.5px]">
                      {p.db_instance_class}
                      {p.db_multi_az ? " ×2" : ""}
                    </dd>
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <dt className="text-ink-3">Zones</dt>
                    <dd className="font-mono text-[11.5px]">{p.availability_zones.length}</dd>
                  </div>
                </dl>
              </button>
            );
          })}
        </div>

        <p className="mt-4 text-[13px] leading-relaxed text-ink-2">
          Production is {usd0(totals.prodCost)} a month. Dev and staging add{" "}
          <strong className="font-semibold text-ink">{usd0(totals.belowProd)}</strong> on top —
          another <strong className="font-semibold text-ink">{totals.overheadPct}%</strong>{" "}
          for environments that serve no customers. That is the part an estimate
          leaves out, and it is{" "}
          <strong className="font-semibold text-ink">{usd0(totals.belowProd * 12)}</strong> a year.
        </p>
      </section>

      {/* ── The lever that actually works ─────────────────────────────── */}
      <section className="mt-10 rounded-xl border border-line bg-surface p-5 md:p-6">
        <div className="flex flex-col gap-1">
          <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-ink">
            Nobody uses dev at 3am. You pay for it anyway.
          </h2>
          <p className="max-w-3xl text-[13px] leading-relaxed text-ink-2">
            A full week is {HOURS_PER_WEEK} hours. If your team touches dev and staging
            during working hours, everything outside those hours is rent on an idle
            machine. AWS will stop an Auto Scaling group on a schedule and start it
            again before work.
          </p>
        </div>

        <div className="mt-6 grid items-start gap-6 [&>*]:min-w-0 lg:grid-cols-[minmax(0,1fr)_280px]">
          <div>
            <label htmlFor="hours" className="flex flex-wrap items-baseline justify-between gap-2">
              <span className="text-[12.5px] font-medium text-ink">
                Hours a week dev and staging are up
              </span>
              <span className="font-mono text-[12.5px] font-semibold text-accent">
                {hoursPerWeek} h
                <span className="ml-1.5 font-normal text-ink-3">
                  ({Math.round((hoursPerWeek / HOURS_PER_WEEK) * 100)}% of the week)
                </span>
              </span>
            </label>

            <input
              id="hours"
              type="range"
              min={10}
              max={HOURS_PER_WEEK}
              step={1}
              value={hoursPerWeek}
              onChange={(e) => setHoursPerWeek(Number(e.target.value))}
              className="mt-3 w-full accent-[var(--accent)]"
            />

            <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-ink-3">
              <button
                type="button"
                onClick={() => setHoursPerWeek(45)}
                className="underline-offset-2 hover:text-ink hover:underline"
              >
                9–6, weekdays (45h)
              </button>
              <button
                type="button"
                onClick={() => setHoursPerWeek(60)}
                className="underline-offset-2 hover:text-ink hover:underline"
              >
                8–8, weekdays (60h)
              </button>
              <button
                type="button"
                onClick={() => setHoursPerWeek(HOURS_PER_WEEK)}
                className="underline-offset-2 hover:text-ink hover:underline"
              >
                Always on (168h)
              </button>
            </div>

            <div className="mt-5 space-y-2.5">
              {schedule.rows.map((r) => (
                <div
                  key={r.env.name}
                  className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-b border-line/60 pb-2.5 text-[12.5px] last:border-0"
                >
                  <div className="min-w-0">
                    <span className="font-medium text-ink">
                      {STAGE_LABEL[r.env.name] ?? r.env.name}
                    </span>
                    <span className="ml-2 text-ink-3">
                      {usd(r.stoppable)} stoppable
                      {r.alwaysOn > 0 ? ` · ${usd(r.alwaysOn)} always on` : ""}
                    </span>
                  </div>
                  {/* At 168h there is nothing to save, and "−$0.00" in the
                      saving colour reads as a result rather than as none. */}
                  {r.saving < 0.005 ? (
                    <span className="font-mono text-ink-3">nothing to save</span>
                  ) : (
                    <span className="font-mono font-semibold text-save">−{usd(r.saving)}/mo</span>
                  )}
                </div>
              ))}
            </div>

            {schedule.blocked.length > 0 && (
              <div className="mt-5 rounded-lg border border-line border-l-2 border-l-caution bg-caution-wash px-3.5 py-3">
                <p className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.13em] text-caution">
                  One setting is costing you twice
                </p>
                <p className="mt-1.5 text-[12.5px] leading-relaxed text-ink-2">
                  {schedule.blocked.map((r) => STAGE_LABEL[r.env.name] ?? r.env.name).join(" and ")}{" "}
                  runs a Multi-AZ database. That standby roughly doubles the{" "}
                  {usd(schedule.blocked.reduce((s, r) => s + r.database, 0))} database line, and AWS
                  will not let you stop a Multi-AZ instance — so it is also the one piece of
                  this bill a schedule cannot touch. If you are testing failover, keep it. If
                  you are testing your app, you are paying twice for neither.
                </p>
              </div>
            )}
          </div>

          <div className="rounded-xl border border-accent-line bg-accent-wash p-4">
            <div className="font-mono text-[10.5px] font-semibold uppercase tracking-[0.13em] text-accent">
              You stop paying
            </div>
            <div className="mt-2 text-[1.9rem] font-semibold leading-none tracking-[-0.03em] text-ink">
              {usd0(schedule.saving * 12)}
              <span className="ml-1 text-[12px] font-normal text-ink-3">/yr</span>
            </div>
            <div className="mt-1.5 text-[12.5px] text-ink-2">
              {usd(schedule.saving)} a month, or{" "}
              {totals.total > 0 ? Math.round((schedule.saving / totals.total) * 100) : 0}% of the
              whole bill.
            </div>
            <p className="mt-3 border-t border-accent-line pt-3 text-[11.5px] leading-relaxed text-ink-3">
              Counts Auto Scaling compute and single-AZ databases only. Storage, NAT
              gateways, load balancers and ElastiCache keep billing while instances are
              stopped, so they are excluded. A stopped RDS instance restarts itself after
              seven days — a nightly schedule never reaches that.
            </p>
          </div>
        </div>
      </section>

      {/* ── What differs, and which cuts are safe ─────────────────────── */}
      <section className="mt-10">
        <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-ink">
          What changes between them
        </h2>
        <p className="mt-1 max-w-3xl text-[13px] leading-relaxed text-ink-2">
          Same Terraform modules, one variables file each. Anyone can see that dev uses a
          smaller instance; the useful part is which cuts are safe to make and which ones
          you will regret at 2am.
        </p>

        <div className="mt-4 overflow-x-auto rounded-xl border border-line">
          <table className="w-full min-w-[640px] border-collapse text-left text-[12.5px]">
            <thead>
              <tr className="border-b border-line bg-sunk">
                <th className="px-4 py-2.5 font-mono text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-3">
                  Setting
                </th>
                {ordered.map((env) => (
                  <th
                    key={env.name}
                    className="px-4 py-2.5 font-mono text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-3"
                  >
                    {STAGE_LABEL[env.name] ?? env.name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {ROWS.map((row, i) => (
                <tr
                  key={row.label}
                  className={i < ROWS.length - 1 ? "border-b border-line/60" : "bg-sunk/50"}
                >
                  <td className="max-w-[260px] px-4 py-3 align-top">
                    <div className="font-medium text-ink">{row.label}</div>
                    <div className="mt-0.5 text-[11.5px] leading-relaxed text-ink-3">{row.why}</div>
                  </td>
                  {ordered.map((env) => {
                    const flag = row.flag?.(env.parameters) ?? null;
                    return (
                      <td
                        key={env.name}
                        className={`whitespace-nowrap px-4 py-3 align-top font-mono text-[12px] ${
                          flag === "spend"
                            ? "font-semibold text-spend"
                            : flag === "save"
                            ? "font-semibold text-save"
                            : "text-ink-2"
                        }`}
                      >
                        {row.value(env.parameters)}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* ── The part you can actually take away ───────────────────────── */}
      <section className="mt-10">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-ink">
              Take the Terraform
            </h2>
            <p className="mt-1 max-w-2xl text-[13px] leading-relaxed text-ink-2">
              Five reusable modules — VPC, compute, database, storage and cache, monitoring —
              plus one variables file per environment. The download is the real tree, not a
              snippet: clone it, change the region, run it.
            </p>
          </div>
          <a
            href={iacApi.getDownloadUrl(selectedEnvName)}
            download
            className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-accent px-3.5 py-2 text-[12.5px] font-semibold text-canvas transition-opacity hover:opacity-90"
          >
            <Icon icon="lucide:download" className="h-3.5 w-3.5" />
            Download {selectedEnvName} + modules
          </a>
        </div>

        <div className="mt-4 overflow-hidden rounded-xl border border-line">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-line bg-sunk px-4 py-2.5">
            <div
              role="group"
              aria-label="Environment"
              className="flex items-center gap-1 rounded-lg border border-line bg-canvas p-0.5"
            >
              {ordered.map((env) => (
                <button
                  key={env.name}
                  type="button"
                  onClick={() => selectEnvironment(env.name)}
                  aria-pressed={env.name === selectedEnvName}
                  className={`rounded-md px-2.5 py-1 font-mono text-[11.5px] font-medium transition-colors ${
                    env.name === selectedEnvName
                      ? "bg-accent text-canvas"
                      : "text-ink-2 hover:text-ink"
                  }`}
                >
                  {env.name}
                </button>
              ))}
            </div>

            <span className="font-mono text-[11.5px] text-ink-3">
              terraform/environments/{selectedEnvName}/
            </span>
          </div>

          <div className="flex flex-col md:flex-row">
            <div className="flex shrink-0 gap-1 overflow-x-auto border-b border-line p-2 md:w-48 md:flex-col md:gap-0.5 md:overflow-visible md:border-b-0 md:border-r">
              {Object.keys(tfFiles).length === 0 ? (
                <div className="px-2 py-1.5 font-mono text-[11.5px] text-ink-3">
                  {tfError ? "unavailable" : "Loading…"}
                </div>
              ) : (
                Object.keys(tfFiles)
                  .sort()
                  .map((fname) => (
                    <button
                      key={fname}
                      type="button"
                      onClick={() => setSelectedTfFile(fname)}
                      className={`shrink-0 whitespace-nowrap rounded-md px-2.5 py-1.5 text-left font-mono text-[11.5px] transition-colors ${
                        selectedTfFile === fname
                          ? "bg-accent-wash font-medium text-accent"
                          : "text-ink-2 hover:bg-sunk hover:text-ink"
                      }`}
                    >
                      {fname}
                    </button>
                  ))
              )}
            </div>

            {tfError ? (
              <div className="min-w-0 flex-1 bg-sunk p-4 text-[12.5px] leading-relaxed text-ink-2">
                <p className="font-medium text-ink">The module tree did not load.</p>
                <p className="mt-1 text-ink-3">
                  The service that serves these files did not answer. The download button
                  above goes straight to it, so it is worth a try; otherwise the same
                  modules are in the repository under{" "}
                  <code className="font-mono text-[11.5px]">terraform/</code>.
                </p>
              </div>
            ) : (
              <pre className="max-h-[420px] min-w-0 flex-1 overflow-auto bg-sunk p-4 font-mono text-[11.5px] leading-relaxed text-ink-2">
                {tfFiles[selectedTfFile] ?? "Loading…"}
              </pre>
            )}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line bg-canvas px-4 py-3">
            <code className="min-w-0 flex-1 overflow-x-auto whitespace-pre font-mono text-[11.5px] leading-relaxed text-ink-3">
              {runCommand}
            </code>
            <button
              type="button"
              onClick={copyRunCommand}
              className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-line px-2.5 py-1.5 text-[11.5px] font-medium text-ink-2 transition-colors hover:text-ink"
            >
              <Icon
                icon={copied ? "lucide:check" : "lucide:copy"}
                className={`h-3.5 w-3.5 ${copied ? "text-save" : ""}`}
              />
              {copied ? "Copied" : "Copy"}
            </button>
          </div>
        </div>
      </section>

      {/* ── Where to go with your own app ─────────────────────────────── */}
      <section className="mt-10 grid gap-3 border-t border-line pt-8 [&>*]:min-w-0 md:grid-cols-3">
        {[
          {
            href: "/estimate",
            icon: "lucide:pencil-line",
            title: "Price your own app",
            body: "Describe what you are building and get this costed against AWS, Azure and Google side by side.",
          },
          {
            href: "/terraform",
            icon: "lucide:file-code-2",
            title: "Generate your Terraform",
            body: "Turn your own estimate into a deployable module tree instead of this worked example.",
          },
          {
            href: "/connect",
            icon: "lucide:plug",
            title: "Read your real bill",
            body: "Connect an account to see what is actually running, including the environments nobody remembers.",
          },
        ].map((card) => (
          <Link
            key={card.href}
            href={card.href}
            className="group rounded-xl border border-line bg-surface p-4 transition-colors hover:border-accent-line"
          >
            <Icon icon={card.icon} className="h-4 w-4 text-accent" />
            <div className="mt-2 flex items-center gap-1 text-[13px] font-semibold text-ink">
              {card.title}
              <span
                aria-hidden
                className="translate-x-0 text-ink-3 transition-transform group-hover:translate-x-0.5"
              >
                →
              </span>
            </div>
            <p className="mt-1 text-[12px] leading-relaxed text-ink-2">{card.body}</p>
          </Link>
        ))}
      </section>
    </main>
  );
}
