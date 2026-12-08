import { test, expect } from "@playwright/test";
import { buildFallbackRecommendation } from "@/lib/fallbackRecommendation";
import type { CloudId, Recommendation } from "@/lib/api";

/**
 * The offline fallback must not name another cloud's products.
 *
 * `buildFallbackRecommendation` is what renders when the backend cannot be
 * reached, which on Render's free tier is routine. It was written per cloud
 * almost everywhere -- regions, instance SKUs, every price has three
 * branches -- but a dozen user-visible strings were two-way ternaries of the
 * form `cloud === "aws" ? <AWS name> : <GCP name>`. So an Azure estimate
 * described itself with "Cloud SQL Standby", "Cloud Storage DR Vault",
 * "Compute Engine Cluster" and "Azure SQL" (which is SQL Server, not the
 * Postgres service being quoted), replicating into `ap-south-2`, an AWS
 * region, on `GP3`, an AWS disk type.
 *
 * None of that is catchable by a typechecker and none of it shows up on the
 * AWS path, which is the one anybody developing this looks at. So it is
 * asserted here: for each cloud, no string anywhere in the recommendation
 * may contain a marker belonging to one of the other two.
 *
 * These run under Playwright because it is the runner this package already
 * has; there is nothing browser-related about them.
 */

/* Product and region names unique enough that their presence in a plan for
   a different cloud is unambiguous. Deliberately not "VPC" (GCP uses it),
   "NAT Gateway" (AWS and Azure both), "Redis" or "Multi-AZ" (generic). */
const MARKERS: Record<CloudId, RegExp[]> = {
  aws: [
    /\bAmazon\b/,
    /\bAWS\b/,
    /\bS3\b/,
    /\bRDS\b/,
    /\bCloudFront\b/,
    /\bCloudWatch\b/,
    /\bGuardDuty\b/,
    /\bECS\b|\bFargate\b/,
    /\bGP3\b/,
    /\bGraviton\b/,
    /\bIntelligent-Tiering\b/,
    /\bap-south-\d/,
    /\bEBS\b/,
  ],
  gcp: [
    /\bCloud SQL\b/,
    /\bCloud Storage\b/,
    /\bCompute Engine\b/,
    /\bCloud CDN\b/,
    /\bMemorystore\b/,
    /\bBigQuery\b/,
    /\basia-south\d/,
    /\bpd-(ssd|standard)\b/,
    /\bNearline\b|\bColdline\b/,
    /\bAxion\b/,
    /\bActive Assist\b/,
  ],
  azure: [
    /\bAzure\b/,
    /\bBlob\b/,
    /\bFront Door\b/,
    /\bKey Vault\b/,
    /\bStandard_[A-Z]/,
    /\bcentralindia\b/,
    /\bCentral India\b/,
    /\bSouth India\b/,
    /\bCobalt\b/,
  ],
};

/** Every string in the recommendation, with a path so a failure is locatable. */
function strings(value: unknown, path = "$"): [string, string][] {
  if (typeof value === "string") return [[path, value]];
  if (Array.isArray(value)) {
    return value.flatMap((v, i) => strings(v, `${path}[${i}]`));
  }
  if (value && typeof value === "object") {
    return Object.entries(value).flatMap(([k, v]) => strings(v, `${path}.${k}`));
  }
  return [];
}

/* Two descriptions: one that trips every optional branch (the DR standby
   nodes only appear on a high budget at the "Most optimized" tier, which is
   where four of the mislabels lived), and a plain one. */
const DESCRIPTIONS = [
  "fintech payments platform, 60000 DAU, budget 4000/mo, high availability, cannot go down, PCI",
  "small internal mysql tool for 50 people, budget 300",
];

const CLOUDS: CloudId[] = ["aws", "gcp", "azure"];

for (const cloud of CLOUDS) {
  for (const [i, desc] of DESCRIPTIONS.entries()) {
    test(`the offline ${cloud} plan names no other cloud's products (workload ${i + 1})`, () => {
      const rec: Recommendation = buildFallbackRecommendation(desc, cloud);
      const foreign = CLOUDS.filter((c) => c !== cloud);
      const offences: string[] = [];

      for (const [path, text] of strings(rec)) {
        for (const other of foreign) {
          for (const marker of MARKERS[other]) {
            if (marker.test(text)) {
              offences.push(`${path}: ${JSON.stringify(text)} matches ${other} marker ${marker}`);
            }
          }
        }
      }

      expect(offences, offences.join("\n")).toEqual([]);
    });
  }
}

test("the offline plan is still recognisably about the cloud it is for", () => {
  /* The inverse of the test above, which a sufficiently generic plan could
     pass by naming no products at all. */
  for (const cloud of CLOUDS) {
    const rec = buildFallbackRecommendation(DESCRIPTIONS[0], cloud);
    const text = strings(rec)
      .map(([, v]) => v)
      .join("\n");
    const hits = MARKERS[cloud].filter((m) => m.test(text)).length;
    expect(hits, `${cloud} plan mentions only ${hits} of its own products`).toBeGreaterThanOrEqual(4);
    expect(rec.provider).toBe(cloud);
  }
});

test("every cloud gets its own DR region, not AWS's", () => {
  const seen = new Set<string>();
  for (const cloud of CLOUDS) {
    const rec = buildFallbackRecommendation(DESCRIPTIONS[0], cloud);
    const standby = rec.options
      .flatMap((o) => o.topology?.nodes ?? [])
      .find((n) => n.id === "database@standby");
    expect(standby, `${cloud}: no DR standby node on the high-budget plan`).toBeTruthy();
    const detail = standby?.detail ?? "";
    expect(detail).not.toBe("");
    seen.add(detail);
  }
  // Three clouds, three distinct DR regions -- it used to be one string.
  expect(seen.size).toBe(3);
});
