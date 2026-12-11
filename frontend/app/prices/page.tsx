import { PriceTable } from "@/components/prices/PriceTable";
import { api, freshness, type CatalogRow } from "@/lib/api";
import { DEFAULT_PRICE_TICKER_ROWS } from "@/lib/defaultLandingData";

export const revalidate = 86400;

export const metadata = {
  title: "Price index | WhichCloud",
  description:
    "Every machine type WhichCloud prices, on AWS, Azure and Google, at the providers' own published rates.",
};

/**
 * The catalog, readable.
 *
 * Every other page quotes these numbers; this is where you check them. It is
 * the page the whole site's argument rests on, so it shows the rows rather
 * than a summary of them, and says when each was fetched.
 */
export default async function PricesPage() {
  let rows: CatalogRow[] = DEFAULT_PRICE_TICKER_ROWS;
  /* The date the FALLBACK rows were captured, and nothing else.
     It used to be the initial value of a single `fetchedAt` that the live
     response overwrote -- so when the catalog could not be reached, the
     page announced "Last updated: 2026-09-09 UTC" as though it had asked
     and been told. Kept separate now, and only ever rendered next to an
     explicit notice that these are the baked-in rows. */
  const FALLBACK_CAPTURED_AT = "2026-09-09T05:20:27.630370+00:00";
  let fetchedAt = "";
  let total: number | undefined;
  /* Did the live request actually succeed?
     This was `if (!rows.length) failed = true` -- and `rows` is seeded with
     DEFAULT_PRICE_TICKER_ROWS above, which is never empty, so `failed` could
     not become true and the whole branch below was dead. An unreachable
     backend rendered twelve stale rows under "Every machine, and what it
     costs" with no indication anything had gone wrong. Raising the timeout
     made that rarer; it did not make it honest. */
  let liveCatalog = false;

  try {
    /* TWENTY SECONDS, not two and a half.
       Nobody waits on this. The route is statically prerendered, so there
       is always a baked render to serve, and a revalidation serves the
       stale page while it runs -- the only thing a long timeout costs is
       build time. A short one cost the thing the page is for: the first
       build after a deploy raced a Render free-tier instance coming back
       from sleep, lost, and baked in the 12-row fallback. Production
       served "Showing 12 rows for this region" under "Every machine, and
       what it costs" until the next revalidation happened to catch the
       backend awake. */
    const timeout = new Promise<never>((_, reject) =>
      setTimeout(() => reject(new Error("catalog timeout")), 20_000),
    );
    /* THE WHOLE REGION, in one request.
       This page used to ask for 500 rows ordered by price, which returns the
       500 CHEAPEST machines -- in this region they stop at 8 vCPU, while the
       catalog reaches 896. Sorting the table by vCPU descending therefore
       showed an 8-vCPU box as the largest machine on offer, under a heading
       reading "Every machine, and what it costs". Someone looking for a big
       instance concluded the catalog was wrong.

       Asking in size bands and merging fixed the ends but still dropped ten
       mid-range tiers (6, 14, 22-30, 40-52), because each band returns its
       own cheapest rows. There is no arrangement of capped requests that
       covers a set without holes, so the cap moved instead: the region's
       whole on-demand compute set is 2,245 rows and 523KB, served in ~50ms,
       and the table pages it client-side. `sort=size` so that if the cap
       ever truncates this again, it truncates the cheap end -- which every
       other page on the site already quotes -- not the large one. */
    const response = await Promise.race([
      api.catalog({ region: "india", sort: "size", limit: 3000 }),
      timeout,
    ]);
    if (response.rows.length) {
      rows = response.rows;
      fetchedAt = rows[0]?.fetched_at ?? "";
      total = response.total;
      liveCatalog = true;
    }
  } catch {
    // Keep the baked-in rows so the page still shows something useful, but
    // leave `liveCatalog` false so it says which rows these are.
  }

  return (
    <div className="mx-auto max-w-6xl px-6 py-14">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-mono text-[13.5px] uppercase tracking-[0.14em] text-accent font-medium">
          Price index
        </div>
        {liveCatalog && fetchedAt ? (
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
            Offline sample · captured {FALLBACK_CAPTURED_AT.slice(0, 10)} UTC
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

      {!liveCatalog && (
        <p className="mt-8 rounded-xl border border-caution/40 bg-caution-wash p-4 text-[14px] text-caution">
          <strong className="font-semibold">
            These are not the live prices.
          </strong>{" "}
          The catalog could not be reached, so this is a small sample baked
          into the page when it was built — {rows.length} rows of the ~2,200
          this region holds. Reload in a moment; the service may be waking up.
        </p>
      )}

      <div className="mt-10">
        <PriceTable rows={rows} total={total} region="Mumbai · ap-south-1 · centralindia · asia-south1" />
      </div>

      <div className="mt-6 space-y-1.5 font-mono text-[13px] font-medium text-ink-3">
        {liveCatalog && fetchedAt && <p>Fetched {freshness(fetchedAt)}.</p>}
        <p>
          On-demand Linux, no commitment. Spot and committed-use rates are
          cheaper and are used by the engine where a workload allows them.
        </p>
        <p>
          {/* "All" only when it IS all. The cap is 3,000 and this region
              holds 2,245, but another region could exceed it, and then
              this line would be a false claim rather than a stale one. */}
          {!liveCatalog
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
