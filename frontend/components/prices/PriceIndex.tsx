"use client";

import { useEffect, useState } from "react";
import { PriceTable } from "@/components/prices/PriceTable";
import { api, freshness, type CatalogRow } from "@/lib/api";

/**
 * What the server managed to render, handed to the browser to finish.
 *
 * `live` is whether the catalog actually answered, which is NOT the same as
 * `rows` being non-empty: the baked fallback is never empty, and judging by
 * its length once made an unreachable backend look healthy.
 */
export type PriceIndexSnapshot = {
  rows: CatalogRow[];
  total?: number;
  live: boolean;
  fetchedAt: string;
};

type Recovery = "idle" | "fetching" | "failed";

/**
 * The page body of /prices: heading, freshness, table, and the notes under it.
 *
 * It is a client component for one reason. The route is statically generated
 * and regenerated on a timer, and whatever the server could reach at that
 * moment is what every visitor gets until the next regeneration. When that
 * moment fell while the free-tier backend was asleep, the server baked the
 * 12-row sample and every visitor was served "Offline sample" until the next
 * regeneration -- while the backend was perfectly healthy again within the
 * minute.
 *
 * The browser does not have that problem: `fetchThroughWake` waits out a cold
 * start for about a minute and retries. So a page that arrives holding only
 * the sample asks for the real catalog itself and swaps it in. The sample is
 * still what is painted first, and it is still labelled as a sample for as
 * long as it is on screen -- recovery changes which rows are shown, never
 * what they are called.
 */
export function PriceIndex({
  initial,
  fallbackCapturedAt,
}: {
  initial: PriceIndexSnapshot;
  /** When the baked sample was captured, and nothing else. Only ever shown
   *  next to the notice that it is a sample. */
  fallbackCapturedAt: string;
}) {
  const [snap, setSnap] = useState<PriceIndexSnapshot>(initial);
  const [recovery, setRecovery] = useState<Recovery>(
    initial.live ? "idle" : "fetching",
  );

  useEffect(() => {
    if (initial.live) return;
    let cancelled = false;
    api
      .catalog({ region: "india", sort: "size", limit: 3000 })
      .then((response) => {
        if (cancelled) return;
        if (!response.rows.length) {
          setRecovery("failed");
          return;
        }
        setSnap({
          rows: response.rows,
          total: response.total,
          live: true,
          fetchedAt: response.rows[0]?.fetched_at ?? "",
        });
        setRecovery("idle");
      })
      .catch(() => {
        if (!cancelled) setRecovery("failed");
      });
    return () => {
      cancelled = true;
    };
  }, [initial.live]);

  const { rows, total, live, fetchedAt } = snap;

  return (
    <div className="mx-auto max-w-6xl px-6 py-14">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-mono text-[13.5px] uppercase tracking-[0.14em] text-accent font-medium">
          Price index
        </div>
        {live && fetchedAt ? (
          <div
            data-testid="prices-last-updated"
            className="rounded-full border border-line bg-surface px-3 py-1 font-mono text-[12px] text-ink-2"
          >
            {/* One timestamp. It used to print the UTC date and then the
                same instant again in the viewer's timezone, both inside a
                label that said UTC. */}
            Last updated: {freshness(fetchedAt)}
          </div>
        ) : (
          <div
            data-testid="prices-stale-notice"
            className="rounded-full border border-caution/40 bg-caution-wash px-3 py-1 font-mono text-[12px] text-caution"
          >
            {recovery === "fetching"
              ? "Offline sample · loading live prices"
              : `Offline sample · captured ${fallbackCapturedAt.slice(0, 10)} UTC`}
          </div>
        )}
      </div>
      <h1 className="mt-3 text-balance text-[clamp(1.75rem,3.4vw,2.375rem)] font-semibold leading-[1.06] tracking-[-0.03em]">
        Every machine, and what it costs
      </h1>
      <p className="mt-4 max-w-2xl text-[17px] leading-relaxed text-ink-2">
        The catalog the rest of the site prices against. These are the
        providers&apos; own published on-demand rates, not estimates and not
        marked up. Search it, sort it, check any row against the provider.
      </p>

      {!live && (
        <p
          role="status"
          className="mt-8 rounded-xl border border-caution/40 bg-caution-wash p-4 text-[14px] text-caution"
        >
          <strong className="font-semibold">
            These are not the live prices.
          </strong>{" "}
          {recovery === "fetching"
            ? `This is a small sample baked into the page when it was built — ${rows.length} rows of the ~2,200 this region holds. The live catalog is loading now; the service may be waking up, which can take up to a minute.`
            : `The catalog could not be reached, so this is a small sample baked into the page when it was built — ${rows.length} rows of the ~2,200 this region holds. Reload in a moment; the service may be waking up.`}
        </p>
      )}

      <div className="mt-10">
        <PriceTable
          rows={rows}
          total={total}
          region="Mumbai · ap-south-1 · centralindia · asia-south1"
        />
      </div>

      <div className="mt-6 space-y-1.5 font-mono text-[13px] font-medium text-ink-3">
        {live && fetchedAt && <p>Fetched {freshness(fetchedAt)}.</p>}
        <p>
          On-demand Linux, no commitment. Spot and committed-use rates are
          cheaper and are used by the engine where a workload allows them.
        </p>
        <p>
          {/* "All" only when it IS all. The cap is 3,000 and this region
              holds 2,245, but another region could exceed it, and then
              this line would be a false claim rather than a stale one. */}
          {!live
            ? `Showing ${rows.length.toLocaleString()} offline sample rows.`
            : total && rows.length >= total
              ? `All ${total.toLocaleString()} machines priced in this region, 1 vCPU to ${Math.max(...rows.map((r) => r.vcpu ?? 0)).toLocaleString()}. Search, filter or sort above to find a size.`
              : total
                ? `The ${rows.length.toLocaleString()} largest of ${total.toLocaleString()} machines priced in this region.`
                : `Showing ${rows.length.toLocaleString()} rows for this region.`}
        </p>
      </div>
    </div>
  );
}
