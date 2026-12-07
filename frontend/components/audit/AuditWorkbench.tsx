"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useAuth } from "@clerk/nextjs";
import { SignInButton } from "@clerk/nextjs";
import {
  api,
  money,
  ApiError,
  type AuditReport,
  type UpgradePrompt,
} from "@/lib/api";
import { CostReport } from "./CostReport";

/**
 * The audit results view.
 *
 * The design rule it follows: a saving with no trade-off attached is a
 * sales figure, not a finding. Every row carries what the technique
 * costs you, and what a billing export CANNOT confirm about whether it
 * applies at all — because a CUR gives a service and a total, and says
 * nothing about whether the workload tolerates an interruption.
 */
export function AuditWorkbench() {
  const [report, setReport] = useState<AuditReport | null>(null);
  const [generatedFor, setGeneratedFor] = useState<{ filename: string; time: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [upgrade, setUpgrade] = useState<UpgradePrompt | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const reqIdRef = useRef(0);

  const { isLoaded, isSignedIn, getToken } = useAuth();

  /** Megabytes this person's plan actually allows, or null while unknown.
   *
   *  The label said a flat "Up to 25 MB" and no longer had any relation to
   *  what the route enforces: `/audit` sizes the ceiling from the plan
   *  (0 on Free, 50 on Pro, 200 on Team), so 25 was wrong in every
   *  direction at once -- it under-sold both paid tiers and promised the
   *  free tier an upload that is refused outright. */
  const [allowanceMb, setAllowanceMb] = useState<number | null>(null);

  useEffect(() => {
    if (!isLoaded || !isSignedIn) return;
    let live = true;
    void (async () => {
      try {
        const token = await getToken();
        if (!token || !live) return;
        const me = await api.billingMe(token);
        if (live) setAllowanceMb(me.limits.bill_audit_mb ?? null);
      } catch {
        // A failed lookup must not block the upload -- the server is the
        // one that enforces this, and the label is only a courtesy.
        if (live) setAllowanceMb(null);
      }
    })();
    return () => {
      live = false;
    };
  }, [isLoaded, isSignedIn, getToken]);

  const upload = useCallback(async function upload(file: File) {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const reqId = ++reqIdRef.current;

    setBusy(true);
    setError(null);
    setUpgrade(null);
    setReport(null);
    setGeneratedFor(null);
    setExpanded(null);
    try {
      // `/audit` resolves a plan before it reads a byte, so it needs the
      // session token. None was sent, which is why this feature answered
      // 401 for everyone including signed-in paying users.
      const token = (await getToken()) ?? undefined;
      const res = await api.audit(file, controller.signal, token);
      if (controller.signal.aborted || reqId !== reqIdRef.current) return;
      setReport(res);
      setGeneratedFor({
        filename: file.name,
        time: new Date().toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        }),
      });
    } catch (e) {
      if (controller.signal.aborted || reqId !== reqIdRef.current) return;
      // A plan limit is an offer, not a failure: it gets the upgrade card
      // rather than a red error box saying something went wrong.
      if (e instanceof ApiError && e.needsUpgrade && e.upgrade) {
        setUpgrade(e.upgrade);
      } else {
        setError(e instanceof Error ? e.message : "Could not read that file.");
      }
      setReport(null);
    } finally {
      if (!controller.signal.aborted && reqId === reqIdRef.current) {
        setBusy(false);
      }
    }
  }, [getToken]);

  return (
    <div className="flex flex-col gap-6">
      {/* A file picker that cannot succeed is worse than no file picker.
          `/audit` needs a signed-in caller, so a signed-out visitor used
          to choose a file, wait, and get the raw text "Send the Clerk
          session token as `Authorization: Bearer <token>`" in a red box.
          Ask for the sign-in first instead. Clerk's `isLoaded` gate
          matters here: before it resolves, `isSignedIn` is false, and
          flashing "sign in" at someone who already is reads as being
          signed out. */}
      {!isLoaded ? (
        /* Three states, not two. Gating only on `isLoaded && !isSignedIn`
           meant that while Clerk was still reading the cookie the ELSE
           branch ran, so a signed-out visitor was shown the working file
           picker for a moment: long enough to click it and choose a file,
           after which the gate swapped in and the upload they had just
           started went nowhere. Neither answer is known yet, so this says
           neither -- it holds the same shape so the panel does not jump. */
        <div
          aria-busy="true"
          className="flex flex-col items-center gap-2 rounded-xl border-2 border-dashed border-line bg-sunk px-6 py-10 text-center"
        >
          <span className="text-sm font-semibold text-ink-3">
            Checking your session…
          </span>
        </div>
      ) : !isSignedIn ? (
        <div className="flex flex-col items-center gap-3 rounded-xl border-2 border-dashed border-line-strong bg-sunk px-6 py-10 text-center">
          <span className="text-sm font-semibold text-ink">
            Sign in to audit a bill
          </span>
          <span className="max-w-md text-xs leading-relaxed text-ink-3">
            The audit reads your export against your plan&apos;s size
            allowance, so it needs to know who you are. The file itself is
            still never stored.
          </span>
          <SignInButton mode="modal">
            <button
              type="button"
              className="rounded-lg bg-accent px-4 py-2 text-[13px] font-semibold text-canvas transition-opacity hover:opacity-90"
            >
              Sign in
            </button>
          </SignInButton>
        </div>
      ) : (
        <label className="flex cursor-pointer flex-col items-center gap-2 rounded-xl border-2 border-dashed border-line-strong bg-sunk px-6 py-10 text-center hover:border-line-strong">
          <span className="text-sm font-semibold text-ink">
            {busy ? "Reading…" : "Choose a billing export (.csv)"}
          </span>
          <span className="text-xs text-ink-3">
            {allowanceMb && allowanceMb > 0
              ? `Up to ${allowanceMb} MB on your plan. `
              : ""}
            Credits and refunds are skipped — they are not spend.
          </span>
          <input
            type="file"
            accept=".csv,text/csv"
            className="hidden"
            disabled={busy}
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (file) void upload(file);
            }}
          />
        </label>
      )}

      {upgrade && (
        <div className="rounded-xl border border-accent/40 bg-accent/5 p-4 text-sm leading-relaxed text-ink">
          <p>{upgrade.detail}</p>
          <Link
            href={upgrade.upgrade_url}
            className="mt-3 inline-block rounded-lg bg-accent px-4 py-2 text-[13px] font-semibold text-canvas transition-opacity hover:opacity-90"
          >
            Upgrade to {upgrade.plan_name}
          </Link>
        </div>
      )}

      {error && (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm leading-relaxed text-red-800">
          {error}
        </div>
      )}

      {generatedFor && report && (
        <div
          data-testid="generated-for-stamp"
          className="text-xs font-mono text-ink-3"
        >
          Generated for: {generatedFor.filename.slice(0, 60)} at {generatedFor.time}
        </div>
      )}

      {report && (
        <>
          <section className="rounded-xl border border-line bg-surface p-5">
            <div className="flex flex-wrap items-baseline justify-between gap-4">
              <div>
                <div className="text-xs uppercase tracking-wide text-ink-3">
                  On this bill
                </div>
                <div className="font-mono text-2xl font-semibold tabular-nums text-ink">
                  {money(report.total_monthly_usd)}
                </div>
                <div className="mt-0.5 text-xs text-ink-3">
                  {report.lines_read.toLocaleString()} line(s) read
                </div>
              </div>
              <div className="text-right">
                <div className="text-xs uppercase tracking-wide text-emerald-700">
                  Worth investigating
                </div>
                <div className="font-mono text-2xl font-semibold tabular-nums text-emerald-700">
                  {money(report.total_saving_usd)}
                </div>
                <div className="mt-0.5 text-xs text-ink-3">
                  {report.saving_pct}% of the bill
                </div>
              </div>
            </div>
            {/* HOW THE HEADLINE WAS COMPUTED. Without this the number is
                unfalsifiable, and the obvious reading of it — add every
                finding up — is the wrong one. */}
            <p className="mt-3 border-t border-line pt-3 text-xs leading-relaxed text-ink-2">
              {report.saving_basis}
            </p>
          </section>

          {/* WHAT IS THERE, before what to change. A reader's first
              question about their own bill is where the money went, and
              a findings list answers a question they have not asked yet. */}
          <CostReport rows={report.breakdown} warnings={report.warnings} />

          <section className="rounded-xl border border-line bg-surface">
            <h2 className="border-b border-line px-4 py-3 text-sm font-semibold text-ink">
              Findings
            </h2>
            <ul className="divide-y divide-line">
              {report.findings.map((f) => {
                const key = f.service + f.technique_id;
                const open = expanded === key;
                return (
                  <li key={key} className="px-4 py-3">
                    <button
                      onClick={() => setExpanded(open ? null : key)}
                      className="flex w-full items-baseline justify-between gap-4 text-left"
                    >
                      <div className="min-w-0">
                        <div className="truncate text-sm font-medium text-ink">
                          {f.technique}
                        </div>
                        <div className="truncate text-xs text-ink-3">
                          {f.service} · {money(f.monthly_usd)}/month today
                        </div>
                      </div>
                      <div className="shrink-0 font-mono text-sm tabular-nums text-emerald-700">
                        −{money(f.saved_monthly_usd)}
                      </div>
                    </button>

                    {open && (
                      <div className="mt-3 flex flex-col gap-3 border-l-2 border-line pl-3">
                        <p className="text-sm leading-relaxed text-ink-2">
                          {f.summary}
                        </p>

                        {/* NOT MEASURED, AND IT SAYS SO. The Design path
                            prices the swap against the catalog; this one
                            estimates from a cited figure, and blurring
                            the two would be the dishonesty the whole
                            project is against. */}
                        {!f.measured && (
                          <p className="text-xs leading-relaxed text-ink-2">
                            <span className="font-semibold">Estimated</span>, not
                            measured — a billing export gives a service and a
                            total, not the instance family needed to price the
                            swap exactly. Basis: {f.basis}
                          </p>
                        )}

                        {f.needs_confirmation.length > 0 && (
                          <div>
                            <div className="text-xs font-semibold text-amber-800">
                              Only applies if — a bill cannot tell us these
                            </div>
                            <ul className="mt-1 list-disc space-y-0.5 pl-5">
                              {f.needs_confirmation.map((c) => (
                                <li key={c} className="text-xs leading-relaxed text-amber-900">
                                  {c}
                                </li>
                              ))}
                            </ul>
                          </div>
                        )}

                        {f.tradeoffs.length > 0 && (
                          <div>
                            <div className="text-xs font-semibold text-ink">
                              What it costs you
                            </div>
                            <ul className="mt-1 list-disc space-y-0.5 pl-5">
                              {f.tradeoffs.map((t) => (
                                <li key={t} className="text-xs leading-relaxed text-ink-2">
                                  {t}
                                </li>
                              ))}
                            </ul>
                          </div>
                        )}

                        {f.tool && (
                          <div className="text-xs text-ink-2">
                            Implemented with{" "}
                            {f.tool_url ? (
                              <a
                                href={f.tool_url}
                                target="_blank"
                                rel="noreferrer"
                                className="font-medium text-blue-700 underline"
                              >
                                {f.tool}
                              </a>
                            ) : (
                              <span className="font-medium">{f.tool}</span>
                            )}
                          </div>
                        )}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          </section>

          {/* COVERAGE, HONESTLY. "We looked and found nothing" and "we did
              not look" are different claims, and dropping the second is
              how a report implies completeness it does not have. */}
          {report.reviewed_no_finding.length > 0 && (
            <section className="rounded-xl border border-line bg-surface">
              <h2 className="border-b border-line px-4 py-3 text-sm font-semibold text-ink">
                Reviewed, nothing found
              </h2>
              <ul className="divide-y divide-line">
                {report.reviewed_no_finding.map((r) => (
                  <li key={r.service} className="px-4 py-2.5">
                    <div className="flex items-baseline justify-between gap-4">
                      <span className="text-sm text-ink">{r.service}</span>
                      <span className="font-mono text-sm tabular-nums text-ink-3">
                        {money(r.monthly_usd)}
                      </span>
                    </div>
                    <div className="mt-0.5 text-xs leading-relaxed text-ink-3">
                      {r.why}
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </div>
  );
}
