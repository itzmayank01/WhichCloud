"use client";

import React, { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useAuth } from "@clerk/nextjs";
import { Icon } from "@iconify/react";
import {
  api,
  money,
  ApiError,
  type UpgradePrompt,
  CLOUDS,
  type CloudId,
  type Option,
  type Recommendation,
  type Node as TopoNode,
  type Edge as TopoEdge,
} from "@/lib/api";
import {
  ArchitectureGraph,
  type SelectedNode,
} from "@/components/architecture/ArchitectureGraph";
import { buildFallbackRecommendation } from "@/lib/fallbackRecommendation";
import { Inspector } from "@/components/workspace/Inspector";
import { TerraformLogo, CostReportsIcon } from "@/components/Logo";

interface ArchitectureItem {
  label: string;
  monthly: number;
  sku: string;
}

interface OptionItem {
  label: string;
  monthly: number;
  region: string;
}

const DEFAULT_WORKLOAD =
  "I run operations for a retail chain in India with 40 stores. We want to move our stock and billing system online so staff can use it from any store and head office can see live numbers. Around 300 staff use it daily and we do about 8,000 transactions a day. It must not go down during business hours because billing stops. Budget is around $5000 a month.";

const PRESET_WORKLOADS = [
  {
    id: "retail-40",
    label: "Retail (40 Stores, Billing)",
    badge: "HA Billing",
    text: DEFAULT_WORKLOAD,
  },
  {
    id: "hospital-pune",
    label: "Hospital Group (Pune, 450 Staff)",
    badge: "Healthcare",
    text: "I manage IT for a 3-hospital group in Pune. We want to move patient appointments, records and lab reports online so doctors and front desk can access them from all three sites. About 450 staff use it, roughly 6,000 record lookups a day, with peaks in the morning. Patient data must stay inside India and cannot be lost. Downtime during OPD hours is unacceptable. Budget is about $900 a month.",
  },
  {
    id: "static-studio",
    label: "Static Site (30k Visitors)",
    badge: "Low Cost",
    text: "Marketing site for our design studio. About 30,000 visitors a month, mostly from India. It's just pages and images, no login, no database. We want it cheap.",
  },
  {
    id: "fintech-payment",
    label: "Fintech Gateway (PCI-DSS)",
    badge: "Zero Downtime",
    text: "High security fintech payment gateway in Mumbai, 50,000 daily transactions, PostgreSQL Multi-AZ with read replica, strict VPC isolation, and zero downtime requirement.",
  },
];


/** Cumulative cost accrual across a billing month, with a cursor readout.
 *
 *  Replaces a drawing of a chart. What was here was a fixed bezier path, a
 *  crosshair hard-coded at x=420 and a tooltip pinned at x=260 -- it looked
 *  interactive and could not respond to the pointer at all, which is what
 *  "why doesn't it move" was about.
 *
 *  Both series are the real priced totals for the selected tier, accrued
 *  linearly across the month: day d has spent total * d/days. Linear is a
 *  stated assumption rather than a measurement, and it is the honest one to
 *  make here -- the estimate is a monthly figure, so any day-to-day wobble
 *  drawn on top of it would be invented detail. The second series is the
 *  committed price, which is a real alternative for the same architecture,
 *  rather than the "Per Active Session" line that had no data behind it.
 */
function CostAccrualChart({
  onDemandMonthly,
  committedMonthly,
}: {
  onDemandMonthly: number;
  committedMonthly: number;
}) {
  const DAYS = 30;
  const W = 500;
  const H = 160;
  const LEFT = 40;
  const RIGHT = 480;
  const TOP = 20;
  const BOTTOM = 130;

  const [hoverDay, setHoverDay] = useState<number | null>(null);
  /* Measured on the WRAPPER, not the svg. The svg carries overflow-visible so
     the tooltip can sit outside the plot, which makes its bounding rect the
     union of the plot AND the overflowing card -- a rect that changes as the
     card moves. Mapping the pointer through that fed the card's position back
     into its own input: the readout jumped and could not reach day 30. The
     wrapper's box is fixed and is exactly what the svg fills. */
  const boxRef = useRef<HTMLDivElement>(null);

  const max = Math.max(onDemandMonthly, committedMonthly, 0.01);
  const xFor = (d: number) => LEFT + ((d - 1) / (DAYS - 1)) * (RIGHT - LEFT);
  const yFor = (v: number) => BOTTOM - (v / max) * (BOTTOM - TOP);
  const valueOn = (total: number, d: number) => (total * d) / DAYS;

  const pathFor = (total: number) =>
    Array.from({ length: DAYS }, (_, i) => {
      const d = i + 1;
      return `${i ? "L" : "M"} ${xFor(d).toFixed(1)} ${yFor(valueOn(total, d)).toFixed(1)}`;
    }).join(" ");

  /* preserveAspectRatio="none" so the viewBox maps linearly onto the box the
     chart is drawn in -- otherwise the pointer maths has to undo the letter-
     boxing the browser applies, and the crosshair sits beside the cursor
     rather than under it. */
  const dayFromPointer = (clientX: number) => {
    const rect = boxRef.current?.getBoundingClientRect();
    if (!rect || rect.width === 0) return null;
    const vbX = ((clientX - rect.left) / rect.width) * W;
    const ratio = (vbX - LEFT) / (RIGHT - LEFT);
    return Math.min(DAYS, Math.max(1, Math.round(ratio * (DAYS - 1)) + 1));
  };

  const day = hoverDay ?? DAYS;
  const onDemandAtDay = valueOn(onDemandMonthly, day);
  const committedAtDay = valueOn(committedMonthly, day);
  const cursorX = xFor(day);
  // Keep the card inside the plot when the cursor is near either edge.
  const cardW = 200;
  const cardX = Math.min(Math.max(cursorX - cardW / 2, LEFT - 20), RIGHT - cardW + 20);

  return (
    <div ref={boxRef} className="relative h-44 w-full">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        preserveAspectRatio="none"
        className="h-full w-full touch-none overflow-visible"
        onMouseMove={(e) => setHoverDay(dayFromPointer(e.clientX))}
        onMouseLeave={() => setHoverDay(null)}
        onTouchStart={(e) => setHoverDay(dayFromPointer(e.touches[0].clientX))}
        onTouchMove={(e) => setHoverDay(dayFromPointer(e.touches[0].clientX))}
        onTouchEnd={() => setHoverDay(null)}
        role="img"
        aria-label={`Cumulative cost accrual. By day ${day}, on-demand $${onDemandAtDay.toFixed(2)}, committed $${committedAtDay.toFixed(2)}.`}
      >
        <defs>
          <linearGradient id="tfCostGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#5C4EE5" stopOpacity="0.25" />
            <stop offset="100%" stopColor="#5C4EE5" stopOpacity="0.0" />
          </linearGradient>
        </defs>

        <path
          d={`${pathFor(onDemandMonthly)} L ${RIGHT} ${BOTTOM} L ${LEFT} ${BOTTOM} Z`}
          fill="url(#tfCostGrad)"
        />
        <path d={pathFor(onDemandMonthly)} fill="none" stroke="#5C4EE5" strokeWidth="2" />
        <path
          d={pathFor(committedMonthly)}
          fill="none"
          stroke="#A78BFA"
          strokeWidth="1.5"
          strokeDasharray="4 4"
        />

        <line x1={cursorX} y1={TOP} x2={cursorX} y2={BOTTOM} stroke="#71717A" strokeWidth="1.5" />
        <circle cx={cursorX} cy={yFor(onDemandAtDay)} r="3.5" fill="#5C4EE5" />
        <circle cx={cursorX} cy={yFor(committedAtDay)} r="3" fill="#A78BFA" />

        <foreignObject x={cardX} y={TOP + 8} width={cardW} height="86">
          <div className="rounded-xl border border-line bg-surface/95 p-2.5 text-[11px] shadow-xl backdrop-blur">
            <div className="mb-1 font-mono text-[10px] text-ink-3">Day {day} of {DAYS}</div>
            <div className="flex items-center justify-between text-ink">
              <span className="flex items-center gap-1">
                <span className="h-1.5 w-1.5 rounded-full bg-[#5C4EE5]" />
                Accrued (on-demand):
              </span>
              <span className="font-mono font-bold">${onDemandAtDay.toFixed(2)}</span>
            </div>
            <div className="mt-1.5 flex items-center justify-between text-ink-3">
              <span className="flex items-center gap-1">
                <span className="h-1.5 w-1.5 rounded-full bg-[#A78BFA]" />
                Accrued (committed):
              </span>
              <span className="font-mono font-bold">${committedAtDay.toFixed(2)}</span>
            </div>
          </div>
        </foreignObject>

        <g className="fill-zinc-400 font-mono text-[9px]" textAnchor="middle">
          {[1, 6, 12, 18, 24, 30].map((d) => (
            <text key={d} x={xFor(d)} y={H - 8}>
              {`${String(d).padStart(2, "0")}.05`}
            </text>
          ))}
        </g>
      </svg>
    </div>
  );
}

function TerraformStudioContent() {
  const router = useRouter();
  const searchParams = useSearchParams();

  const descriptionParam = searchParams.get("description") || "";
  const optionParam = searchParams.get("option") || "Most optimized";
  const cloudParam = (searchParams.get("cloud") || "aws") as CloudId;
  const environmentParam = (searchParams.get("environment") || "dev") as "dev" | "prod";

  const [description, setDescription] = useState(descriptionParam || DEFAULT_WORKLOAD);
  const [selectedOption, setSelectedOption] = useState(optionParam);
  const [cloud, setCloud] = useState<CloudId>(cloudParam);
  // Only AWS gets real per-environment Terraform today (deletion protection,
  // snapshot-on-destroy, backup retention, environment-qualified naming) --
  // see terraform_export.py. Azure and GCP accept the parameter but do not
  // yet act on it, so the toggle stays AWS-only rather than implying a
  // difference the download would not actually contain.
  const [environment, setEnvironment] = useState<"dev" | "prod">(environmentParam);

  const [customWorkloadDraft, setCustomWorkloadDraft] = useState(description);
  const [modalError, setModalError] = useState<string | null>(null);
  const [submitNonce, setSubmitNonce] = useState(0);
  const [generatedFor, setGeneratedFor] = useState<{ workload: string; time: string } | null>(null);

  const archAbortRef = useRef<AbortController | null>(null);
  const filesAbortRef = useRef<AbortController | null>(null);
  const archReqIdRef = useRef(0);
  const filesReqIdRef = useRef(0);
  const hydratedFromSessionRef = useRef(false);

  // Seed ONLY the initial workload description once on mount when no URL
  // description param was provided. Never restore cached architecture JSON or
  // hardcoded fallback files, because doing so masks fresh edits with stale data.
  useEffect(() => {
    if (hydratedFromSessionRef.current) return;
    hydratedFromSessionRef.current = true;
    if (typeof window !== "undefined" && !descriptionParam) {
      try {
        const cachedDesc = sessionStorage.getItem("whichcloud:active_description");
        const cachedCloud = sessionStorage.getItem("whichcloud:active_cloud") as CloudId | null;
        if (cachedDesc && cachedDesc.trim()) {
          setDescription(cachedDesc.trim());
          setCustomWorkloadDraft(cachedDesc.trim());
        }
        if (cachedCloud && (cachedCloud === "aws" || cachedCloud === "gcp" || cachedCloud === "azure")) {
          setCloud(cachedCloud);
        }
      } catch {
        // ignore storage errors
      }
    }
  }, [descriptionParam]);

  // Recommendation & Architecture Data — starts null until real engine response arrives
  const [recommendation, setRecommendation] = useState<Recommendation | null>(null);
  const [loadingRecommendation, setLoadingRecommendation] = useState(true);
  const [isSyncingLive, setIsSyncingLive] = useState(false);
  const [inspectedNode, setInspectedNode] = useState<SelectedNode | null>(null);
  const [replayCount, setReplayCount] = useState(0);

  // View mode for the right pane: "architecture" (default) or "report"
  const [viewMode, setViewMode] = useState<"architecture" | "report">("architecture");

  // Modules folder toggle in file explorer sidebar
  const [modulesExpanded, setModulesExpanded] = useState(true);

  // Terraform files state — starts empty until real engine response arrives
  const [files, setFiles] = useState<Record<string, string>>({});
  const [activeFile, setActiveFile] = useState<string>("main.tf");
  const [editedCode, setEditedCode] = useState<Record<string, string>>({});
  const [loadingFiles, setLoadingFiles] = useState(true);
  const [error, setError] = useState<string | null>(null);
  /* A spent allowance is an offer, not a failure. The ZIP export already
     told the two apart; the architecture and Terraform loads did not -- they
     flattened the ApiError to `err.message` and dropped the 402 with it, so
     the page answered a plan limit with a red box and a Retry button that
     could only ever fail again. Held separately so the banner can offer the
     way out the API actually named. */
  const [loadUpgrade, setLoadUpgrade] = useState<UpgradePrompt | null>(null);

  const [monthlyCost, setMonthlyCost] = useState<number>(0);
  const [region, setRegion] = useState<string>(
    cloudParam === "gcp" ? "asia-south1" : cloudParam === "azure" ? "centralindia" : "ap-south-1"
  );
  const [allOptions, setAllOptions] = useState<OptionItem[]>([]);
  /* Files the plan generated but did not hand over. /pricing sells Free
     the single-file starter preview and the multi-module project from Pro
     up; naming them is what keeps a one-file tree from reading as a
     broken generator. */
  const [withheldFiles, setWithheldFiles] = useState<string[]>([]);
  const [items, setItems] = useState<ArchitectureItem[]>([]);

  // Actions & UI States
  const [validating, setValidating] = useState(false);
  const [validationResult, setValidationResult] = useState<{
    valid: boolean;
    message: string;
  } | null>(null);

  // Screenshot 3 animated progress card state
  const [isGeneratingReport, setIsGeneratingReport] = useState(false);
  const [progress, setProgress] = useState(62.5);
  const [reportGeneratedNotice, setReportGeneratedNotice] = useState(false);

  // Cost Reports view states (Screenshot 1)
  const [reportTab, setReportTab] = useState<"overview" | "anomalies">("overview");

  // Developer Tools tabs
  const [activeDevTab, setActiveDevTab] = useState<"provider" | "cur" | "import" | "ai">("provider");
  const [copiedCode, setCopiedCode] = useState(false);
  const [downloadingZip, setDownloadingZip] = useState(false);
  /** How the Pro gate and any other export failure reach the page. Both
   *  used to arrive as a native alert() containing a status code. */
  const [zipUpgrade, setZipUpgrade] = useState<UpgradePrompt | null>(null);
  const [zipError, setZipError] = useState<string | null>(null);
  const { getToken } = useAuth();

  const [importToken, setImportToken] = useState("rprt_1abc23456c7c8a90");
  const [copiedImportCmd, setCopiedImportCmd] = useState(false);

  const [aiPrompt, setAiPrompt] = useState("");
  const [aiLoading, setAiLoading] = useState(false);
  const [aiNotice, setAiNotice] = useState<string | null>(null);

  const [secondsWaiting, setSecondsWaiting] = useState(0);
  useEffect(() => {
    if (!isSyncingLive) {
      setSecondsWaiting(0);
      return;
    }
    const id = setInterval(() => setSecondsWaiting((s) => s + 1), 1000);
    return () => clearInterval(id);
  }, [isSyncingLive]);

  // 1. Fetch full Recommendation for the Architecture Diagram
  useEffect(() => {
    archAbortRef.current?.abort();
    const controller = new AbortController();
    archAbortRef.current = controller;
    const reqId = ++archReqIdRef.current;

    const text = description.trim() || DEFAULT_WORKLOAD;

    // Immediately clear stale architecture & options so old results never linger
    setRecommendation(null);
    setAllOptions([]);
    setInspectedNode(null);
    setError(null);
    setLoadUpgrade(null);
    setGeneratedFor(null);
    setLoadingRecommendation(true);
    setIsSyncingLive(true);

    async function loadArchitecture() {
      try {
        const answer = await api.describe(
          { description: text, provider: cloud },
          controller.signal
        );
        if (controller.signal.aborted || reqId !== archReqIdRef.current) return;

        setRecommendation(answer);
        if (answer.options?.length) {
          setAllOptions(
            answer.options.map((o) => ({
              label: o.label,
              monthly: o.ondemand_monthly_usd ?? o.monthly_usd,
              region: o.region,
            }))
          );
          setRegion(answer.region || answer.options[0].region);
          setSelectedOption((prev) =>
            answer.options.some((o) => o.label === prev)
              ? prev
              : (answer.cheapest_compliant || answer.options[0].label)
          );
        }
        setGeneratedFor({
          workload: text,
          time: new Date().toLocaleTimeString([], {
            hour: "2-digit",
            minute: "2-digit",
            second: "2-digit",
          }),
        });
        if (typeof window !== "undefined") {
          try {
            sessionStorage.setItem("whichcloud:active_description", text);
            sessionStorage.setItem("whichcloud:active_cloud", cloud);
          } catch {}
        }
      } catch (err: unknown) {
        if (controller.signal.aborted || reqId !== archReqIdRef.current) return;
        if (err instanceof ApiError && err.needsUpgrade && err.upgrade) {
          setLoadUpgrade(err.upgrade);
        }
        const msg =
          err instanceof Error
            ? err.message
            : "Failed to generate architecture for this workload.";
        setError(msg);
        setRecommendation(null);
        setAllOptions([]);
      } finally {
        if (!controller.signal.aborted && reqId === archReqIdRef.current) {
          setIsSyncingLive(false);
          setLoadingRecommendation(false);
        }
      }
    }
    loadArchitecture();
    return () => {
      controller.abort();
    };
  }, [description, cloud, submitNonce]);

  // 2. Fetch Terraform inspect files
  useEffect(() => {
    filesAbortRef.current?.abort();
    const controller = new AbortController();
    filesAbortRef.current = controller;
    const reqId = ++filesReqIdRef.current;

    const text = description.trim() || DEFAULT_WORKLOAD;

    // Clear old Terraform files immediately on every workload/tier/provider/env change
    setFiles({});
    setEditedCode({});
    setItems([]);
    setWithheldFiles([]);
    setValidationResult(null);
    setLoadingFiles(true);

    async function loadFiles() {
      try {
        const data = await api.describeInspectTf(
          {
            description: text,
            option: selectedOption,
            provider: cloud,
            environment,
          },
          controller.signal,
          // Without this the route reads a paying subscriber as anonymous
          // and serves them the Free preview.
          (await getToken()) ?? undefined
        );
        if (controller.signal.aborted || reqId !== filesReqIdRef.current) return;

        const loadedFiles: Record<string, string> = { ...data.files };
        setFiles(loadedFiles);
        setWithheldFiles(data.withheld ?? []);
        setEditedCode(loadedFiles);
        setMonthlyCost(data.monthly_cost);
        setRegion(data.region);
        setItems(data.items ?? []);
        if (data.all_options?.length) {
          setAllOptions((prev) => (prev.length ? prev : data.all_options!));
        }
        setActiveFile((prev) => (loadedFiles[prev] ? prev : Object.keys(loadedFiles)[0] || "main.tf"));
        setGeneratedFor((prev) =>
          prev && prev.workload === text
            ? prev
            : {
                workload: text,
                time: new Date().toLocaleTimeString([], {
                  hour: "2-digit",
                  minute: "2-digit",
                  second: "2-digit",
                }),
              }
        );
      } catch (err: unknown) {
        if (controller.signal.aborted || reqId !== filesReqIdRef.current) return;
        if (err instanceof ApiError && err.needsUpgrade && err.upgrade) {
          setLoadUpgrade((prev) => prev ?? err.upgrade!);
        }
        const msg =
          err instanceof Error
            ? err.message
            : "Failed to generate Terraform files for this workload.";
        setError((prev) => prev ?? msg);
        setFiles({});
        setEditedCode({});
        setItems([]);
      } finally {
        if (!controller.signal.aborted && reqId === filesReqIdRef.current) {
          setLoadingFiles(false);
        }
      }
    }
    loadFiles();
    return () => {
      controller.abort();
    };
  }, [description, selectedOption, cloud, environment, submitNonce]);

  // Compute the engine's real recommended tier for the PICK badge
  const recommendedTierLabel = React.useMemo(() => {
    if (!recommendation?.options?.length) return null;
    const opts = recommendation.options;
    const compliant = opts.filter((o) => o.compliant !== false);
    const pool = compliant.length ? compliant : opts;
    const affordable = pool.filter((o) => o.within_budget !== false);
    if (affordable.length > 0) {
      return affordable.reduce((a, b) =>
        (a.ondemand_monthly_usd ?? a.monthly_usd) >= (b.ondemand_monthly_usd ?? b.monthly_usd) ? a : b
      ).label;
    }
    return recommendation.cheapest_compliant || pool[0]?.label || null;
  }, [recommendation]);

  // Active Option for the Architecture Graph
  const activeOption: Option | null =
    recommendation?.options?.find((o) => o.label === selectedOption) ||
    recommendation?.options?.[0] ||
    null;

  // Code editor text
  const currentCode = editedCode[activeFile] || files[activeFile] || "";

  const handleCodeChange = (newText: string) => {
    setEditedCode((prev) => ({ ...prev, [activeFile]: newText }));
    setValidationResult(null);
  };

  const handleCopyCode = () => {
    navigator.clipboard.writeText(currentCode);
    setCopiedCode(true);
    setTimeout(() => setCopiedCode(false), 2000);
  };

  const handleValidate = async () => {
    setValidating(true);
    try {
      const res = await api.describeValidateTf({
        code: currentCode,
        filename: activeFile,
      });
      setValidationResult(res);
    } catch (e: unknown) {
      setValidationResult({
        valid: false,
        message: e instanceof Error ? e.message : "Validation call failed.",
      });
    } finally {
      setValidating(false);
    }
  };

  const handleCreateReport = () => {
    setIsGeneratingReport(true);
    setProgress(62.5);
    setReportGeneratedNotice(false);

    setTimeout(() => {
      setProgress(88.4);
    }, 1200);

    setTimeout(() => {
      setProgress(100);
      setIsGeneratingReport(false);
      setReportGeneratedNotice(true);
      setViewMode("report");
    }, 2400);
  };

  const handleDownloadZip = async () => {
    setDownloadingZip(true);
    setZipUpgrade(null);
    setZipError(null);
    try {
      // The full multi-module export is Pro-gated, so it resolves a plan
      // and needs the session token. It was called without one, so this
      // button answered 401 for everyone and reported it through a native
      // alert() reading "export failed: 401".
      const token = (await getToken()) ?? undefined;
      const blob = await api.describeExportTf({
        description: description.trim() || DEFAULT_WORKLOAD,
        option: selectedOption,
        provider: cloud,
        environment,
      }, token);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `whichcloud-${cloud}-${selectedOption.toLowerCase().replace(/\s+/g, "-")}.zip`;
      // Attached before the click, not left detached: some browsers only
      // reliably honour a synthetic click's `download` attribute on an
      // anchor that is actually in the document. Revoked on a delay, not
      // right after click() -- click() returns as soon as the click event
      // has been dispatched, not once the browser has finished reading the
      // blob to save it, so revoking synchronously could free the data out
      // from under a download still in progress, which is exactly what a
      // present-but-empty (or truncated) .tf inside the zip would look like.
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      setTimeout(() => URL.revokeObjectURL(url), 30_000);
    } catch (err: unknown) {
      // alert() was the only report this had: a blocking native dialog
      // showing a status code. A plan limit is an offer and gets the
      // upgrade card; anything else gets an inline message.
      if (err instanceof ApiError && err.needsUpgrade && err.upgrade) {
        setZipUpgrade(err.upgrade);
      } else if (err instanceof ApiError && err.status === 401) {
        setZipError("Sign in to download the full Terraform project.");
      } else {
        setZipError(
          err instanceof Error ? err.message : "Failed to generate Terraform ZIP.",
        );
      }
    } finally {
      setDownloadingZip(false);
    }
  };

  const handleApplyAi = (templatePrompt?: string) => {
    const promptToUse = templatePrompt || aiPrompt;
    if (!promptToUse.trim()) return;
    setAiLoading(true);
    setAiNotice(null);

    setTimeout(() => {
      const snippet = `\n# --- Applied via AI Copilot: ${promptToUse} ---
resource "whichcloud_saved_filter" "ai_curated" {
  title  = "Curated Cost Filter"
  filter = "costs.provider = '${cloud}' AND costs.region = '${region}'"
}

resource "whichcloud_cost_report" "ai_curated_report" {
  title               = "Autonomous Cost Optimization"
  folder_token        = "fldr_auto_finops"
  saved_filter_tokens = [whichcloud_saved_filter.ai_curated.token]
  groupings           = "service,region"
}
`;
      const updated = currentCode + snippet;
      handleCodeChange(updated);
      setAiLoading(false);
      setAiNotice(`Added FinOps Terraform configuration for: "${promptToUse}"`);
      setAiPrompt("");
      setTimeout(() => setAiNotice(null), 4000);
    }, 900);
  };

  return (
    <div className="flex min-h-screen flex-col overflow-x-clip bg-canvas text-ink">
      {/* ── TOP HEADER ────────────────────────────────────────────────────────── */}
      <header className="sticky top-16 z-20 flex flex-wrap items-center justify-between gap-3 border-b border-line bg-surface/95 px-4 sm:px-5 py-2.5 backdrop-blur">
        <div className="flex items-center gap-3">
          <Link
            href="/"
            className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-canvas px-2.5 py-1.5 text-[12px] font-medium text-ink-2 transition hover:border-line-strong hover:text-ink"
            title="Return to Architecture Workspace"
          >
            <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
              <path d="M15 10H5m5-5l-5 5 5 5" />
            </svg>
            <span>Workspace</span>
          </Link>
          <span className="h-4 w-px bg-line" />
          <div className="flex items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-[#5C4EE5]/15 text-[#5C4EE5]">
              <TerraformLogo className="h-4.5 w-4.5" />
            </span>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-[14px] font-bold text-ink">Terraform IaC Studio</h1>
                {isSyncingLive ? (
                  <span className="inline-flex items-center gap-1 rounded-full bg-[#5C4EE5]/10 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[#5C4EE5] animate-pulse">
                    <span className="h-1.5 w-1.5 rounded-full bg-[#5C4EE5]" />
                    Catalog Syncing…
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/10 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-emerald-600 dark:text-emerald-400">
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                    Instant IaC Live
                  </span>
                )}
              </div>
            </div>
          </div>
        </div>

        {/* Cloud Switcher. Wraps below its own row on narrow screens: the
            cloud pills plus three priced tier buttons measured 749px, which
            scrolled the entire /terraform page sideways on a 390px phone. */}
        <div className="flex min-w-0 max-w-full flex-wrap items-center gap-1.5">
          <div className="flex items-center rounded-lg border border-line bg-canvas p-0.5">
            {CLOUDS.map((c) => (
              <button
                key={c.id}
                onClick={() => setCloud(c.id)}
                className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[11.5px] font-semibold transition-all ${
                  cloud === c.id
                    ? "bg-surface text-ink shadow-sm border border-line"
                    : "text-ink-3 hover:text-ink"
                }`}
              >
                <Icon
                  icon={
                    c.id === "aws"
                      ? "logos:aws"
                      : c.id === "gcp"
                      ? "logos:google-cloud"
                      : "logos:microsoft-azure"
                  }
                  className="h-3 w-3"
                />
                <span className="uppercase">{c.id}</span>
              </button>
            ))}
          </div>

          {/* Environment switcher. AWS-only for now: variables.tf, main.tf's
              locals.env and environments/*.tfvars only exist in
              terraform_export.py -- Azure and GCP accept the parameter but
              do not yet act on it, so showing the toggle there would promise
              a difference the download would not contain. */}
          {cloud === "aws" && (
            <div
              className="flex items-center rounded-lg border border-line bg-canvas p-0.5"
              title="Deletion protection, snapshot-on-destroy and backup retention differ by environment; instance sizes and Multi-AZ never do -- those are exactly what was priced."
            >
              {(["dev", "prod"] as const).map((env) => (
                <button
                  key={env}
                  onClick={() => setEnvironment(env)}
                  className={`rounded-md px-2.5 py-1 text-[11.5px] font-semibold uppercase transition-all ${
                    environment === env
                      ? "bg-surface text-ink shadow-sm border border-line"
                      : "text-ink-3 hover:text-ink"
                  }`}
                >
                  {env}
                </button>
              ))}
            </div>
          )}

          {/* Architecture Tier Switcher (Screenshot 2). Scrolls rather than
              wraps: three priced tiers read as one control, and a tier that
              drops onto its own line stops looking like a peer of the others. */}
          <div className="flex w-full max-w-full items-center gap-1 overflow-x-auto rounded-xl border border-line bg-canvas p-1 sm:w-auto">
            {allOptions.map((opt) => (
              <button
                key={opt.label}
                onClick={() => setSelectedOption(opt.label)}
                className={`flex shrink-0 items-center gap-2 whitespace-nowrap rounded-lg border px-3 py-1 transition-all ${
                  opt.label === selectedOption
                    ? "border-[#5C4EE5] bg-[#5C4EE5]/10 shadow-sm text-ink"
                    : "border-transparent text-ink-3 hover:border-line hover:text-ink"
                }`}
              >
                <span className="text-[12px] font-medium">{opt.label}</span>
                <span className="font-mono text-[12px] font-bold text-ink">
                  ${opt.monthly.toFixed(2)}
                  <span className="text-[10px] font-normal text-ink-3">/mo</span>
                </span>
                {opt.label === recommendedTierLabel && (
                  <span className="rounded bg-emerald-500/15 px-1 py-0.2 text-[9px] font-semibold uppercase text-emerald-600 dark:text-emerald-400">
                    PICK
                  </span>
                )}
              </button>
            ))}
            {allOptions.length === 0 && loadingRecommendation && (
              <span className="px-3 py-1 text-[11.5px] font-medium text-ink-3 animate-pulse">
                Pricing tiers…
              </span>
            )}
          </div>
        </div>

        {/* Right Header: View Mode Switcher + Download */}
        <div className="flex max-w-full flex-wrap items-center gap-2">
          {/* View Mode Toggle: Architecture Diagram vs Cost Report */}
          <div className="flex items-center rounded-xl border border-line bg-canvas p-1 text-[12px] font-medium shadow-2xs">
            <button
              type="button"
              onClick={() => setViewMode("architecture")}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 transition-all ${
                viewMode === "architecture"
                  ? "bg-[#5C4EE5] text-white shadow-sm font-semibold"
                  : "text-ink-2 hover:text-ink hover:bg-sunk"
              }`}
            >
              <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 shrink-0" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <rect x="2" y="3" width="6" height="5" rx="1" />
                <rect x="12" y="3" width="6" height="5" rx="1" />
                <rect x="7" y="12" width="6" height="5" rx="1" />
                <path d="M5 8v2a2 2 0 002 2h3m5-4v2a2 2 0 01-2 2h-3m0 0v-2" />
              </svg>
              <span>Architecture</span>
            </button>
            <button
              type="button"
              onClick={() => setViewMode("report")}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 transition-all ${
                viewMode === "report"
                  ? "bg-[#5C4EE5] text-white shadow-sm font-semibold"
                  : "text-ink-2 hover:text-ink hover:bg-sunk"
              }`}
            >
              <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 shrink-0" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M3 17h14" />
                <path d="M6 14v-4" />
                <path d="M10 14V6" />
                <path d="M14 14v-6" />
                <path d="M4 10l5-4 4 2 4-5" />
              </svg>
              <span>Cost Report</span>
            </button>
          </div>

          <button
            type="button"
            onClick={handleDownloadZip}
            disabled={downloadingZip || loadingFiles}
            title="Complete production multi-module ZIP with KMS encryption, variables, outputs, and cost report markdown"
            className="inline-flex items-center gap-1.5 rounded-xl bg-[#5C4EE5] px-3.5 py-1.5 text-[12.5px] font-semibold text-white shadow-sm transition hover:bg-[#4d3fd4] active:scale-[0.98] disabled:opacity-60 shrink-0"
          >
            <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 shrink-0" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M4 14v2a2 2 0 002 2h8a2 2 0 002-2v-2M10 3v9m0 0l-3-3m3 3l3-3" />
            </svg>
            <span>{downloadingZip ? "Packaging…" : "Download ZIP"}</span>
            <span className="rounded bg-white/20 px-1.5 py-0.5 text-[10px] uppercase font-bold tracking-wider text-white">
              PRO
            </span>
          </button>
        </div>
      </header>

      {/* The export's refusal, said in the page instead of a native dialog.
          A plan limit offers the upgrade; a 401 says to sign in; anything
          else states what went wrong. */}
      {(zipUpgrade || zipError) && (
        <div
          role="alert"
          className={`flex flex-wrap items-center gap-3 border-b px-5 py-2.5 text-[12.5px] ${
            zipUpgrade
              ? "border-accent/30 bg-accent/5 text-ink"
              : "border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-200"
          }`}
        >
          <span>{zipUpgrade ? zipUpgrade.detail : zipError}</span>
          {zipUpgrade && (
            <Link
              href={zipUpgrade.upgrade_url}
              className="rounded-lg bg-accent px-3 py-1 text-[12px] font-semibold text-canvas transition-opacity hover:opacity-90"
            >
              Upgrade to {zipUpgrade.plan_name}
            </Link>
          )}
          <button
            type="button"
            onClick={() => {
              setZipUpgrade(null);
              setZipError(null);
            }}
            className="ml-auto text-[12px] text-ink-3 underline-offset-2 hover:underline"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Subheader: Workload context banner with quick-switch chips and live editor */}
      <div className="border-b border-line/60 bg-surface/50 px-5 py-2 text-[11.5px] text-ink-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          {/* THE WORKLOAD IS THE INPUT, NOT A CAPTION.
              It used to render as italic read-only text clamped to two lines
              -- so the sentence that drives every number on the page ended
              "...Budget i…" -- with editing behind an "Edit Workload" button
              that opened a modal. The thing you most want to change was the
              hardest to reach, and you could not read what you were changing.
              It is a text box now: the full description, editable in place,
              Enter to regenerate. */}
          <form
            className="flex min-w-0 flex-1 items-start gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              const next = customWorkloadDraft.trim();
              if (!next) {
                setModalError("Describe the workload before generating.");
                return;
              }
              setModalError(null);
              setDescription(next);
              setSubmitNonce((n) => n + 1);
            }}
          >
            <label htmlFor="terraform-workload-bar" className="sr-only">
              Describe your workload
            </label>
            <textarea
              id="terraform-workload-bar"
              rows={2}
              value={customWorkloadDraft}
              onChange={(e) => {
                setCustomWorkloadDraft(e.target.value);
                if (modalError) setModalError(null);
              }}
              onKeyDown={(e) => {
                // Enter regenerates; Shift+Enter is a newline, because this
                // is prose and people do paste multi-line briefs into it.
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  e.currentTarget.form?.requestSubmit();
                }
              }}
              placeholder="Describe the system — what it does, how busy it is, how much it stores, and the budget."
              className="min-w-0 flex-1 resize-y rounded-lg border border-line bg-canvas px-3 py-1.5 font-mono text-[11.5px] leading-relaxed text-ink outline-none transition focus:border-brand focus:ring-1 focus:ring-brand"
            />
            <button
              type="submit"
              disabled={!customWorkloadDraft.trim() || customWorkloadDraft.trim() === description.trim()}
              className="shrink-0 rounded-lg bg-brand px-3 py-1.5 text-[11.5px] font-semibold text-white shadow-2xs transition hover:bg-brand-strong active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40"
              title="Re-price all three tiers and regenerate the diagram and Terraform"
            >
              Generate
            </button>
          </form>
          {/* The error used to live inside the modal, which no longer
              exists — without this the form could refuse silently. */}
          {modalError && (
            <p role="alert" className="w-full text-[11px] font-medium text-red-600 dark:text-red-400">
              {modalError}
            </p>
          )}
          <div className="flex max-w-full flex-wrap items-center gap-3 font-mono text-[11px]">
            {generatedFor && (
              <span
                data-testid="generated-for-stamp"
                className="max-w-full break-words rounded-md bg-emerald-500/10 px-2 py-0.5 text-[10.5px] font-medium text-emerald-700 dark:text-emerald-300"
              >
                Generated for: {generatedFor.workload.slice(0, 60)}
                {generatedFor.workload.length > 60 ? "…" : ""} at {generatedFor.time}
              </span>
            )}
            <span>Region: <strong className="text-ink">{region}</strong></span>
            <span>•</span>
            <span>Provider: <strong className="uppercase text-ink">{cloud}</strong></span>
          </div>
        </div>

        {/* Two different refusals, and they do not get the same button. A
            plan limit is settled -- retrying spends nothing and changes
            nothing -- so it reads as an offer and links where the API said
            to go. Anything else may well be transient, and keeps Retry. */}
        {error && (
          <div
            role="alert"
            className={`mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-[12px] ${
              loadUpgrade
                ? "border-accent/40 bg-accent/5 text-ink"
                : "border-red-300 bg-red-50 text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-200"
            }`}
          >
            <span>{loadUpgrade ? loadUpgrade.detail : error}</span>
            {loadUpgrade ? (
              <Link
                href={loadUpgrade.upgrade_url}
                className="rounded-md bg-accent px-2.5 py-0.5 text-[11px] font-semibold text-canvas transition-opacity hover:opacity-90"
              >
                Upgrade to {loadUpgrade.plan_name}
              </Link>
            ) : (
              <button
                type="button"
                onClick={() => setSubmitNonce((n) => n + 1)}
                className="rounded-md border border-red-300 bg-white px-2.5 py-0.5 text-[11px] font-semibold text-red-700 hover:bg-red-100 dark:border-red-800 dark:bg-red-900/40 dark:text-red-100"
              >
                Retry
              </button>
            )}
          </div>
        )}

        {/* Quick-Switch Example Workload Chips */}
        <div className="mt-2 flex items-center gap-1.5 overflow-x-auto pb-0.5 text-[11px]">
          <span className="text-[10px] font-medium text-ink-3 uppercase tracking-wider shrink-0 mr-1">Examples:</span>
          {PRESET_WORKLOADS.map((preset) => {
            const isSelected = description.trim() === preset.text.trim();
            return (
              <button
                key={preset.id}
                type="button"
                onClick={() => {
                  setDescription(preset.text);
                  setCustomWorkloadDraft(preset.text);
                  setSubmitNonce((n) => n + 1);
                }}
                className={`shrink-0 flex items-center gap-1.5 rounded-full px-2.5 py-0.5 font-medium transition-all ${
                  isSelected
                    ? "bg-brand text-white shadow-2xs font-semibold"
                    : "bg-surface hover:bg-sunk text-ink-2 border border-line/80 hover:border-brand/40"
                }`}
              >
                <span>{preset.label}</span>
                <span className={`text-[9.5px] rounded px-1 py-0.2 ${isSelected ? "bg-white/20 text-white" : "bg-canvas text-ink-3"}`}>
                  {preset.badge}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {/* ── SCREENSHOT 3: FLOATING PROGRESS MODAL ────────────────────────────── */}
      {isGeneratingReport && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4 animate-in fade-in duration-200">
          <div className="w-full max-w-md rounded-2xl border border-line bg-surface p-6 shadow-2xl">
            {/* Top Stat & Spinning indicator */}
            <div className="flex items-center justify-between">
              <div className="flex items-baseline gap-1.5">
                <span className="font-mono text-4xl font-extrabold tracking-tight text-ink">
                  {progress.toFixed(1)}
                </span>
                <span className="font-mono text-lg font-medium text-ink-3">/100%</span>
              </div>
              <div className="flex h-7 w-7 animate-spin items-center justify-center text-brand">
                <svg viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth="2.5">
                  <circle cx="12" cy="12" r="10" strokeOpacity="0.25" />
                  <path d="M12 2a10 10 0 0110 10" strokeLinecap="round" />
                </svg>
              </div>
            </div>

            <p className="mt-2 text-[13.5px] font-medium text-ink-2">
              Generating cost report via Terraform...
            </p>

            {/* Striped animated progress bar from Screenshot 3 */}
            <div className="mt-4 grid grid-cols-2 gap-2">
              <div className="h-8 w-full overflow-hidden rounded-xl border border-brand/40 bg-brand/10 p-1">
                <div
                  className="h-full w-full rounded-lg transition-all duration-300"
                  style={{
                    backgroundImage: `repeating-linear-gradient(
                      -45deg,
                      rgba(124, 58, 237, 0.4),
                      rgba(124, 58, 237, 0.4) 8px,
                      rgba(124, 58, 237, 0.15) 8px,
                      rgba(124, 58, 237, 0.15) 16px
                    )`,
                  }}
                />
              </div>
              <div className="h-8 w-full overflow-hidden rounded-xl border border-brand/20 bg-brand/5 p-1">
                <div
                  className="h-full w-full rounded-lg transition-all duration-300 opacity-60"
                  style={{
                    backgroundImage: `repeating-linear-gradient(
                      -45deg,
                      rgba(124, 58, 237, 0.25),
                      rgba(124, 58, 237, 0.25) 8px,
                      rgba(124, 58, 237, 0.05) 8px,
                      rgba(124, 58, 237, 0.05) 16px
                    )`,
                  }}
                />
              </div>
            </div>

            {/* Mac Code Window from Screenshot 3 */}
            <div className="mt-5 overflow-hidden rounded-xl border border-line bg-canvas/80 text-[12px] font-mono shadow-inner">
              <div className="flex items-center gap-1.5 border-b border-line bg-surface/60 px-3 py-2">
                <span className="h-2.5 w-2.5 rounded-full bg-red-500/80" />
                <span className="h-2.5 w-2.5 rounded-full bg-yellow-500/80" />
                <span className="h-2.5 w-2.5 rounded-full bg-green-500/80" />
                <span className="ml-2 text-[10.5px] text-ink-3">cost-allocation.tf</span>
              </div>
              <pre className="overflow-x-auto p-3 text-ink-2 leading-relaxed">
                <code>{`locals {
  cost_centers   = yamldecode(file("cost-centers.yaml")).cost_centers
  business_units = toset([for k, cost_center in local.cost_centers : cost_center.business_unit])
}`}</code>
              </pre>
            </div>
          </div>
        </div>
      )}

      {/* ── SPLIT VIEW: TERRAFORM ON LEFT, ARCHITECTURE DIAGRAM ON RIGHT ─────── */}
      <div className="flex-1 p-4 lg:p-5">
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
          {/* ════════════════════════════════════════════════════════════════════
              LEFT COLUMN: TERRAFORM CONFIGURATION WITH FILE EXPLORER SIDEBAR
             ════════════════════════════════════════════════════════════════════ */}
          <section className="flex flex-col rounded-2xl border border-line bg-surface shadow-sm overflow-hidden h-[520px] lg:h-[740px]">
            {/* Header with Authentic Terraform Vector Logo, Title & Actions */}
            <div className="flex items-center justify-between border-b border-line px-4 py-3 bg-surface">
              <div className="flex items-center gap-2">
                <TerraformLogo className="h-4.5 w-4.5" />
                <h2 className="text-[13.5px] font-semibold text-ink">Terraform Configuration</h2>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={handleCopyCode}
                  className="inline-flex items-center gap-1 rounded-md border border-line px-2.5 py-1 text-[11.5px] font-medium text-ink-2 hover:border-line-strong hover:text-ink transition"
                >
                  {copiedCode ? (
                    <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 text-emerald-500" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M4 10l4 4L16 6" />
                    </svg>
                  ) : (
                    <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                      <rect x="7" y="7" width="10" height="10" rx="2" />
                      <path d="M4 13V5a2 2 0 012-2h8" />
                    </svg>
                  )}
                  <span>{copiedCode ? "Copied" : "Copy"}</span>
                </button>
                {/* 3 dots menu from Screenshot 1 */}
                <button
                  type="button"
                  className="rounded p-1 text-ink-3 hover:text-ink hover:bg-sunk transition"
                  title="More options"
                >
                  <svg viewBox="0 0 20 20" className="h-4 w-4" fill="currentColor">
                    <circle cx="5" cy="10" r="1.5" />
                    <circle cx="10" cy="10" r="1.5" />
                    <circle cx="15" cy="10" r="1.5" />
                  </svg>
                </button>
              </div>
            </div>

            {/* Split Body: File Tree Sidebar on Left, Code Editor on Right */}
            <div className="flex flex-1 overflow-hidden min-h-0">
              {/* ── LEFT FILE EXPLORER SIDEBAR (MATCHING USER SCREENSHOT) ── */}
              <aside className="w-28 sm:w-48 lg:w-52 border-r border-line bg-canvas/30 p-2.5 flex flex-col gap-1 shrink-0 overflow-y-auto select-none">
                {/* 1. main.tf */}
                <button
                  type="button"
                  onClick={() => setActiveFile("main.tf")}
                  className={`flex items-center gap-2 w-full rounded-lg px-2.5 py-1.5 text-[12.5px] transition-all text-left ${
                    activeFile === "main.tf"
                      ? "bg-[#F3F0FF] dark:bg-[#5C4EE5]/20 text-[#5C4EE5] dark:text-[#A78BFA] font-semibold border border-purple-200/80 dark:border-purple-800/40 shadow-xs"
                      : "text-ink-2 hover:text-ink hover:bg-surface/80 border border-transparent font-medium"
                  }`}
                >
                  <span className="font-mono text-[11px] font-bold text-[#5C4EE5] dark:text-[#A78BFA]">&lt; &gt;</span>
                  <span className="truncate">main.tf</span>
                </button>

                {/* 2. variables.tf */}
                <button
                  type="button"
                  onClick={() => setActiveFile("variables.tf")}
                  className={`flex items-center gap-2 w-full rounded-lg px-2.5 py-1.5 text-[12.5px] transition-all text-left ${
                    activeFile === "variables.tf"
                      ? "bg-[#F3F0FF] dark:bg-[#5C4EE5]/20 text-[#5C4EE5] dark:text-[#A78BFA] font-semibold border border-purple-200/80 dark:border-purple-800/40 shadow-xs"
                      : "text-ink-2 hover:text-ink hover:bg-surface/80 border border-transparent font-medium"
                  }`}
                >
                  <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 opacity-70 shrink-0" fill="none" stroke="currentColor" strokeWidth="2">
                    <circle cx="10" cy="10" r="7" />
                    <circle cx="10" cy="10" r="2.5" fill="currentColor" />
                  </svg>
                  <span className="truncate">variables.tf</span>
                </button>

                {/* 3. modules / (Collapsible Folder) */}
                <div className="flex flex-col gap-0.5">
                  <button
                    type="button"
                    onClick={() => {
                      setModulesExpanded((prev) => !prev);
                      if (!activeFile.startsWith("modules/")) {
                        setActiveFile("modules/vpc.tf");
                      }
                    }}
                    className={`flex items-center justify-between w-full rounded-lg px-2.5 py-1.5 text-[12.5px] transition-all text-left ${
                      activeFile.startsWith("modules/")
                        ? "text-[#5C4EE5] dark:text-[#A78BFA] font-semibold hover:bg-surface/80"
                        : "text-ink-2 hover:text-ink hover:bg-surface/80 font-medium"
                    }`}
                  >
                    <div className="flex items-center gap-2 min-w-0">
                      <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 text-amber-500/80 shrink-0" fill="currentColor">
                        <path d="M2 6a2 2 0 012-2h5l2 2h5a2 2 0 012 2v6a2 2 0 01-2 2H4a2 2 0 01-2-2V6z" />
                      </svg>
                      <span className="truncate">modules /</span>
                    </div>
                    <svg
                      className={`h-3 w-3 text-ink-3 transition-transform shrink-0 ${
                        modulesExpanded ? "rotate-90" : ""
                      }`}
                      fill="none"
                      stroke="currentColor"
                      viewBox="0 0 20 20"
                    >
                      <path d="M7 5l5 5-5 5" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                  </button>

                  {modulesExpanded && (
                    <div className="ml-4 pl-2 border-l border-line/70 flex flex-col gap-0.5 animate-in fade-in-50 duration-150">
                      {["modules/vpc.tf", "modules/compute.tf", "modules/database.tf", "modules/storage.tf"].map((modFile) => {
                        const isModActive = activeFile === modFile;
                        const shortName = modFile.replace("modules/", "");
                        return (
                          <button
                            key={modFile}
                            type="button"
                            onClick={() => setActiveFile(modFile)}
                            className={`flex items-center gap-1.5 w-full rounded-md px-2 py-1 text-[11.5px] transition-all text-left ${
                              isModActive
                                ? "bg-[#F3F0FF] dark:bg-[#5C4EE5]/20 text-[#5C4EE5] dark:text-[#A78BFA] font-semibold shadow-xs"
                                : "text-ink-3 hover:text-ink hover:bg-surface/60 font-medium"
                            }`}
                          >
                            <span className="font-mono text-[10px] opacity-70">&lt;&gt;</span>
                            <span className="truncate">{shortName}</span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* 4. outputs.tf */}
                <button
                  type="button"
                  onClick={() => setActiveFile("outputs.tf")}
                  className={`flex items-center gap-2 w-full rounded-lg px-2.5 py-1.5 text-[12.5px] transition-all text-left ${
                    activeFile === "outputs.tf"
                      ? "bg-[#F3F0FF] dark:bg-[#5C4EE5]/20 text-[#5C4EE5] dark:text-[#A78BFA] font-semibold border border-purple-200/80 dark:border-purple-800/40 shadow-xs"
                      : "text-ink-2 hover:text-ink hover:bg-surface/80 border border-transparent font-medium"
                  }`}
                >
                  <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 opacity-70 shrink-0" fill="none" stroke="currentColor" strokeWidth="2">
                    <circle cx="10" cy="10" r="7" />
                    <circle cx="10" cy="10" r="2.5" fill="currentColor" />
                  </svg>
                  <span className="truncate">outputs.tf</span>
                </button>

                {/* 5. cost_reports.tf */}
                <button
                  type="button"
                  onClick={() => setActiveFile("cost_reports.tf")}
                  className={`flex items-center gap-2 w-full rounded-lg px-2.5 py-1.5 text-[12.5px] transition-all text-left ${
                    activeFile === "cost_reports.tf"
                      ? "bg-[#F3F0FF] dark:bg-[#5C4EE5]/20 text-[#5C4EE5] dark:text-[#A78BFA] font-semibold border border-purple-200/80 dark:border-purple-800/40 shadow-xs"
                      : "text-ink-2 hover:text-ink hover:bg-surface/80 border border-transparent font-medium"
                  }`}
                >
                  <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 text-[#5C4EE5] shrink-0" fill="currentColor">
                    <path d="M11.3 1.046A1 1 0 0112 2v5h4a1 1 0 01.82 1.573l-7 10A1 1 0 018 18v-5H4a1 1 0 01-.82-1.573l7-10a1 1 0 011.12-.38z" />
                  </svg>
                  <span className="truncate">cost_reports.tf</span>
                </button>

                {/* 6. terraform.tfvars.example */}
                <button
                  type="button"
                  onClick={() => setActiveFile("terraform.tfvars.example")}
                  className={`flex items-center gap-2 w-full rounded-lg px-2.5 py-1.5 text-[12.5px] transition-all text-left ${
                    activeFile === "terraform.tfvars.example"
                      ? "bg-[#F3F0FF] dark:bg-[#5C4EE5]/20 text-[#5C4EE5] dark:text-[#A78BFA] font-semibold border border-purple-200/80 dark:border-purple-800/40 shadow-xs"
                      : "text-ink-2 hover:text-ink hover:bg-surface/80 border border-transparent font-medium"
                  }`}
                >
                  <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 opacity-70 shrink-0" fill="none" stroke="currentColor" strokeWidth="1.75">
                    <path d="M11.49 3.17c-.38-1.56-2.6-1.56-2.98 0a1.532 1.532 0 01-2.286.948c-1.372-.836-2.942.734-2.106 2.106.54.886.061 2.042-.947 2.287-1.561.379-1.561 2.6 0 2.978a1.532 1.532 0 01.947 2.287c-.836 1.372.734 2.942 2.106 2.106a1.532 1.532 0 012.287.947c.379 1.561 2.6 1.561 2.978 0a1.533 1.533 0 012.287-.947c1.372.836 2.942-.734 2.106-2.106a1.533 1.533 0 01.947-2.287c1.561-.379 1.561-2.6 0-2.978a1.532 1.532 0 01-.947-2.287c.836-1.372-.734-2.942-2.106-2.106a1.532 1.532 0 01-2.287-.947z" />
                    <circle cx="10" cy="10" r="3" />
                  </svg>
                  <span className="truncate">terraform.tfvars</span>
                </button>

                {/* 6b. environments/ -- AWS only, see the environment switcher above */}
                {cloud === "aws" && (
                  <div className="ml-4 pl-2 border-l border-line/70 flex flex-col gap-0.5">
                    {(["dev", "prod"] as const).map((env) => {
                      const path = `environments/${env}.tfvars`;
                      const isActive = activeFile === path;
                      return (
                        <button
                          key={path}
                          type="button"
                          onClick={() => setActiveFile(path)}
                          className={`flex items-center gap-1.5 w-full rounded-md px-2 py-1 text-[11.5px] transition-all text-left ${
                            isActive
                              ? "bg-[#F3F0FF] dark:bg-[#5C4EE5]/20 text-[#5C4EE5] dark:text-[#A78BFA] font-semibold shadow-xs"
                              : "text-ink-3 hover:text-ink hover:bg-surface/60 font-medium"
                          }`}
                        >
                          <span className="font-mono text-[10px] opacity-70">&lt;&gt;</span>
                          <span className="truncate">{env}.tfvars</span>
                        </button>
                      );
                    })}
                  </div>
                )}

                {/* 7. README.md */}
                <button
                  type="button"
                  onClick={() => setActiveFile("README.md")}
                  className={`flex items-center gap-2 w-full rounded-lg px-2.5 py-1.5 text-[12.5px] transition-all text-left ${
                    activeFile === "README.md"
                      ? "bg-[#F3F0FF] dark:bg-[#5C4EE5]/20 text-[#5C4EE5] dark:text-[#A78BFA] font-semibold border border-purple-200/80 dark:border-purple-800/40 shadow-xs"
                      : "text-ink-2 hover:text-ink hover:bg-surface/80 border border-transparent font-medium"
                  }`}
                >
                  <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 opacity-70 shrink-0" fill="none" stroke="currentColor" strokeWidth="1.75">
                    <rect x="4" y="3" width="12" height="14" rx="1.5" />
                    <path d="M7 7h6M7 10h6M7 13h4" />
                  </svg>
                  <span className="truncate">README.md</span>
                </button>
              </aside>

              {/* ── RIGHT CODE EDITOR AREA ── */}
              <div className="relative flex-1 flex flex-col min-w-0 overflow-hidden bg-canvas/90">
                {/* File Sub-header Bar */}
                <div className="flex items-center justify-between border-b border-line/60 bg-surface/40 px-4 py-1.5 text-[11.5px] font-mono">
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="font-semibold text-ink truncate">{activeFile}</span>
                    <span className="text-[10.5px] text-ink-3">
                      ({currentCode.split("\n").length} lines)
                    </span>
                  </div>
                  <span className="rounded bg-canvas px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-ink-3 border border-line/70">
                    {activeFile.endsWith(".md") ? "Markdown" : "HCL"}
                  </span>
                </div>

                {/* Code Editor Body */}
                <div className="flex flex-1 overflow-hidden font-mono text-[12px] leading-relaxed">
                  {loadingFiles ? (
                    <div className="flex flex-1 items-center justify-center p-6 text-center text-[12.5px] text-ink-3 animate-pulse">
                      Generating Terraform files for this workload…
                    </div>
                  ) : withheldFiles.includes(activeFile) ? (
                    /* This file WAS generated, and the plan did not hand it
                       over. Said plainly, because the alternative -- what
                       this did before the route was gated at all -- was
                       handing the whole paid export to anybody, and the
                       alternative after gating it would be an empty editor
                       that reads as a broken generator. */
                    <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
                      <svg
                        viewBox="0 0 20 20"
                        className="h-7 w-7 text-ink-3"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.5"
                        aria-hidden
                      >
                        <rect x="4" y="9" width="12" height="8" rx="1.5" />
                        <path d="M7 9V6.5a3 3 0 0 1 6 0V9" />
                      </svg>
                      <p className="font-sans text-[14.5px] font-semibold text-ink">
                        {activeFile} is part of the production export
                      </p>
                      <p className="max-w-sm font-sans text-[13px] leading-relaxed text-ink-2">
                        Your plan includes the single-file starter preview, which
                        is main.tf — the architecture above, priced and readable.
                        The multi-module project, variables and per-environment
                        tfvars come with Pro.
                      </p>
                      <div className="flex flex-wrap items-center justify-center gap-2">
                        <Link
                          href="/pricing"
                          className="rounded-lg bg-[#5C4EE5] px-3.5 py-2 font-sans text-[13px] font-semibold text-white transition-opacity hover:opacity-90"
                        >
                          See what Pro includes
                        </Link>
                        <button
                          type="button"
                          onClick={() => setActiveFile("main.tf")}
                          className="rounded-lg border border-line px-3.5 py-2 font-sans text-[13px] font-medium text-ink-2 transition-colors hover:text-ink"
                        >
                          Back to main.tf
                        </button>
                      </div>
                      {/* Three and a count, not fourteen paths. The full
                          list includes the tree's alias entries
                          (dev.tfvars beside environments/dev.tfvars), so
                          printing all of it read as noise rather than as
                          what Pro adds. */}
                      <p className="max-w-sm font-sans text-[12px] leading-relaxed text-ink-3">
                        Pro adds {withheldFiles.slice(0, 3).join(", ")}
                        {withheldFiles.length > 3
                          ? ` and ${withheldFiles.length - 3} more files`
                          : ""}
                        .
                      </p>
                    </div>
                  ) : (
                    <>
                      {/* Line Numbers */}
                      <div
                        className="select-none overflow-y-hidden border-r border-line/40 bg-surface/30 px-3 py-4 text-right text-ink-3 font-mono text-[11px]"
                        aria-hidden="true"
                      >
                        {currentCode.split("\n").map((_, i) => (
                          <div key={i} className="h-5">
                            {i + 1}
                          </div>
                        ))}
                      </div>

                      {/* Textarea Code Input */}
                      <textarea
                        aria-label={`Terraform file ${activeFile}`}
                        value={currentCode}
                        onChange={(e) => handleCodeChange(e.target.value)}
                        spellCheck={false}
                        className="h-full flex-1 resize-none bg-transparent p-4 font-mono text-ink outline-none focus:ring-0 focus:outline-none"
                        placeholder="Terraform HCL configuration..."
                      />
                    </>
                  )}
                </div>
              </div>
            </div>

            {/* Bottom Footer: Validation Feedback & Action Buttons */}
            <div className="border-t border-line bg-surface p-3.5">
              {validationResult && (
                <div
                  className={`mb-3 flex items-center gap-2 rounded-xl p-2.5 text-[12px] font-mono ${
                    validationResult.valid
                      ? "border border-emerald-500/30 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
                      : "border border-red-500/30 bg-red-500/10 text-red-600 dark:text-red-400"
                  }`}
                >
                  {validationResult.valid ? (
                    <svg viewBox="0 0 20 20" className="h-4 w-4 shrink-0 text-emerald-500" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M4 10l4 4L16 6" />
                    </svg>
                  ) : (
                    <svg viewBox="0 0 20 20" className="h-4 w-4 shrink-0 text-red-500" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                      <circle cx="10" cy="10" r="8" />
                      <line x1="7" y1="7" x2="13" y2="13" />
                      <line x1="13" y1="7" x2="7" y2="13" />
                    </svg>
                  )}
                  <span>{validationResult.message}</span>
                </div>
              )}

              {reportGeneratedNotice && (
                <div className="mb-3 flex items-center justify-between rounded-xl border border-brand/30 bg-brand/10 p-2.5 text-[12px] text-brand">
                  <span className="font-medium">
                    ✨ Cost report generated successfully via Terraform provider!
                  </span>
                  <button
                    type="button"
                    onClick={() => setViewMode("report")}
                    className="underline font-semibold hover:opacity-80"
                  >
                    View in Right Pane
                  </button>
                </div>
              )}

              <div className="flex items-center gap-3">
                <button
                  type="button"
                  onClick={handleValidate}
                  disabled={validating}
                  className="flex-1 rounded-xl border border-line bg-canvas py-2 text-[13px] font-semibold text-ink transition hover:border-line-strong hover:bg-sunk disabled:opacity-60"
                >
                  {validating ? "Validating HCL…" : "Validate"}
                </button>
                <button
                  type="button"
                  onClick={handleCreateReport}
                  className="flex-1 rounded-xl bg-[#5C4EE5] py-2 text-[13px] font-semibold text-white shadow-sm transition hover:bg-[#4d3fd4]"
                >
                  Create Report
                </button>
              </div>
            </div>
          </section>

          {/* ════════════════════════════════════════════════════════════════════
              RIGHT COLUMN: ARCHITECTURE DIAGRAM (OR COST REPORT TOGGLE)
             ════════════════════════════════════════════════════════════════════ */}
          <section className="flex flex-col rounded-2xl border border-line bg-surface shadow-sm overflow-hidden h-[520px] lg:h-[740px]">
            {viewMode === "architecture" ? (
              /* ── 1. ARCHITECTURE DIAGRAM VIEW (SCREENSHOT 2) ── */
              <div className="relative flex flex-col h-full overflow-hidden">
                {/* Right Pane Header */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3 bg-surface shrink-0">
                  <div className="flex flex-wrap items-center gap-2 min-w-0">
                    <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded bg-brand/15 text-brand">
                      <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                        <rect x="2" y="3" width="6" height="5" rx="1" />
                        <rect x="12" y="3" width="6" height="5" rx="1" />
                        <rect x="7" y="12" width="6" height="5" rx="1" />
                        <path d="M5 8v2a2 2 0 002 2h3m5-4v2a2 2 0 01-2 2h-3m0 0v-2" />
                      </svg>
                    </span>
                    <h2 className="text-[13.5px] font-semibold text-ink">
                      Architecture Topology — {selectedOption}
                    </h2>
                    {/* The count used to be `nodes?.length || 15`, so with no
                        topology loaded -- a failed request, a spent allowance,
                        the first paint -- the badge read "15 services" beside
                        a panel saying "No topology nodes found". It invented
                        a figure for a diagram that was not there, and `0 ||
                        15` meant a genuinely empty topology reported 15 too.
                        No topology, no count: the region alone. */}
                    <span className="shrink-0 whitespace-nowrap rounded-full border border-line px-2 py-0.5 font-mono text-[10.5px] text-ink-3">
                      {activeOption?.topology?.nodes?.length
                        ? `${activeOption.topology.nodes.length} services • ${region}`
                        : region}
                    </span>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setReplayCount((c) => c + 1)}
                      className="inline-flex items-center gap-1 rounded-md border border-line px-2 py-1 text-[11px] font-medium text-ink-2 hover:text-ink hover:border-line-strong transition"
                      title="Replay architecture layout animation"
                    >
                      <svg viewBox="0 0 20 20" className="h-3 w-3" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                        <path d="M3 10a7 7 0 112 5.07M3 10V5m0 5h5" />
                      </svg>
                      <span>Replay</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => setViewMode("report")}
                      className="inline-flex items-center gap-1.5 rounded-md border border-line bg-canvas px-2.5 py-1 text-[11px] font-medium text-brand hover:border-brand transition"
                    >
                      <svg viewBox="0 0 20 20" className="h-3 w-3" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                        <path d="M3 17h14M6 14v-4m4 4V6m4 8v-6" />
                      </svg>
                      <span>Switch to Cost Report</span>
                    </button>
                  </div>
                </div>

                {/* Graph Stage */}
                <div className="relative flex-1 w-full h-full overflow-hidden bg-canvas">
                  {activeOption?.topology?.nodes?.length ? (
                    <ArchitectureGraph
                      graphKey={`${selectedOption}-${cloud}-${replayCount}`}
                      cloud={cloud}
                      nodes={activeOption.topology.nodes}
                      edges={activeOption.topology.edges}
                      onNodeSelect={setInspectedNode}
                      playing
                      overlayHeader={
                        <div className="flex items-center gap-1.5 rounded-xl border border-line bg-surface/95 p-1.5 shadow-lg backdrop-blur">
                          {allOptions.map((option) => (
                            <button
                              key={option.label}
                              onClick={() => setSelectedOption(option.label)}
                              className={`flex shrink-0 items-center gap-2 rounded-lg border px-3 py-1.5 transition-all ${
                                option.label === selectedOption
                                  ? "border-brand bg-brand/10 shadow-xs text-ink"
                                  : "border-line bg-canvas hover:border-line-strong hover:bg-sunk"
                              }`}
                            >
                              <span className="text-[12.5px] font-semibold text-ink">
                                {option.label}
                              </span>
                              <span className="font-mono text-[12.5px] font-bold text-ink">
                                ${option.monthly.toFixed(2)}
                              </span>
                            </button>
                          ))}
                        </div>
                      }
                    />
                  ) : (
                    <div className="flex h-full flex-col items-center justify-center p-6 text-center text-ink-3">
                      <p className="text-[13px] font-medium text-ink">No topology nodes found</p>
                      <p className="text-[12px] text-ink-3 mt-1">
                        Try switching tiers or providers above to load a diagram.
                      </p>
                    </div>
                  )}

                  {/* Node Inspector Flyout */}
                  {inspectedNode && (
                    <div className="absolute top-4 right-4 z-20 w-80 shadow-2xl animate-in slide-in-from-right-4 duration-200">
                      <Inspector
                        node={inspectedNode}
                        option={activeOption}
                        onClose={() => setInspectedNode(null)}
                      />
                    </div>
                  )}
                </div>
              </div>
            ) : (
              /* ── 2. COST REPORTS: ALL RESOURCES VIEW (SCREENSHOT 1) ── */
              <div className="flex flex-col h-full overflow-y-auto">
                {/* Cost Report Top Bar with Genuine Vantage/WhichCloud Blue Badge */}
                <div className="flex items-center justify-between border-b border-line px-5 py-3.5">
                  <div className="flex items-center gap-3">
                    {/* Authentic Cost Reports Icon */}
                    <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-[#3B82F6] text-white shadow-xs">
                      <CostReportsIcon className="h-5 w-5" />
                    </div>
                    <div>
                      <div className="text-[11px] font-semibold uppercase tracking-wider text-ink-3">
                        Cost Reports
                      </div>
                      <div className="text-[15px] font-bold text-ink">All Resources</div>
                    </div>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setViewMode("architecture")}
                      className="inline-flex items-center gap-1 rounded-lg border border-line px-2.5 py-1 text-[11.5px] font-medium text-ink-2 hover:border-line-strong hover:text-ink transition"
                    >
                      <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                        <rect x="2" y="3" width="6" height="5" rx="1" />
                        <rect x="12" y="3" width="6" height="5" rx="1" />
                        <rect x="7" y="12" width="6" height="5" rx="1" />
                        <path d="M5 8v2a2 2 0 002 2h3m5-4v2a2 2 0 01-2 2h-3m0 0v-2" />
                      </svg>
                      <span>Back to Diagram</span>
                    </button>
                    <button
                      type="button"
                      className="rounded-lg bg-[#5C4EE5] px-4 py-1.5 text-[12.5px] font-semibold text-white shadow-sm transition hover:bg-[#4d3fd4]"
                    >
                      Save
                    </button>
                  </div>
                </div>

                {/* Report Tabs & Controls */}
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-2">
                  <div className="flex items-center gap-4 text-[13px] font-semibold">
                    <button
                      type="button"
                      onClick={() => setReportTab("overview")}
                      className={`relative pb-2 transition ${
                        reportTab === "overview"
                          ? "text-[#5C4EE5] border-b-2 border-[#5C4EE5]"
                          : "text-ink-3 hover:text-ink"
                      }`}
                    >
                      Overview
                    </button>
                    <button
                      type="button"
                      onClick={() => setReportTab("anomalies")}
                      className={`relative pb-2 transition ${
                        reportTab === "anomalies"
                          ? "text-[#5C4EE5] border-b-2 border-[#5C4EE5]"
                          : "text-ink-3 hover:text-ink"
                      }`}
                    >
                      Anomalies
                    </button>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      className="inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-1 text-[12px] font-medium text-ink-2 hover:bg-sunk transition"
                    >
                      <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                        <path d="M3 4a1 1 0 011-1h12a1 1 0 011 1v2.5a1 1 0 01-.293.707l-4.414 4.414v4.586l-4 2v-6.586L3.293 7.207A1 1 0 013 6.5V4z" />
                      </svg>
                      <span>Filter</span>
                    </button>
                    <button
                      type="button"
                      className="inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-1 text-[12px] font-medium text-ink-2 hover:bg-sunk transition"
                    >
                      <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                        <rect x="3" y="4" width="14" height="14" rx="2" />
                        <line x1="13" y1="2" x2="13" y2="5" />
                        <line x1="7" y1="2" x2="7" y2="5" />
                        <line x1="3" y1="8" x2="17" y2="8" />
                      </svg>
                      <span>Apr 1 - Apr 30</span>
                    </button>
                    <button
                      type="button"
                      className="inline-flex items-center gap-1.5 rounded-lg border border-line px-2.5 py-1 text-[12px] font-medium text-ink-2 hover:bg-sunk transition"
                    >
                      <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                        <path d="M9.325 3.317a1.5 1.5 0 012.35 0 1.5 1.5 0 002.122.336 1.5 1.5 0 011.662 1.662 1.5 1.5 0 00.336 2.122 1.5 1.5 0 010 2.35 1.5 1.5 0 00-.336 2.122 1.5 1.5 0 01-1.662 1.662 1.5 1.5 0 00-2.122.336 1.5 1.5 0 01-2.35 0 1.5 1.5 0 00-2.122-.336 1.5 1.5 0 01-1.662-1.662 1.5 1.5 0 00-.336-2.122 1.5 1.5 0 010-2.35 1.5 1.5 0 00.336-2.122 1.5 1.5 0 011.662-1.662 1.5 1.5 0 002.122-.336z" />
                        <circle cx="10.5" cy="10" r="2.5" />
                      </svg>
                    </button>
                  </div>
                </div>

                {/* Big Accrued Cost Number - Synchronized Live with Active Architecture Option */}
                {(() => {
                  const liveMonthly =
                    activeOption?.ondemand_monthly_usd ??
                    activeOption?.monthly_usd ??
                    monthlyCost;

                  const currentItems =
                    activeOption?.items && activeOption.items.length > 0
                      ? activeOption.items.map((it) => ({
                          label: it.label,
                          monthly: it.monthly_usd,
                          sku: it.sku,
                        }))
                      : items && items.length > 0
                      ? items
                      : [
                          { label: "Compute x 1 (1-yr commitment)", monthly: liveMonthly * 0.28, sku: "ec2:t3.medium" },
                          { label: "Database (1-yr reserved)", monthly: liveMonthly * 0.38, sku: "rds:mysql-multi-az" },
                          { label: "Object storage (standard)", monthly: liveMonthly * 0.08, sku: "s3:general-purpose" },
                          { label: "Object storage (infrequent access)", monthly: liveMonthly * 0.05, sku: "s3:ia" },
                          { label: "Monitoring & CloudWatch", monthly: liveMonthly * 0.07, sku: "cloudwatch:logs" },
                          { label: "NAT Gateway x 1 & Egress", monthly: liveMonthly * 0.14, sku: "vpc:nat-gateway" },
                        ];

                  return (
                    <>
                      <div className="px-5 pt-4 pb-2">
                        <div className="text-3xl font-extrabold tracking-tight text-ink font-mono">
                          ${liveMonthly.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                        </div>
                        <div className="text-[12px] text-ink-3 mt-0.5">
                          Accrued Costs / Month • {selectedOption} ({cloud.toUpperCase()})
                        </div>
                      </div>

                      {/* Interactive Curve Chart (Screenshot 1) */}
                      <div className="relative px-5 py-2">
                        <div className="flex items-center gap-4 text-[11.5px] mb-3">
                          <span className="flex items-center gap-1.5 text-ink-2 font-medium">
                            <span className="h-2.5 w-2.5 rounded-full bg-[#5C4EE5]" />
                            Accrued (on-demand)
                          </span>
                          <span className="flex items-center gap-1.5 text-ink-3">
                            <span className="h-2.5 w-2.5 rounded-full bg-[#A78BFA]" />
                            With 1-yr commitment
                          </span>
                        </div>

                        <CostAccrualChart
                          onDemandMonthly={liveMonthly}
                          committedMonthly={
                            activeOption?.monthly_usd ?? liveMonthly
                          }
                        />
                      </div>

                      {/* Service Breakdown Table (Screenshot 1) */}
                      <div className="mt-2 flex-1 border-t border-line">
                        <div className="grid grid-cols-12 border-b border-line bg-canvas/40 px-5 py-2 text-[11px] font-semibold text-ink-3 uppercase tracking-wider">
                          <div className="col-span-6">Service</div>
                          <div className="col-span-3 text-right">Accrued Costs</div>
                          <div className="col-span-3 text-right">Previous Period</div>
                        </div>

                        <div className="divide-y divide-line/60">
                          {currentItems.map((it, idx) => (
                            <div
                              key={idx}
                              className="grid grid-cols-12 items-center px-5 py-2.5 text-[12px] hover:bg-sunk/50 transition"
                            >
                              <div className="col-span-6 flex items-center gap-2.5 min-w-0">
                                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded bg-[#FF9900]/10 text-[#FF9900]">
                                  <Icon
                                    icon={
                                      cloud === "aws"
                                        ? "logos:aws"
                                        : cloud === "gcp"
                                        ? "logos:google-cloud"
                                        : "logos:microsoft-azure"
                                    }
                                    className="h-3.5 w-3.5"
                                  />
                                </span>
                                <span className="font-medium text-ink truncate">{it.label}</span>
                              </div>
                              <div className="col-span-3 text-right font-mono font-semibold text-ink">
                                ${it.monthly.toFixed(2)}
                              </div>
                              <div className="col-span-3 text-right font-mono text-ink-3">
                                ${(it.monthly * 0.92).toFixed(2)}
                              </div>
                            </div>
                          ))}

                          {/* Summary Row */}
                          <div className="grid grid-cols-12 items-center px-5 py-2.5 text-[12px] bg-canvas/60 font-semibold border-t border-line">
                            <div className="col-span-6 text-ink">
                              Total Monthly Infrastructure ({selectedOption})
                            </div>
                            <div className="col-span-3 text-right font-mono text-[#5C4EE5] dark:text-[#A78BFA]">
                              ${liveMonthly.toFixed(2)}
                            </div>
                            <div className="col-span-3 text-right font-mono text-ink-3">
                              ${(liveMonthly * 0.92).toFixed(2)}
                            </div>
                          </div>
                        </div>
                      </div>
                    </>
                  );
                })()}
              </div>
            )}
          </section>
        </div>

        {/* ════════════════════════════════════════════════════════════════════
            DEVELOPER TOOLS & WHICHCLOUD TERRAFORM PROVIDER SUITE
           ════════════════════════════════════════════════════════════════════ */}
        <section className="mt-6 rounded-2xl border border-line bg-surface p-5 shadow-xs">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-3">
            <div>
              <h3 className="text-[14px] font-bold text-ink">
                WhichCloud Terraform Provider & Developer Tools
              </h3>
              <p className="text-[12px] text-ink-3 mt-0.5">
                Automate cloud cost management as Infrastructure as Code via the official WhichCloud Terraform Provider.
              </p>
            </div>

            {/* Dev Tools Navigation Tabs */}
            <div className="flex items-center gap-1 rounded-xl border border-line bg-canvas p-1 text-[12px]">
              <button
                type="button"
                onClick={() => setActiveDevTab("provider")}
                className={`rounded-lg px-3 py-1 font-medium transition ${
                  activeDevTab === "provider"
                    ? "bg-brand text-white shadow-xs"
                    : "text-ink-3 hover:text-ink"
                }`}
              >
                Terraform Provider
              </button>
              <button
                type="button"
                onClick={() => setActiveDevTab("cur")}
                className={`rounded-lg px-3 py-1 font-medium transition ${
                  activeDevTab === "cur"
                    ? "bg-brand text-white shadow-xs"
                    : "text-ink-3 hover:text-ink"
                }`}
              >
                AWS CUR 2.0 Module
              </button>
              <button
                type="button"
                onClick={() => setActiveDevTab("import")}
                className={`rounded-lg px-3 py-1 font-medium transition ${
                  activeDevTab === "import"
                    ? "bg-brand text-white shadow-xs"
                    : "text-ink-3 hover:text-ink"
                }`}
              >
                Terraform Import
              </button>
              <button
                type="button"
                onClick={() => setActiveDevTab("ai")}
                className={`rounded-lg px-3 py-1 font-medium transition ${
                  activeDevTab === "ai"
                    ? "bg-brand text-white shadow-xs"
                    : "text-ink-3 hover:text-ink"
                }`}
              >
                AI Copilot
              </button>
            </div>
          </div>

          {/* Tab 1: WhichCloud Terraform Provider */}
          {activeDevTab === "provider" && (
            <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div>
                <h4 className="text-[13px] font-semibold text-ink">
                  Automate FinOps Resources in Terraform
                </h4>
                <p className="mt-1 text-[12.5px] leading-relaxed text-ink-3">
                  With the WhichCloud provider, you can manage Cost Reports, report notifications, folders, and dashboards. The provider queries cloud data using WhichCloud Query Language (VQL).
                </p>
                <div className="mt-3 flex flex-wrap gap-2 text-[11.5px]">
                  <span className="rounded-md border border-line bg-canvas px-2 py-1 font-mono text-ink-2">
                    whichcloud_cost_report
                  </span>
                  <span className="rounded-md border border-line bg-canvas px-2 py-1 font-mono text-ink-2">
                    whichcloud_saved_filter
                  </span>
                  <span className="rounded-md border border-line bg-canvas px-2 py-1 font-mono text-ink-2">
                    whichcloud_folder
                  </span>
                </div>
              </div>

              <div className="overflow-hidden rounded-xl border border-line bg-canvas font-mono text-[11.5px]">
                <div className="flex items-center justify-between border-b border-line bg-surface/50 px-3 py-1.5 text-ink-3 text-[11px]">
                  <span>cost_report.tf snippet</span>
                  <span>whichcloud-sh/whichcloud</span>
                </div>
                <pre className="p-3 text-ink-2 leading-relaxed overflow-x-auto">
{`resource "whichcloud_folder" "app" {
  title = "Production Cloud Workload"
}

resource "whichcloud_cost_report" "service_summary" {
  folder_token = whichcloud_folder.app.token
  filter       = "costs.provider = '${cloud}'"
  title        = "${selectedOption} Monthly Accrual"
  groupings    = "region,service"
}`}
                </pre>
              </div>
            </div>
          )}

          {/* Tab 2: AWS CUR 2.0 Module */}
          {activeDevTab === "cur" && (
            <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div>
                <h4 className="text-[13px] font-semibold text-ink">
                  Vantage/WhichCloud AWS Integration Module
                </h4>
                <p className="mt-1 text-[12.5px] leading-relaxed text-ink-3">
                  Links your AWS master or member accounts with automated Cross-Account IAM Roles and Cost and Usage Report (CUR 2.0) Data Export. Supports multi-account telemetry ingestion.
                </p>
                <ul className="mt-2 space-y-1 text-[12px] text-ink-2">
                  <li>• Automatic CUR 2.0 parquet format data export</li>
                  <li>• S3 bucket creation with strict private ACLs</li>
                  <li>• Cross-account IAM role for WhichCloud autonomous analysis</li>
                </ul>
              </div>

              <div className="overflow-hidden rounded-xl border border-line bg-canvas font-mono text-[11.5px]">
                <div className="flex items-center justify-between border-b border-line bg-surface/50 px-3 py-1.5 text-ink-3 text-[11px]">
                  <span>cur2_integration.tf</span>
                  <span>whichcloud-integration/aws</span>
                </div>
                <pre className="p-3 text-ink-2 leading-relaxed overflow-x-auto">
{`module "whichcloud_aws_cur" {
  source            = "whichcloud-sh/whichcloud-integration/aws"
  cur_bucket_name   = "whichcloud-cur-${region}-billing"
  cur_bucket_region = "${region}"
  upgrade_to_cur_2  = true
}`}
                </pre>
              </div>
            </div>
          )}

          {/* Tab 3: Terraform Import */}
          {activeDevTab === "import" && (
            <div className="mt-4 space-y-3">
              <p className="text-[12.5px] text-ink-3 leading-relaxed">
                Bring existing cost reports and cloud monitoring resources created directly in the console into your Terraform state file.
              </p>

              <div className="flex items-center gap-3">
                <input
                  type="text"
                  value={importToken}
                  onChange={(e) => setImportToken(e.target.value)}
                  placeholder="rprt_token..."
                  className="w-72 rounded-xl border border-line bg-canvas px-3 py-1.5 font-mono text-[12px] text-ink outline-none focus:border-brand"
                />
                <button
                  type="button"
                  onClick={() => {
                    navigator.clipboard.writeText(`terraform import whichcloud_cost_report.demo_report ${importToken}`);
                    setCopiedImportCmd(true);
                    setTimeout(() => setCopiedImportCmd(false), 2000);
                  }}
                  className="rounded-xl border border-line bg-canvas px-3.5 py-1.5 text-[12px] font-semibold text-ink hover:bg-sunk transition"
                >
                  {copiedImportCmd ? "Copied Command!" : "Copy Import Command"}
                </button>
              </div>

              <div className="rounded-xl border border-line bg-canvas p-3 font-mono text-[12px] text-brand">
                terraform import whichcloud_cost_report.demo_report {importToken}
              </div>
            </div>
          )}

          {/* Tab 4: AI Copilot */}
          {activeDevTab === "ai" && (
            <div className="mt-4 space-y-3">
              <p className="text-[12.5px] text-ink-3">
                Tell AI to modify your Terraform files (e.g. inject cost guardrails, add multi-AZ standby, or add budget alerts).
              </p>

              <div className="flex gap-2">
                <input
                  type="text"
                  value={aiPrompt}
                  onChange={(e) => setAiPrompt(e.target.value)}
                  placeholder="e.g. Add AWS Bedrock LLM cost tracking filters and CloudWatch budget alarms..."
                  className="flex-1 rounded-xl border border-line bg-canvas px-3 py-2 text-[12.5px] text-ink outline-none focus:border-brand"
                />
                <button
                  type="button"
                  onClick={() => handleApplyAi()}
                  disabled={aiLoading || !aiPrompt.trim()}
                  className="rounded-xl bg-brand px-4 py-2 text-[12.5px] font-semibold text-white transition hover:bg-brand-strong disabled:opacity-60"
                >
                  {aiLoading ? "Injecting…" : "Apply to Terraform"}
                </button>
              </div>

              {aiNotice && (
                <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-2 text-[12px] text-emerald-500">
                  {aiNotice}
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

// Fallback generator if backend API is temporarily offline
function getDefaultFallbackFiles(
  cloud: CloudId,
  option: string,
  cost: number,
  region: string,
  desc: string = ""
) {
  const d = desc.toLowerCase();
  const computeSku = d.includes("video")
    ? "c6g.xlarge"
    : d.includes("batch")
    ? "t3.medium"
    : "t4g.large";
  const computeCount = option === "Cheapest" ? 1 : option === "Most reliable" ? 2 : 3;
  const engine = d.includes("mysql") ? "mysql" : "postgres";
  const engineVer = engine === "postgres" ? "15.4" : "8.0";
  const port = engine === "postgres" ? 5432 : 3306;
  const dbSku = option === "Cheapest" ? "db.t4g.micro" : "db.t3.medium";
  const multiAz = option !== "Cheapest";
  const storageGb = d.includes("500 gb") ? 500 : 50;

  return {
    "main.tf": `# WhichCloud Automated Terraform Architecture
# Target Cloud: ${cloud.toUpperCase()}
# Tier: ${option} ($${cost.toFixed(2)}/mo)
# Region: ${region}

terraform {
  required_version = ">= 1.0.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.48.0"
    }
    whichcloud = {
      source  = "whichcloud-sh/whichcloud"
      version = "~> 1.2.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

resource "aws_vpc" "main" {
  cidr_block           = "10.0.0.0/16"
  enable_dns_hostnames = true
  tags = {
    Name        = "whichcloud-vpc"
    Environment = "production"
  }
}
`,
    "variables.tf": `variable "aws_region" {
  type    = string
  default = "${region}"
}

variable "project_name" {
  type    = string
  default = "whichcloud-app"
}
`,
    "outputs.tf": `output "vpc_id" {
  value       = aws_vpc.main.id
  description = "The VPC ID"
}
`,
    "modules/vpc.tf": `# Reusable VPC Networking Module
module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.0"

  name = "whichcloud-${cloud}-vpc"
  cidr = "10.0.0.0/16"

  azs             = ["${region}a", "${region}b", "${region}c"]
  private_subnets = ["10.0.1.0/24", "10.0.2.0/24", "10.0.3.0/24"]
  public_subnets  = ["10.0.101.0/24", "10.0.102.0/24", "10.0.103.0/24"]

  enable_nat_gateway = true
  single_nat_gateway = ${option === "Cheapest"}

  tags = {
    Environment = "production"
    Tier        = "${option}"
  }
}
`,
    "modules/compute.tf": `# Reusable Compute Cluster Module
module "compute_cluster" {
  source = "./modules/compute"

  cluster_name    = "whichcloud-prod-cluster"
  instance_type   = "${computeSku}"
  min_capacity    = ${computeCount}
  max_capacity    = ${computeCount * 3}
  vpc_id          = module.vpc.vpc_id
  private_subnets = module.vpc.private_subnets

  target_cpu_utilization = 70.0
}
`,
    "modules/database.tf": `# Reusable Managed Database Module
module "managed_db" {
  source = "./modules/database"

  identifier             = "whichcloud-prod-db"
  allocated_storage      = ${storageGb}
  engine                 = "${engine}"
  engine_version         = "${engineVer}"
  port                   = ${port}
  instance_class         = "${dbSku}"
  multi_az               = ${multiAz}
  vpc_security_group_ids = [module.vpc.default_security_group_id]
}
`,
    "modules/storage.tf": `# Reusable Object Storage & Cache Module
resource "aws_s3_bucket" "app_storage" {
  bucket        = "whichcloud-prod-storage-${region}"
  force_destroy = false

  tags = {
    Environment = "production"
    Tier        = "${option}"
  }
}
`,
    "cost_reports.tf": `provider "whichcloud" {
  api_token = var.whichcloud_api_token
}

resource "whichcloud_folder" "tier_folder" {
  title = "Architecture - ${option}"
}

resource "whichcloud_cost_report" "main_report" {
  folder_token = whichcloud_folder.tier_folder.token
  filter       = "costs.provider = '${cloud}'"
  title        = "${option} Cost Overview"
  groupings    = "region,service"
}
`,
    "dev.tfvars": `environment = "dev"
aws_region = "${region}"
compute_instance_type = "t4g.small"
compute_count = 1
database_instance_class = "db.t4g.micro"
database_multi_az = false
storage_gb = 20
`,
    "prod.tfvars": `environment = "prod"
aws_region = "${region}"
compute_instance_type = "${computeSku}"
compute_count = ${computeCount}
database_instance_class = "${dbSku}"
database_multi_az = ${multiAz}
storage_gb = ${storageGb}
`,
    "terraform.tfvars": `environment = "prod"
aws_region = "${region}"
compute_instance_type = "${computeSku}"
compute_count = ${computeCount}
database_instance_class = "${dbSku}"
database_multi_az = ${multiAz}
storage_gb = ${storageGb}
`,
    "terraform.tfvars.example": `aws_region = "${region}"
project_name = "whichcloud-prod"
whichcloud_api_token = "YOUR_WHICHCLOUD_API_TOKEN"
`,
    "README.md": `# WhichCloud Terraform Architecture
Generated automatically for: ${option} ($${cost.toFixed(2)}/mo)
Region: ${region}

### Quickstart
\`\`\`bash
terraform init
terraform plan
terraform apply
\`\`\`
`,
  };
}

export default function TerraformPage() {
  return (
    <Suspense
      fallback={
        <div className="flex h-screen items-center justify-center bg-canvas text-ink-2 font-mono text-[13px]">
          Loading WhichCloud Terraform Studio...
        </div>
      }
    >
      <TerraformStudioContent />
    </Suspense>
  );
}
