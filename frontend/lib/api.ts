/**
 * Typed client for the WhichCloud API.
 *
 * The backend deliberately returns things a typical API hides — when a price
 * was fetched, what a saving was measured against, which techniques were
 * skipped and why. Those fields are modelled here rather than dropped,
 * because the interface's job is to show them.
 */

// 127.0.0.1 rather than localhost, deliberately: uvicorn binds IPv4 only by
// default, and Node resolves "localhost" to ::1 first — which nothing is
// listening on. The result is a connection refused that looks like the API
// is down when it is running fine.
/* 8010, not 8000. Another project on this machine runs a SurrealDB container
   published on 8000 with restart:always, so whichever of the two started
   first took the port and the other silently failed to bind -- which is why
   the API was intermittently unreachable rather than consistently broken.
   Moving ours removes the race without touching the other project. */
const DEFAULT_PROD_API = "https://whichcloud-backend.onrender.com";

function resolveApiBase(): string {
  if (process.env.NEXT_PUBLIC_API_URL) {
    return process.env.NEXT_PUBLIC_API_URL;
  }
  if (typeof window !== "undefined" && window.location.hostname.endsWith(".vercel.app")) {
    return DEFAULT_PROD_API;
  }
  if (process.env.VERCEL === "1") {
    return DEFAULT_PROD_API;
  }
  return "http://127.0.0.1:8010";
}

const BASE = resolveApiBase();
export const API_BASE = BASE;

export type Health = {
  status: string;
  prices: number;
  providers: string[];
  last_updated: string;
};

export type CatalogRow = {
  provider: string;
  region: string;
  sku: string;
  name: string;
  vcpu: number | null;
  memory_gb: number | null;
  arch: string | null;
  unit: string;
  hourly_usd: number;
  monthly_usd: number;
  /** When this price came from the provider. Shown, never implied as live. */
  fetched_at: string;
};

export type Catalog = {
  region: string;
  category: string;
  /** Rows in THIS response, after `limit`. */
  count: number;
  /** Rows matching the filters, ignoring `limit`. The page said
   *  "500 of 500 machines" when 500 was only the cap. */
  total?: number;
  limit?: number;
  rows: CatalogRow[];
};

export type LineItem = {
  label: string;
  sku: string;
  unit: string;
  unit_price: number;
  quantity: number;
  monthly_usd: number;
  /** The diagram node this line pays for, as a node kind. One key shared by
   *  the sheet and the diagram, so a node can find its lines and a line can
   *  find its node without a second mapping to keep in step. */
  group: string;
  group_label: string;
  /** Approximations behind THIS figure — a derived rate, a single-sourced
   *  one, a spot price good for ranking but not for billing. Rendered on
   *  the line, because an approximation disclosed in a README is not
   *  disclosed: the reader of a bill sees a line and a number. */
  caveats?: string[];
};

export type Technique = {
  id: string;
  name: string;
  category: string;
  summary: string;
  obviousness: string;
  confidence: string;
  tool: string;
  tool_url: string | null;
  tradeoffs: string[];
  /** Measured, never claimed — null when the technique cannot be priced. */
  saved_monthly_usd: number | null;
  /** The SKU this saving beat, so the figure can be checked. */
  versus_sku: string | null;
  reasons: string[];
  priced: boolean;
};

export type Node = {
  id: string;
  label: string;
  kind: string;
  monthly_usd: number;
  /** Fraction of the bill — drives visual weight, so expensive looks expensive. */
  share: number;
  sku: string;
  detail: string;
  priced: boolean;
  optimized_by: string[];
  /** WHY this node is in the architecture, traced to what the description
   *  said. A role that cannot say why it is here is indistinguishable from a
   *  default that leaked in. Empty only on baseline roles. */
  because?: string;
  /** Present by policy on every design -- identity, keys, observability,
   *  audit -- rather than derived from this workload. */
  baseline?: boolean;
  /** THE field that decides how this is drawn.
   *
   *  `data`    a request flows through it — directed arrows, animatable
   *  `control` bound to ONE data-plane node (the key that encrypts that
   *            database) — an attachment line, not an arrow
   *  `account` watches the whole account and belongs to no node —
   *            a labelled band with no edges at all
   *
   *  Drawing all three the same way is what produced a row of
   *  unconnected boxes at the bottom of every diagram: eleven of
   *  nineteen nodes on a hospital tier-2 had no edge, because three
   *  different kinds of thing were being drawn as one kind. */
  plane?: "data" | "control" | "account";
};

export type Edge = {
  source: string;
  target: string;
  label: string;
  /** `flow` for a request travelling through, `attaches` for a binding.
   *  The request-path animation follows `flow` only — a request does not
   *  travel through a key. */
  kind?: "flow" | "attaches";
};

export type Topology = { nodes: Node[]; edges: Edge[] };

export type Option = {
  label: string;
  rationale: string;
  provider: string;
  region: string;
  monthly_usd: number;
  complete: boolean;
  within_budget: boolean | null;
  /** True when the workload saturated its capacity caps before spending the
      budget — a higher budget buys no more useful capacity. Use it to explain
      why raising the budget stops moving the number. */
  budget_saturated: boolean;
  /** What this architecture costs with NOTHING committed -- the price the
   *  user pays today, without signing a one-year term. Null when no line had
   *  a committed rate, in which case monthly_usd is already on-demand. */
  ondemand_monthly_usd: number | null;
  /** Which resources the committed price depends on. "1-year commitment"
   *  with no object is not something anyone can act on. */
  commitment_covers: string[];
  /** The shape as labelled pairs. A quotation sets its terms as a definition
   *  list with the labels aligned; a middle-dot-joined string runs four facts
   *  together and makes the reader parse punctuation to find one. */
  shape_parts: { label: string; value: string }[];
  /** Steady-state monthly cost for spiky workloads — the same architecture
      with the spike-headroom compute removed. The headline `monthly_usd`
      provisions the peak; this is the floor between spikes. Null when the
      workload isn't spiky (or has no headroom above the availability floor). */
  steady_monthly_usd: number | null;
  shape: string;
  items: LineItem[];
  missing: string[];
  measured_saving_usd: number;
  saving_pct: number;
  applied: Technique[];
  advisory: Technique[];
  tradeoffs: string[];
  /** Does this shape meet what the requirement ASKED for? A tradeoff is a
   *  consequence to weigh; an unmet requirement is a promise broken. Without
   *  this the cheapest option renders as a peer of the other two, when on an
   *  availability-critical workload it is the one that fails the brief. */
  compliant: boolean;
  /** The specific promises this shape breaks, in the requirement's own terms.
   *  Empty when `compliant`. */
  unmet: string[];
  topology: { nodes: Node[]; edges: Edge[] };
  /** The option as a laid-out, priced AWS architecture. Null on other clouds
      until a service-equivalence table exists. */
  drawn: ArchitectureView | null;
};

export type Diff = {
  from_label: string;
  to_label: string;
  delta_monthly_usd: number;
  changes: {
    label: string;
    kind: "added" | "removed" | "changed" | "unchanged";
    delta_usd: number;
    before_sku: string | null;
    after_sku: string | null;
  }[];
};

export type Recommendation = {
  goal: string;
  region: string;
  options: Option[];
  diffs: Diff[];
  not_applied: { id: string; name: string; reason: string }[];
  sizing_basis: string;
  /** What the budget was read as, so the interface can say what is unspent. */
  budget_monthly_usd: number | null;
  assumed: string[];
  clarifying_question: string | null;
  /** Set when the reader chose which of several workloads to cost. The price
   *  then covers that one shape, and the interface has to say so -- a partial
   *  estimate that looks complete is the thing the composite refusal exists
   *  to prevent. */
  costed_shape?: string | null;
  /** The other workloads the same description described, in words. */
  other_shapes?: string[];
  read_by: string | null;
  /** Which cloud these options were priced against. The caller may not have
   *  chosen it -- the description can state a preference, and the default is
   *  AWS -- so the answer says which cloud it describes rather than leaving
   *  the interface to assume. */
  provider: CloudId;
  /** LOW | MEDIUM | HIGH | CRITICAL, derived from what the description says.
   *  It is the reason an option is marked non-compliant, and a warning
   *  without its reason is noise. */
  criticality: string;
  /** Label of the cheapest option that actually meets the brief. Equal to the
   *  cheapest option's label when that one is compliant; dearer when it is
   *  not. Null when nothing on offer meets it. */
  cheapest_compliant: string | null;
};

/** The three clouds the catalog prices. */
export type CloudId = "aws" | "gcp" | "azure";

export const CLOUDS: { id: CloudId; name: string; region: string }[] = [
  // Region is the primary India region each provider is priced in, named by
  // city rather than code: "Mumbai + Hyderabad" against "Mumbai + Delhi" is a
  // real difference to someone choosing, and a region code hides it.
  { id: "aws", name: "AWS", region: "ap-south-1 (Mumbai)" },
  { id: "gcp", name: "Google Cloud", region: "asia-south1 (Mumbai)" },
  { id: "azure", name: "Azure", region: "Central India (Pune)" },
];

export type Comparison = {
  goal: string;
  region: string;
  sizing_basis: string;
  clouds: Record<string, Option[]>;
};

/** One shape the service could price, when it is asking which to price.
 *
 *  A description covering several workloads is refused rather than costed,
 *  and the refusal ends "or tell us which to cost first". It carries these
 *  so that sentence is something the reader can act on, instead of advice
 *  with no control attached. */
export type ArchetypeChoice = { id: string; label: string };

/** What a 402 carries: which plan would lift the limit that was hit.
 *
 *  The backend sends this as a nested object rather than a string, because
 *  "you are over a limit" is only useful next to "and this plan is not".
 *  A caller that shows `message` alone is correct but unhelpful. */
export interface UpgradePrompt {
  detail: string;
  upgrade_to: string;
  upgrade_url: string;
  plan_name: string;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    /** Non-empty only on a refusal that is offering a choice. */
    readonly choices: ArchetypeChoice[] = [],
    /** Set only on 402: the plan limit that stopped this request. */
    readonly upgrade?: UpgradePrompt,
  ) {
    super(message);
  }

  /** True when paying would fix this. Distinct from 403, which never is. */
  get needsUpgrade(): boolean {
    return this.status === PAYMENT_REQUIRED;
  }
}

/** A plan limit, not a permission error and not a bug. Kept as a named
 *  constant because `402` on its own at a call site reads like a typo. */
export const PAYMENT_REQUIRED = 402;

/** The upgrade prompt off an error body, or undefined.
 *
 *  Hand-checked like `errorChoices`: this is a 4xx body and therefore
 *  exactly the place not to trust a shape. A 402 whose detail is a plain
 *  string (an older backend, or a limit raised somewhere that has not been
 *  converted yet) returns undefined rather than a half-built object. */
function errorUpgrade(body: unknown): UpgradePrompt | undefined {
  const d = (body as { detail?: unknown } | null)?.detail;
  if (!d || typeof d !== "object") return undefined;
  const o = d as Record<string, unknown>;
  if (typeof o.upgrade_to !== "string") return undefined;
  return {
    detail: typeof o.detail === "string" ? o.detail : "This needs a higher plan.",
    upgrade_to: o.upgrade_to,
    upgrade_url: typeof o.upgrade_url === "string" ? o.upgrade_url : "/pricing",
    plan_name: typeof o.plan_name === "string" ? o.plan_name : o.upgrade_to,
  };
}

/** The human-readable message off an error body, string or nested. */
function errorMessage(body: unknown, fallback: string): string {
  const d = (body as { detail?: unknown } | null)?.detail;
  if (typeof d === "string" && d) return d;
  if (d && typeof d === "object") {
    const nested = (d as Record<string, unknown>).detail;
    if (typeof nested === "string" && nested) return nested;
  }
  return fallback;
}

/** The choices off an error body, or none. Hand-checked rather than cast:
 *  this is a 4xx body, so it is exactly the place not to assume a shape. */
function errorChoices(body: unknown): ArchetypeChoice[] {
  const raw = (body as { archetype_choices?: unknown } | null)?.archetype_choices;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((c) => {
    const id = (c as { id?: unknown } | null)?.id;
    const label = (c as { label?: unknown } | null)?.label;
    return typeof id === "string" && typeof label === "string"
      ? [{ id, label }]
      : [];
  });
}

/** Status 0 means the request never reached the app: DNS, CORS, a suspended
 *  service, or no network. Callers that want to offer a retry can key on it
 *  -- unlike a 4xx, trying again later is genuinely worth doing. */
export const UNREACHABLE = 0;

/** What to tell someone when the service cannot be reached at all.
 *
 *  The browser's own words for this are "Failed to fetch" (or "Load failed"
 *  in Safari), and that string was reaching the screen verbatim -- next to a
 *  button someone had just pressed, with no indication of whether the fault
 *  was theirs, whether their work was lost, or whether pressing it again
 *  would help. A suspended or sleeping backend produced exactly that.
 *
 *  Every unreachable path is funnelled through here so the answer is one
 *  sentence of plain language plus what to do next. */
function unreachableError(): ApiError {
  return new ApiError(
    "Can't reach the pricing service right now. It may be starting up — " +
      "wait a moment and try again.",
    UNREACHABLE,
  );
}

/** The same, for a gateway that answered but never handed over to the app.
 *
 *  A suspended Render service replies 503 with its own HTML page, so there is
 *  no `detail` to quote and the caller fell back to "GET /path failed" -- a
 *  path and a verb, shown to someone who asked for a price. */
function gatewayError(status: number): ApiError {
  return new ApiError(
    "The pricing service is not responding. It may be restarting — " +
      "wait a moment and try again.",
    status,
  );
}

/* The backend sleeps after 15 minutes idle and takes 30-60s to wake, and
 * until it is up Render's edge answers instead of the app. Two things follow,
 * and the second is the one that bites:
 *
 *   - the edge answers 502/503/504 rather than anything this app wrote;
 *   - those edge responses carry no CORS headers, because the app that sets
 *     them is not running yet. In a browser that is not a slow request, it is
 *     a hard TypeError -- "No 'Access-Control-Allow-Origin' header" -- with
 *     nothing to retry it.
 *
 * That was survivable while the landing page fetched server-side, where there
 * is no CORS check at all and a cold start only meant a slow build. Moving
 * those fetches into the browser made a cold start into a broken page: the
 * first visitor after an idle period got failed fetches and placeholders that
 * never resolved. Retrying here is what makes the move safe.
 *
 * Deliberately NOT retried: any response the app itself produced, including
 * 4xx and 5xx. Those are answers -- repeating them wastes the caller's time
 * and, on /describe, a second read of the same description. Only a waking
 * service is retried. */
const WAKE_RETRY_DELAYS_MS = [3000, 6000, 12000, 20000, 20000]; // ~61s

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** Gateway statuses Render's edge returns while the service boots. */
const WAKING = new Set([502, 503, 504]);

/* IN THE BROWSER ONLY, and the build is why.
 *
 * CORS is a browser rule; there is no preflight and no origin check when
 * Next fetches this API from a server. So the failure this retry exists to
 * absorb cannot happen server-side -- there a sleeping backend is merely
 * slow, and Next already retries a page that fails to generate.
 *
 * Retrying on the server is worse than useless: `next build` gives each page
 * 60 seconds, and a ~61s retry budget spends the whole allowance inside one
 * fetch. Every statically generated page that reads the API then times out
 * and the build FAILS -- which is how this was found, on / and /prices,
 * before it could reach a deploy.
 *
 * So the server keeps the old behaviour of failing fast, and only the
 * browser waits for the service to wake. */
const RETRYING = typeof window !== "undefined";
const REQUEST_TIMEOUT_MS = 15000;

function fetchWithTimeout(
  input: string,
  init: RequestInit & { next?: { revalidate: number } },
  timeoutMs = REQUEST_TIMEOUT_MS,
): Promise<Response> {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => {
    controller.abort(new Error(`Request timed out after ${timeoutMs / 1000}s`));
  }, timeoutMs);

  if (init.signal) {
    init.signal.addEventListener("abort", () => controller.abort());
  }

  return fetch(input, { ...init, signal: controller.signal }).finally(() => {
    clearTimeout(timeoutId);
  });
}

async function fetchThroughWake(
  input: string,
  init: RequestInit & { next?: { revalidate: number } },
): Promise<Response> {
  if (!RETRYING) return fetchWithTimeout(input, init, 25000);

  let lastError: unknown;

  for (let attempt = 0; attempt <= WAKE_RETRY_DELAYS_MS.length; attempt++) {
    if (init.signal?.aborted) {
      throw init.signal.reason ?? new DOMException("Aborted", "AbortError");
    }
    const last = attempt === WAKE_RETRY_DELAYS_MS.length;
    try {
      const response = await fetchWithTimeout(input, init, 25000);
      if (WAKING.has(response.status) && !last) {
        await sleep(WAKE_RETRY_DELAYS_MS[attempt]);
        continue;
      }
      return response;
    } catch (err) {
      if (init.signal?.aborted || (err instanceof DOMException && err.name === "AbortError")) {
        throw err;
      }
      lastError = err;
      if (last) break;
      await sleep(WAKE_RETRY_DELAYS_MS[attempt]);
    }
  }

  /* `throw lastError` sent the browser's own TypeError up to the UI, which
     is how "Failed to fetch" ended up rendered beside the Price it button.
     An AbortError is the caller's own cancellation and is rethrown above;
     anything reaching here is the service being unreachable after the full
     wake budget, which has a sentence of its own. */
  if (lastError instanceof ApiError) throw lastError;
  throw unreachableError();
}

/** POST JSON through the wake-retry path, with human errors.
 *
 *  Exported because components were hand-rolling `fetch(`${BASE}${path}`)`
 *  for calls that needed an AbortSignal, which the `post` helper below does
 *  not take. Each of those re-implementations silently opted out of two
 *  things: the retry that carries a request across a cold start, and the
 *  plain-language failures above -- which is why a stopped backend put the
 *  browser's own "Failed to fetch" on screen next to the button.
 *
 *  Takes a signal, so there is no longer a reason to bypass this module. */
export async function postJson<T>(
  path: string,
  body: unknown,
  init: { signal?: AbortSignal; token?: string } = {},
): Promise<T> {
  const response = await fetchThroughWake(`${BASE}${path}`, {
    method: "POST",
    cache: "no-store",
    headers: { "Content-Type": "application/json", ...bearer(init.token) },
    body: JSON.stringify(body),
    signal: init.signal,
  });

  if (!response.ok) {
    if (WAKING.has(response.status)) throw gatewayError(response.status);
    const body = await response.json().catch(() => null);
    throw new ApiError(
      errorMessage(body, `POST ${path} failed`),
      response.status,
      errorChoices(body),
      errorUpgrade(body),
    );
  }
  return response.json();
}

async function get<T>(
  path: string,
  revalidate = 300,
  token?: string,
): Promise<T> {
  const response = await fetchThroughWake(`${BASE}${path}`, {
    next: { revalidate },
    headers: bearer(token),
  });
  if (!response.ok) {
    /* Carry the server's explanation. This threw a bare "GET … failed",
       which discarded the `detail` FastAPI sends -- so a 501 saying which
       provider is unimplemented, or a 403 saying why access was refused,
       reached the user as a path and a number. */
    const errorBody = await response.json().catch(() => null);
    const detail = errorMessage(errorBody, "");
    /* A gateway status carries the platform's HTML, not the app's JSON, so
       there is no detail to quote -- the old fallback showed "GET /path
       failed" to someone who asked for a price. */
    if (WAKING.has(response.status)) throw gatewayError(response.status);
    throw new ApiError(
      detail || `GET ${path} failed`,
      response.status,
      [],
      errorUpgrade(errorBody),
    );
  }
  return response.json();
}

/** The Clerk session token, when a call is for a specific person.
 *
 *  Passed in rather than read here: this module is plain TypeScript that also
 *  runs server-side, and `useAuth()` is a hook. The component that knows who
 *  is signed in fetches the token and hands it over. */
function bearer(token?: string): Record<string, string> {
  if (token) return { Authorization: `Bearer ${token}` };
  const visitor = visitorId();
  return visitor ? { "X-WhichCloud-Visitor": visitor } : {};
}

/** A random id this browser keeps, sent only when nobody is signed in.
 *
 *  The free allowance without an account used to be counted per network
 *  address, so everyone behind one mobile carrier's NAT shared five -- and a
 *  first-time visitor could be told it was spent before trying anything. The
 *  backend now counts per browser, with a ceiling per address. Not an
 *  identity: nothing is tied to it but that counter. */
function visitorId(): string {
  if (typeof window === "undefined") return "";
  try {
    let id = window.localStorage.getItem("wc-visitor") ?? "";
    if (!/^[A-Za-z0-9-]{16,64}$/.test(id)) {
      id = window.crypto?.randomUUID?.() ?? "";
      if (id) window.localStorage.setItem("wc-visitor", id);
    }
    return id;
  } catch {
    return "";
  }
}

async function del<T>(path: string, token?: string): Promise<T> {
  const response = await fetchThroughWake(`${BASE}${path}`, {
    method: "DELETE",
    headers: bearer(token),
  });
  if (!response.ok) {
    if (WAKING.has(response.status)) throw gatewayError(response.status);
    throw new ApiError(`DELETE ${path} failed: ${response.status}`, response.status);
  }
  return response.json() as Promise<T>;
}

/**
 * `revalidate` is opt-in, and the default is deliberately not to cache.
 *
 * These POSTs run the engine against the live price catalog, so a cached
 * response keeps showing an architecture the catalog no longer produces --
 * resubmitting the same description replayed a five-minute-old answer and
 * looked like the engine had stopped responding to changes. Anything a
 * person just typed must be fresh.
 *
 * The landing page is the exception that earns the parameter: its demo
 * cards ask the same fixed question on every visit, so caching them is
 * both correct and the difference between one engine run per five minutes
 * and one per page view.
 */
async function post<T>(
  path: string,
  body: Record<string, unknown>,
  revalidate?: number,
  token?: string,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetchThroughWake(`${BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...bearer(token) },
    body: JSON.stringify(body),
    signal,
    ...(revalidate === undefined
      ? { cache: "no-store" as const }
      : { next: { revalidate } }),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (WAKING.has(response.status)) throw gatewayError(response.status);
    throw new ApiError(
      // Was `body?.detail ?? ...`, which rendered a 402's nested detail
      // object as the literal string "[object Object]" on screen.
      errorMessage(body, `POST ${path} failed`),
      response.status,
      errorChoices(body),
      errorUpgrade(body),
    );
  }
  return response.json();
}

/** ------------------------------------------------------------- billing ---
 *
 *  Mirrors `backend/whichcloud/billing_api.py`. Prices arrive in MINOR units
 *  (cents, paise) and are formatted at the edge: a float here would turn
 *  ₹2,490.00 into 2489.9999999999995 on some tier eventually, and a price is
 *  the last thing that should be approximately right. */
export interface BillingPlan {
  id: string;
  name: string;
  badge: string;
  tagline: string;
  checkout_allowed: boolean;
  price: {
    usd: { monthly_cents: number; annual_cents_per_month: number };
    inr: { monthly_paise: number; annual_paise_per_month: number };
  };
  limits: {
    estimates_per_month: string;
    cloud_accounts: string;
    saved_projects: string;
    bill_audit_mb: number;
    archetypes: string[];
  };
  features: {
    terraform_zip: boolean;
    iac_environments: boolean;
    team_workspaces: boolean;
    scheduled_reports: boolean;
    support: string;
  };
}

export interface BillingCatalog {
  plans: BillingPlan[];
  /** Currencies this deployment can actually charge in. Empty when no
   *  gateway is configured -- the toggle must not offer INR and then 503. */
  currencies: string[];
  gateways: Record<string, boolean>;
  /** The UPI transfer rail, which works when `currencies` is empty.
   *
   *  Deliberately NOT folded into `currencies`: it is not a gateway. It
   *  cannot renew, and the plan arrives when a person has checked their
   *  bank rather than when a signature verifies, so a page offering it
   *  has to say something different from "pay by card". */
  manual_upi: {
    available: boolean;
    currency: string;
    review_hours: number;
    renews: boolean;
  };
  /** Where to write to about plans, set by the operator. EMPTY IS NORMAL
   *  and must render as no address at all.
   *
   *  There is no default and no placeholder on purpose. This page shipped
   *  with `sales@whichcloud.com` hard-coded as the Enterprise tier's only
   *  call to action — a registered domain with live mail servers that
   *  belongs to somebody else, so those enquiries were delivered and read
   *  by a stranger. An invented address that happens to resolve is worse
   *  than none: none is visible, this was silent. */
  contact_email: string;
}

/** One UPI payment request. `granted` is always false -- see below. */
export interface UpiOrder {
  reference: string;
  plan_id: string;
  plan_name: string;
  annual: boolean;
  currency: string;
  amount_minor: number;
  status: "awaiting_payment" | "awaiting_review" | "approved" | "rejected";
  payer_ref: string;
  created_at: string;
  updated_at: string;
  decided_note: string;
  period_days: number;
  review_hours: number;
  /** Always false. Nothing a payer does grants a plan on this rail: an
   *  operator confirms the transfer, and that is what writes the
   *  subscription. Repeated on every response so no caller can forget. */
  granted: false;
  /** Only present while the request is still awaiting payment -- where to
   *  send money is shown to the one person who is about to send it. */
  payee_name?: string;
  vpa?: string;
  upi_uri?: string;
}

/** How this deployment is configured to take UPI, for the operator.
 *
 *  `source` is the point of this type. A payout address can come from the
 *  deploy environment or from the operator's own saved settings, and an
 *  operator looking at a rail that is pointing somewhere unexpected needs
 *  to know which copy is in force before they try to change it. */
export interface UpiSettings {
  available: boolean;
  /** "settings" when an operator saved it here, "env" when it came from
   *  the deploy, "" when this rail is off. */
  source: "settings" | "env" | "";
  /** The saved address, empty when the environment is the source. Not a
   *  secret: every payer is shown it on the checkout page. */
  vpa: string;
  payee_name: string;
  review_hours: number;
  unavailable_reason: string;
  env_vpa_set: boolean;
  /** False on the SQLite fallback, where a restart forgets this. The page
   *  must say so: an operator who saves an address and loses it on the
   *  next restart finds out when a customer cannot pay. */
  durable: boolean;
  set_by: string;
  updated_at: string;
  vpa_env: string;
  payee_env: string;
}

export interface UpiReviewQueue {
  payments: UpiOrder[];
  awaiting_review: number;
  payee_configured: boolean;
  unavailable_reason: string;
}

export interface BillingMe {
  plan_id: string;
  plan_name: string;
  status: string;
  period_end: number;
  gateway: string;
  cancellable: boolean;
  usage: {
    estimates: {
      used: number;
      limit: number | null;
      unlimited: boolean;
      remaining: number | null;
      window: string;
    };
  };
  limits: Record<string, number>;
  features: Record<string, boolean>;
  /** False on the SQLite fallback, where a restart loses subscriptions. */
  storage_durable: boolean;
  /** A UPI transfer of theirs that is waiting, or was refused. Null when
   *  there is nothing outstanding -- an approved one is not repeated here,
   *  because the plan it bought is already what `plan_id` reports. */
  pending_payment: {
    reference: string;
    status: string;
    plan_id: string;
    plan_name: string;
    amount_minor: number;
    currency: string;
    annual: boolean;
    review_hours: number;
    decided_note: string;
  } | null;
  /** Whether this caller can review other people's transfers. */
  is_operator: boolean;
}

export interface BillingCheckout {
  url: string;
  gateway: string;
  reference: string;
  plan_id: string;
  /** Always false: the plan is granted by the signed webhook, not by this
   *  response, so nothing should unlock optimistically on redirect. */
  granted: boolean;
}

/** A minor-unit price as text. `usd` 2900 -> "$29", `inr` 249000 -> "₹2,490".
 *
 *  Drops the decimals when they are zero, because "$29.00/mo" on a pricing
 *  page reads like a form field rather than a price. */
export function formatMinor(minor: number, currency: string): string {
  const major = minor / 100;
  const symbol = currency === "inr" ? "\u20B9" : "$";
  const whole = Number.isInteger(major);
  return symbol + major.toLocaleString("en-US", {
    minimumFractionDigits: whole ? 0 : 2,
    maximumFractionDigits: 2,
  });
}

/** Tiers arrive in reading order; the union keeps the renderer honest. */
export type Tier =
  | "edge" | "api" | "compute" | "data" | "async"
  | "analytics" | "ml" | "security" | "cicd" | "observability";

export type Flow = "sync" | "async" | "replication" | "control";

export type ArchNode = {
  id: string;
  label: string;
  tier: Tier;
  purpose: string;
  priced: boolean;
  /** null when the catalog cannot price it — which is not the same as free. */
  monthly_usd: number | null;
  sku: string | null;
  x: number; y: number; w: number; h: number;
};

export type ArchEdge = {
  source: string;
  target: string;
  flow: Flow;
  /** Position in the request path; null for links that are not on it. */
  step: number | null;
  /** Where the step number goes — placed server-side so both renderers agree. */
  badge: { x: number; y: number } | null;
  /** Already routed server-side, so the client draws rather than decides. */
  points: { x: number; y: number }[];
};

export type ArchFrame = {
  label: string;
  x: number; y: number; w: number; h: number;
};

export type ArchGroup = {
  id: string;
  kind: "account" | "region" | "az" | "vpc" | "subnet";
  label: string;
  depth: number;
  x: number; y: number; w: number; h: number;
};

export type ArchComponent = {
  name: string;
  x: number; y: number; w: number; h: number;
};

/** Why there is nothing to draw.
 *
 *  `/architecture` transcribes an architecture somebody named; it does not
 *  design one. A description naming no services can only be drawn by a
 *  model choosing them, which is a runtime service selection — unpriced,
 *  unvalidated, different on every call — so the endpoint returns an empty
 *  canvas carrying these fields instead. Present only in that case. */
export type DesignedRefusal = {
  designed: true;
  archetype: string;
  archetype_state: string;
  withheld_reason: string;
  evidence: string;
  recognised_as: string;
  archetype_requirements: string;
  pricing_questions: string[];
  next_step: string;
};

export type ArchitectureView = {
  canvas: { width: number; height: number };
  regions: number;
  azs_per_region: number;
  external: string[];
  counts: { services: number; edges: number; groups: number; priced: number };
  bands: { tier: Tier; y: number; h: number }[];
  components: ArchComponent[];
  cloud: ArchFrame | null;
  actor: ArchFrame | null;
  groups: ArchGroup[];
  nodes: ArchNode[];
  edges: ArchEdge[];
  /** Set only when the endpoint refused to invent a diagram. When present,
   *  every list above is empty and the canvas is 0x0 — render the refusal,
   *  not an empty drawing. */
  designed?: boolean;
} & Partial<DesignedRefusal>;


/** P3 AUDIT — a billing export reviewed against the knowledge base.
 *
 *  It does not tell you what you spent; your bill already did. Each
 *  finding names the technique, what it would save, the trade-off it
 *  carries, and what a billing export CANNOT confirm about it. */
export type AuditFinding = {
  service: string;
  monthly_usd: number;
  technique_id: string;
  technique: string;
  category: string;
  summary: string;
  saved_monthly_usd: number;
  basis: string;
  /** ESTIMATED from a cited figure, not measured against a catalog swap.
   *  A billing export gives a service and a total, not the instance
   *  family the catalog would need to price the swap exactly. */
  measured: boolean;
  obviousness: string;
  tradeoffs: string[];
  tool: string;
  tool_url: string;
  /** Conditions the technique needs that a bill cannot show — whether the
   *  workload tolerates interruption, whether downtime matters. Naming
   *  them is the difference between a finding and a guess. */
  needs_confirmation: string[];
};

export type AuditReport = {
  currency: string;
  total_monthly_usd: number;
  lines_read: number;
  /** The BEST technique per service, summed across services — never the
   *  sum of every finding. Techniques against one service are
   *  alternatives, not a shopping list. */
  total_saving_usd: number;
  saving_pct: number;
  saving_basis: string;
  findings: AuditFinding[];
  /** Services reviewed with nothing found. "We looked and found nothing"
   *  and "we did not look" are different claims. */
  reviewed_no_finding: { service: string; monthly_usd: number; why: string }[];
  warnings: string[];
  /** The bill on three axes — what the cost report groups, filters and
   *  charts. The findings say what should change; this says what is
   *  there, which is the question a reader has first. */
  breakdown: CostRow[];
};

/** One cell of the bill. Aggregated server-side on all three dimensions
 *  at once, so regrouping in the interface never needs another request —
 *  and never moves money, because every row is already disjoint. */
export type CostRow = {
  service: string;
  region: string;
  resource_type: string;
  /** ISO day, or "" where the export carried no date column — in which
   *  case the bill is a snapshot and there is no series to draw. */
  day: string;
  monthly_usd: number;
  usage: number;
};

export type SavedArchitecture = {
  id: string;
  title: string;
  description: string;
  services: number;
  regions: number;
  created_at: string;
};

export type Provenance = {
  total: number;
  split: Record<string, number>;
};


/* ── the reasoning layer's contract ──
   Distinct from Recommendation: this shape carries what was ruled OUT and
   why, which is the part a reader cannot reconstruct from a price table. */
export type SizingBasis = {
  avg_rps: number;
  peak_rps: number;
  tier: "trivial" | "small" | "medium" | "large";
  sized_from: string;
};

export type PlanComponent = {
  label: string;
  sku: string;
  unit: string;
  monthly_usd: number;
  /** See LineItem.caveats — the same disclosure, on the plan path. */
  caveats?: string[];
};

export type PlanTier = {
  name: string;
  /** THIS TIER'S OWN GRAPH, not one shared across three.
   *
   *  Two tiers drawing identically is the tier-spread bug surfacing
   *  visually, and it should be visible rather than hidden by sharing a
   *  picture. The plan path had no diagram at all before, so the six
   *  archetypes were priced, explained and invisible. */
  topology?: { nodes: Node[]; edges: Edge[] };
  label: string;
  philosophy: string;
  monthly_total: number;
  within_budget: boolean;
  rto: string;
  rpo: string;
  region_rto: string;
  region_rpo: string;
  gives_up: string[];
  justifications: Record<string, string>;
  pattern_diff_vs_previous_tier: string[];
  no_further_improvement: string;
  warnings: string[];
  committed_use_note: string;
  components: PlanComponent[];
  complete: boolean;
  missing: string[];
};

export type ComplianceNote = {
  regulation: string;
  obligation: string;
  control: string;
};

export type AssumedField = {
  field: string;
  assumption: string | number | boolean;
  question: string;
};

export type Plan = {
  sizing_basis: SizingBasis;
  excluded_with_reason: string[];
  tiers: PlanTier[];
  default_tier: string;
  below_requirements_panel: {
    label: string;
    violations: string[];
    note: string;
  } | null;
  compliance_notes: ComplianceNote[];
  assumed_fields: AssumedField[];
  stated_fields: Record<string, string>;
  unspent_budget: { amount_usd: number; note: string } | null;
  over_budget_note: string;
  network_topology: string;
  network_topology_reason: string;
  archetype: string;
  archetype_note: string;
  /** priced | recognised_unpriced | unknown */
  archetype_state: string;
  archetype_requirements: string;
  /** The sizing figures this shape would need before it could be priced.
   *  Populated only when pricing was withheld for a shape we recognised —
   *  a refusal that names a shape and stops there is a dead end. */
  pricing_questions: string[];
  coverage_summary: { shapes_recognised: number; shapes_priced: number };
  /** False means pricing was withheld by decision — `tiers` is empty on
   *  purpose, not because the request failed. */
  priced: boolean;
  withheld_reason: string;
  covered_archetypes: { archetype: string; description: string; status: string }[];
  clarifying_questions: string[];
  provisional: boolean;
  provisional_reasons: string[];
  extraction_confidence: Record<string, string>;
  extraction_reader: string;
  extraction_model: string;
  extraction_cached: boolean;
  /** True when the phrase-table fallback answered instead of a model. */
  degraded: boolean;
  degraded_reason: string;
  /** True when a non-primary provider read the prompt. */
  extraction_failover: boolean;
  extraction_failover_note: string;
  archetype_evidence_verdict: string;
  /** The assumption that moves the bill most, phrased as a question. */
  dominant_driver_note: string;
  cost_drivers: {
    field: string; label: string; assumed: number;
    low_total: number; high_total: number; swing: number; question: string;
  }[];
  total_low: number;
  total_high: number;
  storage_dominates: boolean;
  storage_note: string;
  /** Order-of-magnitude smoke alarms. Warnings, not errors. */
  guards: { name: string; message: string }[];
  extraction_spans: Record<string, string>;
};

/** One thing the reviewer thinks could be done differently. */
export type Suggestion = {
  title: string;
  rationale: string;
  /** The engine knob this maps to, or "none" when it cannot be re-priced.
   *  The distinction is the point: a suggestion with a lever can be costed,
   *  one without is advice, and the interface must not present them alike. */
  lever: string;
  direction: "increase" | "decrease" | "enable" | "disable" | "unchanged";
  trade_off: string;
};

export type Advice = {
  answer: string;
  suggestions: Suggestion[];
  verdict: "sound" | "has_risks" | "not_recommended" | "not_applicable";
  /** Which model answered. Shown, because an answer from a model is a
   *  different kind of claim from a number out of the catalog. */
  read_by: string;
  option: string;
  provider: string;
};

export const api = {
  health: () => get<Health>("/health", 60),

  provenance: () => get<Provenance>("/provenance", 300),

  catalog: (params: Record<string, string | number> = {}) => {
    const query = new URLSearchParams(
      Object.entries(params).map(([k, v]) => [k, String(v)]),
    );
    return get<Catalog>(`/catalog?${query}`);
  },

  techniques: () => get<{ count: number; techniques: Technique[] }>("/techniques"),
  /* Sixty seconds, not an hour. This list is derived from what the catalog
     holds, so it changes the moment a region is ingested -- caching it for an
     hour meant the switcher kept offering two regions while the service had
     four, which looks like the control is broken rather than stale. */
  regions: () => get<Record<string, Record<string, string>>>("/regions", 60),

  recommend: (body: Record<string, unknown>, revalidate?: number) =>
    post<Recommendation>("/recommend", body, revalidate),

  /** The same requirement priced on every cloud. */
  compare: (body: Record<string, unknown>, revalidate?: number) =>
    post<Comparison>("/compare", body, revalidate),

  /** Plain English straight through to three priced options. */
  /* No cache. A plan is the answer to one description; serving a stale one
     for a different description is the failure this whole layer exists to
     avoid. */
  plan: (
    body: Record<string, unknown>,
    signal?: AbortSignal,
    /** The Clerk session token. The route spends an estimate from the
     *  caller's allowance, so without this a paying subscriber is billed
     *  against the shared anonymous IP bucket instead of their own -- and
     *  runs out at the trial limit while their plan says unlimited. */
    token?: string,
  ) => post<Plan>("/plan", body, undefined, token, signal),

  /** A question about the architecture on screen, answered against its bill.
   *
   *  Never cached. Two people can ask different questions of the same
   *  architecture, and serving one the other's answer is the same class of
   *  mistake as serving a stale plan. */
  advise: (body: {
    description: string;
    question: string;
    option: string;
    provider?: string;
  }) => post<Advice>("/advise", body),

  /* `token` is not optional decoration: /describe is metered per owner,
     and a call without it is counted against the shared anonymous pool
     (5/month per IP) no matter who is signed in. This parameter did not
     exist, so every caller was anonymous by construction -- a paying user
     could exhaust the free pool and then be told to sign in. */
  describe: (
    body: Record<string, unknown>,
    signal?: AbortSignal,
    token?: string,
  ) => post<Recommendation>("/describe", body, undefined, token, signal),

  // ---------------------------------------------------------------- billing
  //
  // The catalog is served from the backend rather than restated here. It
  // used to live only in this app as page copy, which is how `/pricing` came
  // to advertise four tiers of limits that nothing enforced -- the numbers
  // and the rules could not drift because there were no rules.

  /** The plan catalog, prices, and which gateways this deployment can use. */
  billingPlans: () => get<BillingCatalog>("/billing/plans", 0),

  /** The signed-in caller's plan, usage and remaining allowance. */
  billingMe: (token: string) => get<BillingMe>("/billing/me", 0, token),

  /** Start a hosted checkout. Returns the URL to send the browser to.
   *
   *  No amount is sent: the price comes from the backend's own catalog, so
   *  there is nothing here for a tampered request to change. */
  billingCheckout: (
    body: { plan_id: string; currency: string; annual: boolean },
    token: string,
  ) => postJson<BillingCheckout>("/billing/checkout", body, { token }),

  /** Ask where to send a UPI transfer for a plan.
   *
   *  No amount is sent, for the same reason `billingCheckout` sends none:
   *  the price is read from the backend catalog, so there is nothing here
   *  for a tampered request to change. Pressing this twice returns the
   *  same reference rather than queueing a duplicate. */
  billingUpiOrder: (
    body: { plan_id: string; annual: boolean },
    token: string,
  ) => postJson<UpiOrder>("/billing/upi/order", body, { token }),

  /** One payment request of the caller's own. 404 for anybody else's. */
  billingUpiOrderGet: (reference: string, token: string) =>
    get<UpiOrder>(`/billing/upi/order/${encodeURIComponent(reference)}`, 0, token),

  /** Tell the service a transfer has been sent. GRANTS NOTHING: it moves
   *  the request into an operator's queue, and the response says so. */
  billingUpiSubmitted: (reference: string, payerRef: string, token: string) =>
    postJson<UpiOrder>(
      `/billing/upi/order/${encodeURIComponent(reference)}/submitted`,
      { payer_ref: payerRef },
      { token },
    ),

  /** The operator's review queue. 403 for everyone else. */
  billingUpiReview: (token: string) =>
    get<UpiReviewQueue>("/billing/upi/review", 0, token),

  /** The published contact address, as the operator set it. */
  billingSiteSettings: (token: string) =>
    get<{ contact_email: string; set_by: string; updated_at: string }>(
      "/billing/site",
      0,
      token,
    ),

  /** Set or clear the published contact address. Operator only. */
  billingSaveSiteSettings: (
    body: { contact_email: string; clear?: boolean },
    token: string,
  ) => postJson<{ contact_email: string; cleared: boolean }>(
    "/billing/site",
    body,
    { token },
  ),

  /** How UPI is configured here. Operator only. */
  billingUpiSettings: (token: string) =>
    get<UpiSettings>("/billing/upi/settings", 0, token),

  /** Set or clear the payout address. Operator only.
   *
   *  This is the route that switches the payment rail on. It is a product
   *  setting rather than a deploy variable because the address belongs to
   *  the operator, not to the environment -- and because leaving it in the
   *  environment is why this deployment went months unable to take money.
   *
   *  A rejected address changes nothing server-side: validation happens
   *  before the write, and the write is read back, so a 400 here means the
   *  old configuration is still exactly as it was. */
  billingUpiSaveSettings: (
    body: {
      vpa: string;
      payee_name: string;
      review_hours: number;
      clear?: boolean;
    },
    token: string,
  ) => postJson<UpiSettings & { cleared: boolean }>(
    "/billing/upi/settings",
    body,
    { token },
  ),

  /** Confirm or refuse one transfer. Operator only; approving is the act
   *  that grants the plan. */
  billingUpiDecide: (
    reference: string,
    decision: "approve" | "reject",
    token: string,
    note = "",
  ) =>
    postJson<{
      reference: string; status: string; granted: boolean;
      plan_id: string; user_id?: string; period_end?: number;
    }>(
      `/billing/upi/review/${encodeURIComponent(reference)}`,
      { decision, note },
      { token },
    ),

  /** Cancel at period end. Access continues until the paid period runs out. */
  billingCancel: (token: string) =>
    postJson<{ status: string; access_until: number; detail: string }>(
      "/billing/cancel",
      {},
      { token },
    ),

  architecture: (body: Record<string, unknown>) =>
    post<ArchitectureView>("/architecture", body),

  /** The diagram as a file. Returns the SVG source, not a parsed object. */
  architectureSvg: async (body: Record<string, unknown>): Promise<string> => {
    const response = await fetchThroughWake(`${BASE}/architecture/export.svg`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error(`export failed: ${response.status}`);
    return response.text();
  },

  /** One tier of `/plan`, as a downloadable Terraform project.
   *
   *  The same Pro-gated export as `describeExportTf` below, by the other
   *  route -- so it needs the session token for the same reason. The route
   *  had no gate at all and this call sent no token, which between them
   *  handed the whole production ZIP to anonymous callers; with the gate on
   *  and no token it would answer 401 for everybody, and the only thing the
   *  button could say was "export failed: 401". */
  planExportTf: async (
    body: Record<string, unknown>,
    token?: string,
  ): Promise<Blob> => {
    const response = await fetchThroughWake(`${BASE}/plan/export.tf`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...bearer(token) },
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      // A ZIP endpoint still answers JSON when it refuses, and that body
      // carries the upgrade prompt the page should show instead of a code.
      const errBody = await response.json().catch(() => ({}));
      throw new ApiError(
        errorMessage(errBody, "Could not build that Terraform project."),
        response.status,
        [],
        errorUpgrade(errBody),
      );
    }
    return response.blob();
  },

  /** One priced option from `/describe`, as a downloadable Terraform project.
   *
   *  This is the Pro-gated export, so unlike the two above it resolves a
   *  plan and therefore needs the session token. It was called without
   *  one, so "Download ZIP" answered 401 for everybody and the page put
   *  the string "export failed: 401" in a native alert() box. */
  describeExportTf: async (
    body: Record<string, unknown>,
    token?: string,
  ): Promise<Blob> => {
    const response = await fetchThroughWake(`${BASE}/describe/export.tf`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...bearer(token) },
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      // A ZIP endpoint still answers JSON when it refuses, and the 402
      // body carries the upgrade prompt the page should be showing
      // instead of a status code.
      const errBody = await response.json().catch(() => ({}));
      throw new ApiError(
        errorMessage(errBody, "Could not build that Terraform project."),
        response.status,
        [],
        errorUpgrade(errBody),
      );
    }
    return response.blob();
  },

  /** Inspect all generated Terraform files and WhichCloud provider templates for an option. */
  describeInspectTf: (
    body: {
      description?: string;
      option: string;
      provider?: string;
      reader?: string;
      /** "dev" or "prod" -- selects which environments/*.tfvars the generated
       *  variables.tf defaults to. The project always carries both. */
      environment?: "dev" | "prod";
    },
    signal?: AbortSignal,
    /** The Clerk session token. The route resolves a plan to decide which
     *  files to return -- `/pricing` sells Free the single-file preview and
     *  the multi-module project from Pro up -- so without this a paying
     *  subscriber is read as anonymous and served the preview. */
    token?: string,
  ) =>
    post<{
      files: Record<string, string>;
      /** Generated but withheld, named rather than silently dropped: a file
       *  tree that is quietly one file long reads as a broken generator. */
      withheld?: string[];
      preview_only?: boolean;
      option: string;
      provider: string;
      environment?: string;
      monthly_cost: number;
      region: string;
      cache_key?: string;
      generated_at?: string;
      workload_summary?: string;
      all_options?: Array<{ label: string; monthly: number; region: string }>;
      items?: Array<{ label: string; monthly: number; sku: string }>;
    }>("/describe/terraform/inspect", body, undefined, token, signal),

  /** Real-time HCL validation of user-edited code. */
  describeValidateTf: (body: { code: string; filename?: string }) =>
    post<{ valid: boolean; message: string }>("/describe/terraform/validate", body),

  /** Upload a billing export for review. multipart, not JSON — a CUR is
   *  a file, and base64-ing megabytes through a JSON body to avoid one
   *  content type is not a simplification. */
  audit: async (
    file: File,
    signal?: AbortSignal,
    /** The Clerk session token. `/audit` resolves a plan to size its
     *  allowance, so it needs to know who is asking -- without this the
     *  route answers 401 for everyone, signed in or not, which is exactly
     *  what it did: this argument did not exist and no header was sent. */
    token?: string,
  ): Promise<AuditReport> => {
    const form = new FormData();
    form.append("file", file);
    const response = await fetchThroughWake(`${BASE}/audit`, {
      method: "POST",
      body: form,
      cache: "no-store",
      headers: bearer(token),
      signal,
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      // `detail` is an OBJECT on a 402 ({detail, upgrade_to, plan_name,
      // upgrade_url}), so passing it straight to Error() rendered the
      // literal string "[object Object]" in the alert box. Both helpers
      // already exist for exactly this and were not being used here.
      throw new ApiError(
        errorMessage(body, "Could not read that file"),
        response.status,
        [],
        errorUpgrade(body),
      );
    }
    return response.json();
  },

  /* These three are per-person, so they carry the session token and no owner.
     The owner used to travel in the body and the query string, which meant
     `?owner=someone-else` read another person's saves and a DELETE with the
     same parameter removed them. The server derives it from the token now,
     and there is nothing here left to forge. */
  saveArchitecture: (body: Record<string, unknown>, token: string) =>
    post<SavedArchitecture>("/architecture/save", body, undefined, token),

  savedArchitectures: (token: string) =>
    get<{ saved: SavedArchitecture[] }>("/architecture/saved", 0, token),

  deleteArchitecture: (id: string, token: string) =>
    del<{ deleted: boolean }>(`/architecture/saved/${id}`, token),

  // Both take a Clerk token: setup mints a per-account external ID and
  // verify is handed real cloud credentials to check, so an unauthenticated
  // caller could otherwise use this backend as a free oracle to test
  // stolen/guessed credentials against AWS/Azure/GCP/GitHub without ever
  // touching those providers from their own IP.
  connectionSetup: (provider: string, config: Record<string, unknown> = {}, token?: string) =>
    post<ConnectionSetup>("/api/connections/setup", { provider, config }, undefined, token),

  connectionVerify: (provider: string, credentials: Record<string, unknown> = {}, token?: string) =>
    post<ConnectionVerifyResult>("/api/connections/verify", { provider, credentials }, undefined, token),

  myConnections: (token?: string) =>
    get<{ connections: MyConnection[] }>("/api/connections/me", 0, token),

  // GitHub App sign-in: distinct from connectionSetup/connectionVerify's
  // `github` branch above, which is the PAT-based Terraform scanner. This
  // is "list my repos", so both calls carry the Clerk token and neither
  // caches -- the list depends on which installations exist right now.
  githubConnect: (token?: string) =>
    get<{ authorize_url: string }>("/api/github/connect", 0, token),

  githubRepos: (token?: string) =>
    get<GitHubReposResponse>("/api/github/repos", 0, token),

  /** One-time commands for a deploy identity and state bucket in the
   *  user's own cloud. Instructions only -- nothing is created or stored. */
  githubDeploySetup: (body: Record<string, unknown>, token?: string) =>
    post<GitHubDeploySetup>("/api/github/deploy/setup", body, undefined, token),

  /** Commit the project plus its plan/apply workflow to a new branch of
   *  the user's repository and open a pull request. Pro-gated like the ZIP. */
  githubDeploy: (body: Record<string, unknown>, token?: string) =>
    post<GitHubDeployResult>("/api/github/deploy", body, undefined, token),

  // FinOps Live sends account telemetry and executes real infrastructure
  // actions, so every call here takes the Clerk session token -- same
  // reasoning as savedArchitectures/deleteArchitecture above. The backend
  // rejects these without it (see whichcloud.auth.current_owner). Cached with
  // revalidate: 0 rather than the 300s default: Next's fetch cache keys on
  // the URL, not on headers, so caching a response that varies by
  // Authorization risks handing one signed-in user's live AWS data to the
  // next request that hits the same URL.
  finopsLive: (provider = "aws", accountId = "demo", token?: string, sync = false) =>
    get<FinOpsLiveResponse>(
      `/api/finops/live?provider=${encodeURIComponent(provider)}&account_id=${encodeURIComponent(accountId)}${sync ? `&sync=true&_t=${Date.now()}` : ""}`,
      0,
      token,
    ),

  finopsReports: (provider = "aws", interval = "last_month", bin = "cumulative", groupBy = "service,category", accountId = "demo", token?: string) =>
    get<FinOpsReportResponse>(
      `/api/finops/reports?provider=${encodeURIComponent(provider)}&account_id=${encodeURIComponent(accountId)}&interval=${encodeURIComponent(interval)}&bin=${encodeURIComponent(bin)}&group_by=${encodeURIComponent(groupBy)}`,
      0,
      token,
    ),

  finopsResources: (provider = "aws", accountId = "demo", token?: string, sync = false) =>
    get<{ resources: any[]; provider: string; account_id: string }>(
      `/api/finops/resources?provider=${encodeURIComponent(provider)}&account_id=${encodeURIComponent(accountId)}${sync ? `&sync=true&_t=${Date.now()}` : ""}`,
      0,
      token,
    ),

  finopsIssues: (provider = "aws", accountId = "demo", token?: string, sync = false) =>
    get<{ issues: any[]; provider: string; account_id: string }>(
      `/api/finops/issues?provider=${encodeURIComponent(provider)}&account_id=${encodeURIComponent(accountId)}${sync ? `&sync=true&_t=${Date.now()}` : ""}`,
      0,
      token,
    ),

  finopsPlanning: (provider = "aws", accountId = "demo", token?: string, sync = false) =>
    get<FinOpsPlanningResponse>(
      `/api/finops/planning?provider=${encodeURIComponent(provider)}&account_id=${encodeURIComponent(accountId)}${sync ? `&sync=true&_t=${Date.now()}` : ""}`,
      0,
      token,
    ),

  finopsResourceAction: (payload: {
    provider: string;
    action: string;
    resource_id: string;
    region?: string;
    dry_run?: boolean;
    /** Required in practice: the route refuses `"demo"` so a sample row
     *  cannot aim a real Stop or Terminate at the caller's own account.
     *  Omitting it sends the action through as if it were a real one. */
    account_id?: string;
  }, token?: string) =>
    post<{ ok: boolean; message: string; command?: string; output?: string; dry_run?: boolean }>(
      "/api/finops/resources/action",
      payload,
      undefined,
      token,
    ),

  finopsDeleteAllResources: (payload: {
    provider: string;
    account_id?: string;
    confirm_phrase: string;
    dry_run?: boolean;
  }, token?: string) =>
    post<{
      ok: boolean;
      message: string;
      deleted_count?: number;
      total_savings_usd?: number;
      dry_run?: boolean;
      actions?: Array<{ resource: string; type: string; action: string; savings: number; cmd: string }>;
    }>("/api/finops/resources/delete-all", payload, undefined, token),
};

export type ConnectionSetupStep = {
  title: string;
  body: string;
  snippet: string;
  language: string;
};

export type MyConnection = {
  provider: string;
  account_id: string;
  display_name: string;
  region: string;
  role_arn: string;
  status: string;
};

export type ConnectionSetup = {
  provider: string;
  external_id?: string;
  grants: string;
  stores_secret: boolean;
  steps: ConnectionSetupStep[];
  /** AWS only: the account a trust policy has to name. Empty when the
   *  deployment has no AWS identity -- it asks STS rather than reading an
   *  env var -- in which case no AWS connection can be completed yet. */
  our_account_id?: string;
  /** Why `our_account_id` is empty, when it is: missing credentials, an
   *  invalid key, an expired token, a denied call, or an unreachable AWS.
   *  Five faults with five different fixes; the page used to name one of
   *  them and hedge. */
  identity_problem?: string;
  /** GCP only: the service account the customer grants access to. Comes
   *  from the deployment's own credentials -- never a hard-coded address. */
  service_account_email?: string;
  /** GCP: the dataset label key that proves the caller controls the dataset. */
  ownership_label?: string;
  /** AWS only: the exact IAM actions the role will be granted.
   *
   *  The connect page builds the command that CREATES that role, so a list
   *  written out in the page is a second source of truth for what the
   *  customer actually grants — and the only one that takes effect. Prefer
   *  this; the page's own copy is a fallback for the minutes after a
   *  frontend deploy when the API has not caught up, and a test holds the
   *  two equal. */
  policy_actions?: string[];
  /** Set only when this deployment is the thing that is broken AND the
   *  caller operates it. A visitor is told there is nothing they can do,
   *  which is true; without this the person who CAN fix it was told the
   *  same thing. */
  operator_hint?: string;
  existing_connection?: {
    account_id: string;
    role_arn: string;
    region: string;
    display_name: string;
  } | null;
};

export type ConnectionVerifyResult = {
  ok: boolean;
  account_id: string;
  message: string;
  provider: string;
  connection_id: string;
  /** Adapter-specific payload beyond `message` -- populated by GitHub's
   *  Terraform scan (see connections/github.py), empty for every other
   *  provider. A predicted cost from static code, never live billing data. */
  data?: {
    items?: Array<{ label: string; sku: string; monthly: number }>;
    missing?: string[];
    monthly_cost?: number;
    region?: string;
  };
};

/** One row in the GitHub App repo picker. Shaped by the backend from
 *  GitHub's own repo object -- see `_shape_repo` in api.py -- so this type
 *  only needs the fields the picker actually renders. */
export type GitHubRepo = {
  full_name: string;
  private: boolean;
  language: string | null;
  pushed_at: string | null;
  html_url: string;
  default_branch: string;
};

export type GitHubDeploySetup = {
  steps: ConnectionSetupStep[];
  deploy_environment: string;
  terraform_version: string;
};

export type GitHubDeployResult = {
  url: string;
  number: number;
  branch: string;
  base: string;
  files: string[];
  /** Secrets and repository variables the workflow reads that still have
   *  to be set in the repository (Settings → Secrets and variables). */
  inputs: { name: string; kind: "secret" | "variable" }[];
};

export type GitHubReposResponse = {
  /** Whether the App is installed anywhere for this owner. False means the
   *  list below (if non-empty) is public repos only. */
  installed: boolean;
  github_login: string;
  repos: GitHubRepo[];
  /** Per-installation fetch failures -- e.g. one installation revoked
   *  mid-session -- surfaced rather than silently dropped. */
  errors: string[];
};

export type FinOpsNode = {
  id: string;
  kind: string;
  label: string;
  monthly_usd: number;
  share: number;
  utilization: string;
  waste_usd: number;
  status: "healthy" | "warning" | "action_needed" | "optimized";
  alert?: string;
};

export type FinOpsTechnique = {
  id: string;
  name: string;
  category: string;
  monthly_saving: number;
  confidence: string;
  description: string;
  terraform_diff: string;
};

export type FinOpsLiveResponse = {
  account: {
    id: string;
    name: string;
    provider: string;
    cloud_label: string;
    cloud_logo: string;
    region: string;
    synced_at: string;
    status: string;
    resource_count: number;
    /** USD unless the provider could not give a USD figure. */
    currency?: string;
    /** AWS: Cost Explorer could not be read, so spend shows as zero. */
    cost_error?: string;
    /** Azure: the inventory could not be read; costs are still real. */
    inventory_error?: string;
    /** GCP: projects skipped for want of Viewer, and why. */
    inventory_skipped?: Record<string, string>;
  };
  summary: {
    total_monthly_usd: number;
    previous_monthly_usd: number;
    projected_monthly_usd: number;
    realizable_savings_usd: number;
    savings_percentage: number;
    health_grade: string;
    efficiency_score: number;
  };
  nodes: FinOpsNode[];
  techniques: FinOpsTechnique[];
};

export type FinOpsReportLegendItem = {
  id: string;
  name: string;
  color: string;
  accrued: number;
};

export type FinOpsReportSeriesBucket = {
  date: string;
  total: number;
  cumulative?: number;
  breakdown: Record<string, number>;
};

export type FinOpsReportTableItem = {
  id: string;
  service: string;
  resource: string;
  category: string;
  subcategory: string;
  account: string;
  region: string;
  accrued_usd: number;
  prev_usd?: number;
  change_pct?: number;
  has_network_costs: boolean;
  tag_team: string;
};

export type FinOpsReportResponse = {
  report_name: string;
  timeframe: string;
  date_range: string;
  comparing_label?: string;
  date_bin: string;
  total_accrued_usd: number;
  previous_accrued_usd?: number;
  change_pct?: number;
  group_by: string[];
  legend: FinOpsReportLegendItem[];
  series: FinOpsReportSeriesBucket[];
  table_items: FinOpsReportTableItem[];
};

export type FinOpsPlanningResponse = {
  budget_usd: number;
  current_accrued: number;
  forecasted_total: number;
  budget_utilization: number;
  forecasted_utilization: number;
  monthly_data: {
    month: string;
    spend: number;
    isForecast: boolean;
    low?: number;
    high?: number;
  }[];
  unit_economics: {
    label: string;
    value: string;
    subtext: string;
    trend: "up" | "down" | "neutral" | "alert";
  }[];
  account_id: string;
  resource_count?: number;
};

/** Prices are the product. Format them once, consistently, everywhere. */
export function money(value: number, decimals = 2): string {
  return `$${value.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })}`;
}

/**
 * A line's share of a bill, as a label.
 *
 * Rounding on its own turns every share under half a percent into "0%", and
 * "$2.55  0%" reads as "this one is free" next to a figure that plainly is
 * not. Below the rounding floor the honest label is "<1%". A line that
 * really costs nothing keeps "0%", because there it is true.
 *
 * Takes the fraction rather than the two figures: callers hold shares that
 * were computed against a particular total upstream, and re-deriving one
 * here from whichever total is in scope is how a percentage ends up being
 * of the wrong thing.
 */
export function sharePct(fraction: number): string {
  if (!Number.isFinite(fraction) || fraction <= 0) return "0%";
  const pct = fraction * 100;
  return pct < 0.5 ? "<1%" : `${Math.round(pct)}%`;
}

/**
 * "6 Dec 2026, 08:58 UTC" — short enough for a pill, precise enough to be
 * checked against the provider's own page.
 *
 * Fixed in UTC, for two reasons. It was rendering in the viewer's timezone
 * inside a label that said UTC, so an 08:58 fetch read as "14:28 UTC" in
 * India. And the pages that show it render on the server, where the zone is
 * not the viewer's: the same timestamp produced two different strings and
 * the client quietly replaced the one that had been sent.
 */
export function freshness(iso: string): string {
  const when = new Date(iso).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
  });
  return `${when} UTC`;
}

/**
 * Per-cloud totals over only the services every cloud prices.
 *
 * A cross-cloud comparison is only meaningful when both sides cover the
 * same ground. AWS prices twenty-one components; Azure and GCP have
 * adapters for seven, so their raw totals are lower for a reason that has
 * nothing to do with being cheaper. Ranking those raw figures put "$336"
 * above "$649" and called it the winner, which is the opposite of true.
 *
 * This sums each cloud over the intersection of the line items they all
 * price, so the numbers answer one question: for the same set of services,
 * who charges less. `covered` says how many that was, so the interface can
 * state what the comparison actually covered rather than implying it is
 * the whole bill.
 */
export function comparableTotals(
  clouds: Record<string, Option[]>,
  label = "Most reliable",
): { provider: string; option: Option; total: number; covered: number }[] {
  const base = (item: LineItem) => item.label.replace(/ ×.*$/, "");

  const picked = Object.entries(clouds)
    .map(([provider, options]) => ({
      provider,
      option: options.find((o) => o.label === label) ?? options[0],
    }))
    .filter((r) => r.option && r.option.items.length > 0);

  if (picked.length < 2) return [];

  const shared = picked
    .map((r) => new Set(r.option.items.map(base)))
    .reduce((a, b) => new Set([...a].filter((x) => b.has(x))));

  if (shared.size === 0) return [];

  return picked
    .map((r) => ({
      provider: r.provider,
      option: r.option,
      total: r.option.items
        .filter((i) => shared.has(base(i)))
        .reduce((sum, i) => sum + i.monthly_usd, 0),
      covered: shared.size,
    }))
    .sort((a, b) => a.total - b.total);
}

// -------------------------------------------------------------
// Project P74: IaC Multi-Environment Deployment Client Helpers
// -------------------------------------------------------------

export interface IacEnvironmentConfig {
  name: string;
  cloud_provider: "aws" | "gcp" | "azure";
  region: string;
  vpc_cidr: string;
  availability_zones: string[];
  enable_nat_gateway: boolean;
  single_nat_gateway: boolean;
  instance_type: string;
  min_capacity: number;
  max_capacity: number;
  desired_capacity: number;
  db_instance_class: string;
  db_allocated_storage: number;
  db_multi_az: boolean;
  db_read_replica_count: number;
  db_backup_retention_period: number;
  db_deletion_protection: boolean;
  cache_node_type: string;
  num_cache_nodes: number;
  cache_automatic_failover: boolean;
  s3_versioning_status: "Suspended" | "Enabled";
  monthly_estimated_cost: number;
  cost_breakdown: Record<string, number>;
}

export interface IacEnvironmentRecord {
  name: string;
  status: "HEALTHY" | "DEGRADED" | "DEPLOYING" | "DRIFTED" | "ROLLING_BACK" | "FAILED";
  active_version: string;
  is_locked: boolean;
  lock_reason?: string | null;
  parameters: IacEnvironmentConfig;
  live_resources: Record<string, any>;
  last_deployed_at: string;
  last_drift_check_at?: string | null;
  last_drift_status?: string | null;
  created_at: string;
  updated_at: string;
}

export interface IacDeploymentRecord {
  id: string;
  environment_name: string;
  version: string;
  triggered_by: string;
  trigger_type: "MANUAL" | "CI_CD" | "AUTO_REMEDIATION" | "ROLLBACK";
  status: "PLANNING" | "IN_PROGRESS" | "SUCCESS" | "FAILED" | "ROLLED_BACK";
  plan_summary: Record<string, any>;
  parameters_snapshot: Record<string, any>;
  execution_logs: string[];
  duration_ms: number;
  rollback_from_id?: string | null;
  created_at: string;
}

export interface IacDriftItem {
  resource_id: string;
  resource_type: string;
  attribute: string;
  expected_value: any;
  actual_value: any;
  severity: "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
}

export interface IacDriftAuditRecord {
  id: string;
  environment_name: string;
  is_drifted: boolean;
  drift_count: number;
  detected_drifts: IacDriftItem[];
  execution_time_ms: number;
  detected_at: string;
  remediation_plan: string[];
}

export interface IacMetricSnapshot {
  timestamp: string;
  request_rate_rps: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  p99_latency_ms: number;
  error_rate_pct: number;
  cpu_utilization_pct: number;
  healthy_host_count: number;
}

export interface IacFailureIncidentRecord {
  id: string;
  environment_name: string;
  scenario_type: string;
  status: string;
  description: string;
  recovery_action: string;
  mttr_seconds: number;
  pre_metrics: IacMetricSnapshot;
  incident_metrics: IacMetricSnapshot;
  recovery_metrics: IacMetricSnapshot;
  created_at: string;
  resolved_at: string;
}

export interface IacDevOpsMetrics {
  deployment_frequency_per_day: number;
  lead_time_for_changes_minutes: number;
  mttr_seconds: number;
  change_failure_rate_percent: number;
  total_deployments: number;
  successful_deployments: number;
  rollback_count: number;
  drift_incidence_rate_percent: number;
  cost_differential_dev_vs_prod_ratio: number;
  avg_plan_duration_seconds: number;
  avg_apply_duration_seconds: number;
}

export const iacApi = {
  getEnvironments: async (signal?: AbortSignal): Promise<IacEnvironmentRecord[]> => {
    const res = await fetch(`${BASE}/api/iac/environments`, { cache: "no-store", signal });
    if (!res.ok) throw new Error(`Failed to fetch environments: ${res.statusText}`);
    return res.json();
  },
  getEnvironment: async (name: string, signal?: AbortSignal): Promise<IacEnvironmentRecord> => {
    const res = await fetch(`${BASE}/api/iac/environments/${name}`, { cache: "no-store", signal });
    if (!res.ok) throw new Error(`Failed to fetch environment ${name}`);
    return res.json();
  },
  deploy: async (body: {
    environment_name: string;
    parameter_overrides?: Record<string, any>;
    dry_run_only?: boolean;
    triggered_by?: string;
  }, token?: string): Promise<IacDeploymentRecord> => {
    const res = await fetch(`${BASE}/api/iac/deploy`, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json", ...bearer(token) },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Deployment failed");
    }
    return res.json();
  },
  rollback: async (body: {
    environment_name: string;
    target_deployment_id?: string;
    reason?: string;
  }, token?: string): Promise<IacDeploymentRecord> => {
    const res = await fetch(`${BASE}/api/iac/rollback`, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json", ...bearer(token) },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Rollback failed");
    }
    return res.json();
  },
  detectDrift: async (body: {
    environment_name: string;
    auto_remediate?: boolean;
  }, token?: string): Promise<IacDriftAuditRecord> => {
    const res = await fetch(`${BASE}/api/iac/drift-detection`, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json", ...bearer(token) },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error("Drift detection failed");
    return res.json();
  },
  simulateFailure: async (body: {
    environment_name: string;
    scenario_type: string;
  }, token?: string): Promise<IacFailureIncidentRecord> => {
    const res = await fetch(`${BASE}/api/iac/simulate-failure`, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json", ...bearer(token) },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error("Failure simulation failed");
    return res.json();
  },
  getMetrics: async (signal?: AbortSignal): Promise<IacDevOpsMetrics> => {
    const res = await fetch(`${BASE}/api/iac/metrics`, { cache: "no-store", signal });
    if (!res.ok) throw new Error("Failed to fetch DevOps metrics");
    return res.json();
  },
  getDeployments: async (environment_name?: string, signal?: AbortSignal): Promise<IacDeploymentRecord[]> => {
    const url = environment_name
      ? `${BASE}/api/iac/deployments?environment_name=${environment_name}`
      : `${BASE}/api/iac/deployments`;
    const res = await fetch(url, { cache: "no-store", signal });
    if (!res.ok) throw new Error("Failed to fetch deployments");
    return res.json();
  },
  getTerraformFiles: async (
    environment_name: string,
    signal?: AbortSignal,
  ): Promise<{ environment: string; files: Record<string, string> }> => {
    const res = await fetch(`${BASE}/api/iac/terraform/${environment_name}`, {
      cache: "no-store",
      signal,
    });
    if (!res.ok) throw new Error(`Failed to fetch terraform files for ${environment_name}`);
    return res.json();
  },
  getDownloadUrl: (environment_name: string): string => {
    return `${BASE}/api/iac/terraform/${environment_name}/download`;
  },
};

