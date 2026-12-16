import { PriceIndex } from "@/components/prices/PriceIndex";
import { api, type CatalogRow } from "@/lib/api";
import {
  DEFAULT_PRICE_TICKER_CAPTURED_AT,
  DEFAULT_PRICE_TICKER_ROWS,
} from "@/lib/defaultLandingData";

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

  /* The page body is a client component, not markup rendered here.
     Whatever this function could reach is baked until the next
     regeneration, and when that was the 12-row sample -- a free-tier
     backend still asleep -- every visitor got "Offline sample" until then.
     The browser can wait out a cold start and this function cannot, so what
     is handed over is the server's best effort plus the means to finish the
     job. */
  return (
    <PriceIndex
      initial={{ rows, total, live: liveCatalog, fetchedAt }}
      fallbackCapturedAt={DEFAULT_PRICE_TICKER_CAPTURED_AT}
    />
  );
}
