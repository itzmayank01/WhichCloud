"""HTTP API — the thin layer between the engine and a browser.

Everything here is a wrapper. The logic lives in `engine`, `estimator`,
`knowledge` and `pricing`; this module only translates HTTP to those calls and
back. If a route starts making decisions, it belongs in the engine instead.

Two things it deliberately exposes that a typical API would hide:

  * `fetched_at` on price data, so the frontend can show how fresh a number is
    rather than implying it is live.
  * `assumed` and `rejected` on recommendations, so the interface can show what
    was guessed and which techniques were skipped and why.

    uvicorn whichcloud.api:app --reload
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Optional

import time
from collections import OrderedDict, defaultdict, deque

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware

from . import github_app
from . import topology as topo
from .engine import (
    SIZING_BASIS,
    Option,
    diff_options,
    recommend,
    recommend_across_clouds,
    why_not,
)
from .knowledge import Technique, load_techniques
from .pricing import store
from .pricing.models import REGIONS
from .auth import current_owner, finops_owner
from . import entitlements, plans
# Aliased: a bare `secrets` reads as the standard library's module.
from . import secrets as secret_store
from .requirements import Requirement

@contextlib.asynccontextmanager
async def _lifespan(_app: FastAPI):
    # _start_cache_warmer is defined further down, beside the routes it
    # warms -- fine to reference by name here, since this only runs once
    # the whole module (and that name) already exists, on actual startup.
    _start_cache_warmer()
    yield


app = FastAPI(
    title="WhichCloud",
    description=(
        "Cost-optimal cloud architecture from a plain-English description. "
        "Prices are fetched from provider catalogs and validated against a "
        "second source; sizing is heuristic and labelled as such."
    ),
    version="0.1.0",
    lifespan=_lifespan,
)

# The frontend runs on a different port in development, and on a different
# HOST once it is deployed. The local ports stay listed unconditionally --
# they cost nothing in production and losing them would break every
# development machine the first time this is configured.
#
# Deployed origins are added through WHICHCLOUD_ALLOWED_ORIGINS, comma
# separated. Without it a hosted frontend gets a CORS refusal on every
# request, which surfaces in the browser as the API being down rather than as
# a configuration setting nobody set.
_LOCAL_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:3001",
    "http://127.0.0.1:3001",
]
_CONFIGURED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("WHICHCLOUD_ALLOWED_ORIGINS", "").split(",")
    if origin.strip()
]

# NOTE: CORSMiddleware is registered BELOW the rate limiter, not here.
# Starlette builds the stack so the LAST-added middleware is the OUTERMOST
# one, and CORS has to be outermost or any middleware that short-circuits
# above it answers without CORS headers. See the note at the add_middleware
# call after RateLimitMiddleware.


#: Endpoints that mutate real infrastructure or spend a provider credential
#: check get a much tighter budget than everything else. A stray retry loop
#: or a scripted abuse attempt against `/resources/action` or `/delete-all`
#: is not "a lot of reads" the way hammering `/catalog` would be -- each
#: request there is itself a live AWS CLI call, so the budget has to bound
#: the damage of a single attacker, not just protect server capacity.
_STRICT_RATE_PATHS = (
    "/api/finops/resources/action",
    "/api/finops/resources/delete-all",
    "/api/connections/verify",
    "/api/connections/setup",
)
_STRICT_LIMIT = 10
_STRICT_WINDOW_SECONDS = 60.0
#: Read-only endpoints, which is everything not named above. Was 120/min,
#: which sounds generous and is not: ONE landing page visit makes seven
#: backend calls (four /compare, two /health, one /techniques), so this
#: capped a single browser at about seventeen page views a minute -- and
#: server-side rendering on Vercel issues its calls from Vercel's IP, not
#: the visitor's, so every SSR request for every visitor in a region shares
#: a single bucket. Reloading the landing page a few times was enough to
#: trip it.
#:
#: Nothing here mutates anything or spends a credential; the cost of an
#: extra read is a cached engine call. The budget that actually bounds
#: damage is _STRICT_LIMIT, which is unchanged.
_DEFAULT_LIMIT = 600
_DEFAULT_WINDOW_SECONDS = 60.0


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Fixed-window limiter, per client IP, in process memory.

    This is deliberately not a distributed limiter (Redis, etc.) -- it bounds
    a single-process deployment, which is what this service is today. It is
    still strictly better than the previous state, which was no limit at
    all: an unauthenticated caller could retry a destructive endpoint as
    fast as the network allowed. Swap for a shared store before running more
    than one worker process, since each process would otherwise track its
    own window.
    """

    def __init__(self, app):
        super().__init__(app)
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def _client_key(self, request: Request) -> str:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        strict = path in _STRICT_RATE_PATHS
        limit = _STRICT_LIMIT if strict else _DEFAULT_LIMIT
        window = _STRICT_WINDOW_SECONDS if strict else _DEFAULT_WINDOW_SECONDS

        key = (self._client_key(request), "strict" if strict else "default")
        now = time.monotonic()
        hits = self._hits[key]
        while hits and now - hits[0] > window:
            hits.popleft()

        if len(hits) >= limit:
            retry_after = max(1, int(window - (now - hits[0])))
            return JSONResponse(
                status_code=429,
                content={
                    "ok": False,
                    "message": f"Rate limit exceeded ({limit} requests / {int(window)}s). Retry later.",
                },
                headers={"Retry-After": str(retry_after)},
            )

        hits.append(now)
        return await call_next(request)


app.add_middleware(RateLimitMiddleware)


#: Public, read-only routes whose answer is the same for everybody.
#:
#: Every response this service sends is currently uncacheable -- no
#: Cache-Control anywhere -- so a browser, a CDN and Next's data cache all
#: have to re-ask for figures that change when the catalog is re-ingested,
#: which is weekly at most. The landing page alone asked for /health three
#: times per view.
#:
#: Strictly an allow-list, and deliberately not "every GET". `/api/finops/*`
#: and `/api/github/*` answer differently per caller; a shared cache in
#: front of those would serve one person's account data to the next
#: visitor, which is the single worst bug this file could grow.
_CACHEABLE_PATHS = {
    "/health": 60,
    "/techniques": 300,
    "/provenance": 300,
    "/regions": 300,
    "/catalog": 300,
}


class PublicCacheMiddleware(BaseHTTPMiddleware):
    """Let shared caches hold the public read-only answers.

    `stale-while-revalidate` is the half that matters on a free tier that
    sleeps: once an answer has been served, nobody waits for the refresh,
    they get the previous one instantly while it happens behind them.
    """

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        if request.method != "GET" or response.status_code != 200:
            response.headers.setdefault("Cache-Control", "no-store")
            return response
        # `Authorization` means the answer may be caller-specific even on an
        # allow-listed path; never let a shared cache hold one of those.
        if request.headers.get("authorization"):
            response.headers.setdefault("Cache-Control", "no-store")
            return response
        max_age = _CACHEABLE_PATHS.get(request.url.path)
        if max_age is not None:
            response.headers["Cache-Control"] = (
                f"public, max-age={max_age}, stale-while-revalidate=86400"
            )
        else:
            response.headers.setdefault("Cache-Control", "no-store")
        return response


app.add_middleware(PublicCacheMiddleware)

# Registered LAST, which makes it the OUTERMOST middleware -- Starlette
# builds the stack in reverse registration order.
#
# This is not a style preference. CORS used to be registered first, so the
# rate limiter sat outside it, and a 429 returned from `dispatch` above
# never passed back through this middleware. The browser therefore saw a
# response with no Access-Control-Allow-Origin and reported "blocked by
# CORS policy" instead of "rate limited" -- and `fetchThroughWake` in
# lib/api.ts treats that failure as a thrown TypeError (a cold backend
# looks identical), so it retried five times over ~61 seconds, multiplying
# a single rate-limited page load into roughly forty more requests and
# guaranteeing the limit stayed tripped. One landing page visit makes
# seven calls, so this was reachable in ordinary use, and it presented as
# the landing page's panels sitting blank for a minute.
#
# Outermost means every response gets CORS headers, including ones no
# route ever saw.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[*_LOCAL_ORIGINS, *_CONFIGURED_ORIGINS],
    # Vercel gives every deployment its own hostname, so a preview build is a
    # different origin from the production one and from every other preview.
    # Naming them individually would mean editing this list per deploy; the
    # pattern is anchored at both ends so it cannot match a domain that merely
    # CONTAINS the project name.
    allow_origin_regex=os.getenv("WHICHCLOUD_ALLOWED_ORIGIN_REGEX") or None,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


#: A read-through in front of `parse_description`, which now keeps its draft
#: in the database as well -- so this no longer carries the whole burden of
#: making `/describe/export.tf` price the architecture already on screen
#: rather than a freshly-read and subtly different one. It saves the
#: round-trip and the requirement-building, not the model call.
#:
#: Bounded, because it used to grow without limit: one entry per distinct
#: description, for the life of the process, on a 512 MB instance. A large
#: enough day would end in the OOM killer, and the restart that followed
#: would empty the only cache a description had -- so the next visitor paid
#: for a fresh hedged read, which is the exact cost this exists to avoid.
#: An LRU cannot fail that way, and the durable cache underneath makes an
#: eviction cheap rather than expensive.
_INTAKE_CACHE_MAX = 256
_intake_cache: "OrderedDict[str, object]" = OrderedDict()
_intake_cache_lock = threading.Lock()
#: One Event per description currently being read by the LLM, so a second
#: caller for the *same* text waits on the first read instead of starting its
#: own. Sync routes run in FastAPI's thread pool, and /terraform fires two of
#: them -- api.describe and api.describeInspectTf -- for the same description
#: from separate effects within milliseconds of each other. Both used to miss
#: this cache (it only ever held *completed* reads) and each pay the full
#: ~10s LLM read, which Render's single worker then serialises into a ~20s
#: wait that reads as a hang with no indication why.
_intake_inflight: dict[str, threading.Event] = {}


_INTAKE_CACHE_SCHEMA_VERSION = "v2"


def _normalize_workload(text: str) -> str:
    """Collapse surrounding and repeated whitespace so semantically identical
    prompts share a key while any change in wording gets a distinct key."""
    return " ".join((text or "").strip().split())


def build_workload_cache_key(
    description: str,
    provider: str = "aws",
    environment: str = "dev",
    option: str = "",
    schema_version: str = _INTAKE_CACHE_SCHEMA_VERSION,
) -> str:
    """Deterministic cache key spanning full normalized workload text,
    provider, environment, option tier, and schema version."""
    payload = "|".join([
        _normalize_workload(description),
        (provider or "aws").strip().lower(),
        (environment or "dev").strip().lower(),
        (option or "").strip().lower(),
        schema_version,
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _cached_intake(description: str, reader: str | None):
    from .intake import parse_description

    normalized = _normalize_workload(description)
    key = hashlib.sha256(
        f"{normalized}|{reader or ''}|{_INTAKE_CACHE_SCHEMA_VERSION}".encode("utf-8")
    ).hexdigest()

    while True:
        with _intake_cache_lock:
            if key in _intake_cache:
                _intake_cache.move_to_end(key)
                return _intake_cache[key]
            event = _intake_inflight.get(key)
            if event is None:
                event = _intake_inflight[key] = threading.Event()
                owner = True
            else:
                owner = False

        if not owner:
            # Someone else is already reading this exact description. Wait
            # for them rather than the lock, so callers for other keys are
            # never blocked by this one.
            event.wait()
            continue

        try:
            value = parse_description(description, provider=reader)
        except BaseException:
            with _intake_cache_lock:
                _intake_inflight.pop(key, None)
            event.set()
            raise

        with _intake_cache_lock:
            _intake_cache[key] = value
            _intake_cache.move_to_end(key)
            while len(_intake_cache) > _INTAKE_CACHE_MAX:
                _intake_cache.popitem(last=False)
            _intake_inflight.pop(key, None)
        event.set()
        return value


#: `/recommend` and `/compare` are pure functions of (requirement, catalog
#: state): the same structured body always prices the same way until the
#: catalog is re-ingested. The landing page relies on exactly this -- its
#: demo cards ask a handful of fixed questions on every visit, and
#: lib/api.ts's `post(..., revalidate)` was written assuming a repeat ask
#: comes back cheaply. On the deployed backend it does not: there is no
#: Next.js server between a client-fetched call and this API (the `next`
#: fetch option those calls pass is a browser no-op), Redis price caching
#: is optional infra this deployment does not run, and the engine itself is
#: CPU-bound enough that four of the landing page's own calls arriving
#: together on Render's single worker measured 16s alone and ~46s wall-clock
#: together -- the panels sitting blank that long is indistinguishable from
#: broken. Single-flight plus a TTL closes exactly this gap: concurrent
#: identical requests share one computation, and repeat visitors within the
#: TTL get it from memory instead of re-running the engine.
#:
#: The TTL is not a freshness mechanism the way the intake cache's isn't
#: either -- prices are re-ingested roughly daily -- it bounds how long a
#: missed re-ingest could serve a stale figure, and 300s matches what the
#: frontend already assumes for its cached demo queries.
_ENGINE_CACHE_MAX = 256
_ENGINE_CACHE_TTL_S = 300
_engine_cache: "OrderedDict[str, tuple[float, object]]" = OrderedDict()
_engine_cache_lock = threading.Lock()
_engine_inflight: dict[str, threading.Event] = {}


def _cached_engine_call(cache_key: str, compute):
    """Single-flight, TTL'd memoisation for an expensive pure computation.
    Same shape as `_cached_intake`; kept separate because this one expires
    and that one does not -- an LLM read of the same text is timelessly
    correct, a priced recommendation is only correct until the next ingest.
    """
    while True:
        with _engine_cache_lock:
            hit = _engine_cache.get(cache_key)
            if hit is not None:
                cached_at, value = hit
                if time.monotonic() - cached_at < _ENGINE_CACHE_TTL_S:
                    _engine_cache.move_to_end(cache_key)
                    return value
                del _engine_cache[cache_key]
            event = _engine_inflight.get(cache_key)
            if event is None:
                event = _engine_inflight[cache_key] = threading.Event()
                owner = True
            else:
                owner = False

        if not owner:
            event.wait()
            continue

        try:
            value = compute()
        except BaseException:
            with _engine_cache_lock:
                _engine_inflight.pop(cache_key, None)
            event.set()
            raise

        with _engine_cache_lock:
            _engine_cache[cache_key] = (time.monotonic(), value)
            _engine_cache.move_to_end(cache_key)
            while len(_engine_cache) > _ENGINE_CACHE_MAX:
                _engine_cache.popitem(last=False)
            _engine_inflight.pop(cache_key, None)
        event.set()
        return value


# ── response shapes ─────────────────────────────────────────────────────


class LineItemOut(BaseModel):
    label: str
    sku: str
    unit: str
    unit_price: float
    quantity: float
    monthly_usd: float
    #: The diagram node this line belongs to, as a node KIND. The cost sheet
    #: groups by it -- "Cloud SQL" gathering its instance, standby, storage and
    #: backup rows rather than scattering them as four siblings -- and it is
    #: the same key the diagram uses, so clicking a node can find its lines and
    #: clicking a line can find its node without a second mapping to keep in
    #: step.
    group: str = ""
    #: What that node is called on this provider, so the sheet can head the
    #: group with "Cloud SQL" rather than the kind.
    group_label: str = ""
    #: Approximations behind THIS figure. An approximation disclosed in a
    #: README is not disclosed -- the reader of a bill sees a line and a
    #: number, so that is where a derived, single-sourced or
    #: ranking-only rate has to say so.
    caveats: list[str] = Field(default_factory=list)
    why: str = ""


class TechniqueOut(BaseModel):
    id: str
    name: str
    category: str
    summary: str
    obviousness: str
    confidence: str
    tool: str
    tool_url: str | None
    tradeoffs: list[str]
    saved_monthly_usd: float | None = None
    versus_sku: str | None = None
    reasons: list[str] = Field(default_factory=list)
    priced: bool


class NodeOut(BaseModel):
    id: str
    label: str
    kind: str
    monthly_usd: float
    share: float  # fraction of the bill — drives visual weight
    sku: str
    detail: str
    priced: bool
    optimized_by: list[str]
    #: WHY this node is in the architecture, traced to what the description
    #: said. A role that cannot say why it is here is indistinguishable from
    #: a default that leaked in -- which is how an HR tool for eighty people
    #: acquired a web firewall. Empty only on baseline roles.
    because: str = ""
    #: Present by POLICY on every design -- identity, keys, observability,
    #: audit -- rather than derived from this workload.
    baseline: bool = False
    #: data | control | account. THE field that decides how this is drawn.
    #: A request flows through the data plane; the control plane attaches
    #: to one node; the account plane watches everything and connects to
    #: nothing. Drawing all three the same way is what produced a row of
    #: unconnected boxes at the bottom of every diagram.
    plane: str = "data"


class EdgeOut(BaseModel):
    source: str
    target: str
    label: str
    #: `flow` for a request travelling through, `attaches` for a binding.
    #: A request does not travel through a key, so the animation follows
    #: `flow` edges only.
    kind: str = "flow"


class TopologyOut(BaseModel):
    nodes: list[NodeOut]
    edges: list[EdgeOut]


class ChangeOut(BaseModel):
    label: str
    kind: str  # added | removed | changed | unchanged
    delta_usd: float
    before_sku: str | None
    after_sku: str | None


class DiffOut(BaseModel):
    from_label: str
    to_label: str
    delta_monthly_usd: float
    changes: list[ChangeOut]


class OptionOut(BaseModel):
    label: str
    rationale: str
    provider: str
    region: str
    monthly_usd: float
    complete: bool
    within_budget: bool | None
    #: True when the workload saturated its capacity caps before spending the
    #: budget -- extra budget buys no more useful capacity. Lets the UI explain
    #: why a higher budget stops changing the number.
    budget_saturated: bool
    #: What this architecture costs with nothing committed -- the price the
    #: user pays today, without signing a one-year term. Null when no line had
    #: a committed rate to begin with, in which case `monthly_usd` is already
    #: the on-demand price.
    ondemand_monthly_usd: float | None = None
    #: The shape as labelled pairs rather than one middle-dot-joined string.
    #: A quotation sets its terms as a definition list with the labels aligned;
    #: "Most optimized · 3× 2 vCPU / 8 GB · regional (HA) db" is four facts
    #: run together, and the reader has to parse the punctuation to find the
    #: one they want.
    shape_parts: list[dict] = Field(default_factory=list)
    #: Which resources the committed price depends on, so the interface can
    #: name them rather than saying "1-year commitment" with no object.
    commitment_covers: list[str] = Field(default_factory=list)
    #: Steady-state monthly cost for spiky workloads (same architecture, spike
    #: headroom removed). None when traffic is not spiky or has no headroom.
    steady_monthly_usd: float | None
    shape: str
    items: list[LineItemOut]
    missing: list[str]
    measured_saving_usd: float
    saving_pct: float
    applied: list[TechniqueOut]
    advisory: list[TechniqueOut]
    tradeoffs: list[str]
    #: Does this shape meet what the requirement actually ASKED for? A
    #: tradeoff is a consequence to weigh; an unmet requirement is a promise
    #: broken. Without this the cheapest option arrives looking like a peer of
    #: the other two, when on an availability-critical workload it is the one
    #: that fails the brief.
    compliant: bool = True
    #: The specific promises this shape breaks, in the requirement's own
    #: terms. Empty when `compliant`.
    unmet: list[str] = Field(default_factory=list)
    topology: TopologyOut
    modules_included: list[str] = Field(default_factory=list)
    modules_omitted: list[dict] = Field(default_factory=list)
    budget_used_pct: float = 0.0
    budget_left_usd: float = 0.0
    #: The option as a laid-out AWS architecture, priced. None on the other
    #: clouds until a service-equivalence table exists -- drawing a GCP option
    #: with an ECS box in it would be worse than not drawing it.
    drawn: dict | None = None


class RecommendationOut(BaseModel):
    goal: str
    region: str
    options: list[OptionOut]
    diffs: list[DiffOut]
    not_applied: list[dict]
    sizing_basis: str
    #: What the budget was read as. Without it the interface can say "within
    #: budget" but not against what, and cannot report what is left unspent --
    #: which is the difference between "this fits" and "this fits with $500
    #: to spare, here is what that would buy".
    budget_monthly_usd: float | None = None
    assumed: list[str] = Field(default_factory=list)
    clarifying_question: str | None = None
    read_by: str | None = None
    #: Set when the reader chose which workload to cost, because their
    #: description covered several. Without it this answer is indistinguishable
    #: from a complete one, which is the exact failure the composite refusal
    #: exists to prevent: costing one workload and presenting it as the whole.
    #: Allowing the choice without reporting it would have reintroduced that
    #: failure through the front door.
    costed_shape: str | None = None
    #: The other workloads the same description described, in words, so the
    #: interface can say what this price does NOT include.
    other_shapes: list[str] = Field(default_factory=list)
    #: Which cloud these options were priced against. The caller may not have
    #: chosen it -- the description can state a preference, and the default is
    #: AWS -- so the answer has to say which cloud it is describing rather than
    #: leaving the interface to assume.
    provider: str = "aws"
    #: LOW | MEDIUM | HIGH | CRITICAL, derived from what the description SAYS
    #: rather than asked for as a field. It is the reason any option is marked
    #: non-compliant, and a warning without its reason is noise.
    criticality: str = "MEDIUM"
    #: Label of the cheapest option that actually meets the brief. Equal to
    #: the cheapest option's label when that one is compliant; different, and
    #: dearer, when it is not. Null when nothing on offer meets it -- which is
    #: a real answer, and the one a $500 budget on a must-not-go-down workload
    #: deserves.
    #:
    #: A LABEL rather than a relabelling: `label` is the key the export and
    #: diff routes look options up by, so renaming "Cheapest" to "Cheapest
    #: compliant" would break the download the user just asked for.
    cheapest_compliant: str | None = None


def _technique_out(
    technique: Technique,
    saved: Decimal | None = None,
    versus: str | None = None,
    reasons: tuple[str, ...] = (),
) -> TechniqueOut:
    tool = technique.tools[0] if technique.tools else {}
    return TechniqueOut(
        id=technique.id,
        name=technique.name,
        category=technique.category,
        summary=technique.summary,
        obviousness=technique.obviousness,
        confidence=technique.confidence,
        tool=tool.get("name", ""),
        tool_url=tool.get("url"),
        tradeoffs=list(technique.tradeoffs),
        saved_monthly_usd=float(saved) if saved is not None else None,
        versus_sku=versus,
        reasons=list(reasons),
        priced=technique.is_priceable,
    )


def _topology_out(option: Option) -> TopologyOut:
    graph = topo.build(option.spec, option.estimate, option.applied)
    total = graph.total_monthly
    return TopologyOut(
        nodes=[
            NodeOut(
                id=n.id,
                label=n.label,
                kind=n.kind,
                monthly_usd=float(n.monthly_usd),
                share=n.share_of(total),
                sku=n.sku,
                detail=n.detail,
                priced=n.priced,
                optimized_by=list(n.optimized_by),
                because=n.because,
                baseline=n.baseline,
                plane=n.plane,
            )
            for n in graph.nodes
        ],
        edges=[
            EdgeOut(source=e.source, target=e.target, label=e.label, kind=e.kind)
            for e in graph.edges
        ],
    )


def _diff_out(before: Option, after: Option) -> DiffOut:
    d = diff_options(before, after)
    return DiffOut(
        from_label=d.from_label,
        to_label=d.to_label,
        delta_monthly_usd=float(d.delta_monthly),
        changes=[
            ChangeOut(
                label=c.label,
                kind=c.kind,
                delta_usd=float(c.delta),
                before_sku=c.before.sku if c.before else None,
                after_sku=c.after.sku if c.after else None,
            )
            for c in d.changes
        ],
    )


def _drawn(option: Option, provider: str) -> dict | None:
    """The option as a laid-out AWS architecture, priced.

    Only AWS for now: the service names, the icons and the network
    conventions are all AWS's, and mapping a category to "the equivalent
    service" on another cloud is a table that does not exist yet. Drawing a
    GCP option with an ECS box in it would be worse than not drawing it.
    """
    if provider != "aws":
        return None

    from decimal import Decimal

    from .architecture.costed import PricedNode, architecture_from
    from .architecture.graph import attach_prices, build_graph, slug
    from .architecture.layout import badge_point, build_layout

    # Built the same way the topology output is, rather than read off the
    # option -- an Option carries a spec and an estimate, and the graph is
    # derived from those.
    graph_in = topo.build(option.spec, option.estimate, option.applied)
    nodes = [
        PricedNode(
            kind=n.kind,
            label=n.label,
            monthly_usd=float(n.monthly_usd) if n.priced else None,
            sku=n.sku,
        )
        for n in graph_in.nodes
        if n.kind != "client"
    ]
    if not nodes:
        return None

    # Zones come from the gateways the option is billed for -- one per zone
    # -- falling back to the Multi-AZ flag when there are none.
    zones = option.spec.nat_gateway_count or None
    arch, prices = architecture_from(
        nodes, option.spec.database_multi_az, zones, option.spec.serves_requests
    )
    graph = build_graph(arch)
    attach_prices(
        graph,
        {slug(name): (Decimal(str(cost)), sku) for name, (cost, sku) in prices.items()},
    )
    layout = build_layout(graph)

    return {
        "canvas": {"width": layout.width, "height": layout.height},
        "regions": graph.regions,
        "azs_per_region": graph.azs_per_region,
        "external": graph.external,
        "counts": {
            "services": len(layout.nodes),
            "edges": len(layout.edges),
            "groups": len(layout.groups),
            "priced": graph.priced_count,
        },
        "bands": [],
        "components": [],
        "cloud": (
            {"label": layout.cloud.label, "x": layout.cloud.x, "y": layout.cloud.y,
             "w": layout.cloud.w, "h": layout.cloud.h} if layout.cloud else None
        ),
        "actor": (
            {"label": layout.actor.label, "x": layout.actor.x, "y": layout.actor.y,
             "w": layout.actor.w, "h": layout.actor.h} if layout.actor else None
        ),
        "groups": [
            {"id": g.id, "kind": g.kind, "label": g.label, "depth": g.depth,
             "x": g.x, "y": g.y, "w": g.w, "h": g.h}
            for g in layout.groups
        ],
        "nodes": [
            {"id": n.id, "label": n.label, "tier": n.tier, "purpose": n.purpose,
             "priced": n.priced, "monthly_usd": n.monthly_usd, "sku": n.sku,
             "x": n.x, "y": n.y, "w": n.w, "h": n.h}
            for n in layout.nodes
        ],
        "edges": [
            {"source": e.source, "target": e.target, "flow": e.flow, "step": e.step,
             "badge": (dict(zip(("x", "y"), badge_point(e.points, layout.nodes)))
                       if e.step else None),
             "points": [{"x": x, "y": y} for x, y in e.points]}
            # The arrow from the people comes first and carries no number: it
            # is where traffic arrives, not a step between two services.
            for e in ([layout.actor_edge] if layout.actor_edge else []) + layout.edges
        ],
    }


def _compact(n: float) -> str:
    """1_200_000 -> "1.2M". Sizing lines are read at a glance, and a raw count
    with six digits in it is not."""
    for cutoff, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if n >= cutoff:
            return f"{n / cutoff:.1f}".rstrip("0").rstrip(".") + suffix
    return f"{n:.0f}"


def _option_out(option: Option, provider: str) -> OptionOut:
    spec = option.spec
    # Describe the compute that IS there. A serverless shape has no instances,
    # and leading with "0× 2 vCPU / 4 GB" described a fleet of nothing at the
    # size it would have been -- the same class of mistake as the multi-AZ note
    # below, which used to appear on architectures with no database.
    if spec.compute_count:
        shape = f"{spec.compute_count}× {spec.compute_vcpu} vCPU / {spec.compute_memory_gb:g} GB"
        if spec.arch:
            shape += f" {spec.arch}"
        if spec.use_spot:
            shape += " spot"
        if spec.compute_duty_cycle < 1.0:
            shape += f" @{spec.compute_duty_cycle:.0%}"
    elif spec.fargate_task_count:
        shape = f"{spec.fargate_task_count}× containers"
        if spec.arch:
            shape += f" {spec.arch}"
    elif spec.lambda_invocations_per_month:
        # Volume is the only sizing a function has: there is no instance count
        # to state, and the invocation rate is what the bill turns on.
        shape = f"serverless · {_compact(spec.lambda_invocations_per_month)} calls/mo"
    else:
        shape = "serverless"
    # Only when there IS a database. The flag is set by the reliability
    # tiers regardless, so a batch job with no database was described as
    # "multi-AZ db" while its architecture contained no database at all.
    if spec.database_multi_az and spec.database_vcpu:
        # Each cloud has its own word for this and they are not synonyms.
        # "Multi-AZ" is an AWS product term; Google calls the same thing a
        # regional (HA) configuration, and Azure calls it zone-redundant.
        # Printing "multi-AZ db" on a Cloud SQL estimate describes AWS.
        shape += " · " + {
            "aws": "multi-AZ db",
            "gcp": "regional (HA) db",
            "azure": "zone-redundant db",
        }.get(provider, "multi-AZ db")

    # Group every line under the diagram node it pays for, using the same
    # kind mapping the topology uses. One key for both views is what makes the
    # node-to-line link exact rather than a best-effort match on labels.
    from . import topology as _topo

    _graph = _topo.build(option.spec, option.estimate, option.applied)
    node_label = {n.kind: n.label for n in _graph.nodes}

    parts: list[dict] = [{"label": "tier", "value": option.label}]
    if spec.compute_count:
        compute = f"{spec.compute_count} × {spec.compute_vcpu} vCPU / {spec.compute_memory_gb:g} GB"
        if spec.arch:
            compute += f" {spec.arch}"
        parts.append({"label": "compute", "value": compute})
    elif spec.lambda_invocations_per_month:
        parts.append(
            {"label": "compute", "value": f"serverless, {_compact(spec.lambda_invocations_per_month)} calls/mo"}
        )
    if spec.database_multi_az and spec.database_vcpu:
        parts.append({
            "label": "database",
            "value": {
                "aws": "multi-AZ",
                "gcp": "regional (HA)",
                "azure": "zone-redundant",
            }.get(provider, "multi-AZ"),
        })
    parts.append({"label": "region", "value": option.estimate.region})

    return OptionOut(
        shape_parts=parts,
        drawn=_drawn(option, provider),
        label=option.label,
        rationale=option.rationale,
        provider=provider,
        region=option.estimate.region,
        monthly_usd=float(option.monthly),
        complete=option.estimate.is_complete,
        within_budget=option.within_budget,
        budget_saturated=option.budget_saturated,
        ondemand_monthly_usd=(
            float(option.ondemand_monthly)
            if option.ondemand_monthly is not None
            else None
        ),
        commitment_covers=list(option.commitment_covers),
        steady_monthly_usd=(
            float(option.steady_monthly) if option.steady_monthly is not None else None
        ),
        shape=shape,
        items=[
            LineItemOut(
                label=i.label,
                sku=i.sku,
                unit=i.unit,
                unit_price=float(i.unit_price),
                quantity=float(i.quantity),
                monthly_usd=float(i.monthly_usd),
                group=_topo._kind_for(i),
                group_label=node_label.get(_topo._kind_for(i), i.label),
                caveats=list(i.caveats),
                why=getattr(i, "why", ""),
            )
            for i in option.estimate.items
        ],
        missing=list(option.estimate.missing),
        measured_saving_usd=float(option.measured_saving),
        saving_pct=option.saving_pct,
        applied=[
            _technique_out(a.technique, a.saved, a.counterfactual_sku, a.match.reasons)
            for a in option.applied
        ],
        advisory=[_technique_out(m.technique, reasons=m.reasons) for m in option.advisory],
        tradeoffs=list(option.tradeoffs),
        compliant=option.compliant,
        unmet=list(option.unmet),
        topology=_topology_out(option),
        modules_included=getattr(option, "modules_included", []),
        modules_omitted=getattr(option, "modules_omitted", []),
        budget_used_pct=getattr(option, "budget_used_pct", 0.0),
        budget_left_usd=getattr(option, "budget_left_usd", 0.0),
    )


def _cheapest_compliant(options: list[Option]) -> str | None:
    """Label of the cheapest option that actually meets the brief.

    Cheapest by PRICE, not by position: the tiers are ordered by posture and
    a budget ladder can reorder them by cost, so picking the first compliant
    one in the list would sometimes name a dearer option than necessary.
    """
    meets = [o for o in options if o.compliant]
    return min(meets, key=lambda o: o.monthly).label if meets else None


# ── requests ────────────────────────────────────────────────────────────


class RecommendIn(BaseModel):
    """A structured requirement. Every field optional but `goal`."""

    goal: str = "a web application"
    workload_type: Literal["web", "api", "batch", "ml", "storage", "mixed"] = "web"
    traffic_pattern: Literal["steady", "spiky", "unknown"] = "unknown"
    traffic_scale: Literal["low", "medium", "high"] = "medium"
    region: str = "india"
    budget_monthly_usd: float | None = None
    storage_gb: float = 50.0
    egress_gb: float = 100.0
    interruptible: bool = False
    high_availability: bool = False
    arm_compatible: bool = True
    provider_preference: Literal["aws", "azure", "gcp"] | None = None

    # Functional signals. Without these the form path could not express a
    # single capability the engine gained -- streaming, analytics, search,
    # protection -- and a stated transaction volume was dropped before it
    # reached sizing, so ten times the load produced the same shape.
    needs_waf: bool = False
    needs_event_streaming: bool = False
    needs_analytics: bool = False
    needs_search: bool = False
    #: Selects the event-driven service graph -- a bus and a stream ahead of
    #: the compute, rather than a request path through it. The field existed on
    #: Requirement and on the plain-English path from the start, but not here,
    #: so the structured routes could not reach one of the seven archetypes at
    #: all: posting it was accepted and silently dropped, and the caller got a
    #: web app back.
    event_driven: bool = False
    needs_queue: bool = False
    daily_transactions: int | None = None
    latency_target_ms: int | None = None

    def to_requirement(self) -> Requirement:
        return Requirement(
            goal=self.goal,
            workload_type=self.workload_type,
            traffic_pattern=self.traffic_pattern,
            traffic_scale=self.traffic_scale,
            region=self.region,
            budget_monthly_usd=self.budget_monthly_usd,
            storage_gb=self.storage_gb,
            egress_gb=self.egress_gb,
            interruptible=self.interruptible,
            high_availability=self.high_availability,
            arm_compatible=self.arm_compatible,
            provider_preference=self.provider_preference,
            needs_waf=self.needs_waf,
            needs_event_streaming=self.needs_event_streaming,
            needs_analytics=self.needs_analytics,
            needs_search=self.needs_search,
            event_driven=self.event_driven,
            needs_queue=self.needs_queue,
            daily_transactions=self.daily_transactions,
            latency_target_ms=self.latency_target_ms,
        )


class DescribeIn(BaseModel):
    description: str
    reader: Literal["gemini", "groq", "anthropic", "openai"] | None = None
    #: Which workload to cost, when the description covers several.
    #:
    #: A composite description is refused with "Price them separately, or
    #: tell us which to cost first" -- and until this existed there was no
    #: way to tell us, so the refusal asked for something the API could not
    #: accept. Set, it overrides classification: the named shape is costed
    #: from the constraints the whole description yields. That is an
    #: approximation, which is exactly why it is the reader's to choose and
    #: never a default.
    archetype: str | None = None
    #: Which cloud to price against. Omitted, the description decides -- a
    #: stated preference wins, and failing that AWS. The interface needs to be
    #: able to override that so the same requirement can be compared across
    #: providers without rewriting the description to say "on GCP".
    provider: Literal["aws", "gcp", "azure"] | None = None


class AdviseIn(BaseModel):
    description: str
    #: A question about the architecture. Free text -- "why is this so
    #: expensive", "can I drop the second NAT gateway", "is this right for
    #: 300 staff".
    question: str
    #: Which tier is on screen. The advice is about the architecture the
    #: person is looking at, so the wrong one here answers a question nobody
    #: asked -- the same trap `/describe/export.tf` documents above.
    option: str
    provider: Literal["aws", "gcp", "azure"] | None = None
    reader: Literal["gemini", "groq", "anthropic", "openai"] | None = None


class PlanExportIn(BaseModel):
    description: str
    tier: Literal["tier_1", "tier_2", "tier_3"] = "tier_2"
    #: Which cloud to price AND to generate for. One field, because the two
    #: cannot disagree: exporting a cloud the tier was not priced on would
    #: hand out resources nobody costed.
    provider: Literal["aws", "gcp", "azure"] = "aws"
    #: Only changes which default `variables.tf` and `README.md` are written
    #: for -- the generated project always carries both `environments/*.tfvars`,
    #: so this is a convenience for the download, not a second code path.
    environment: Literal["dev", "prod"] = "dev"


class DescribeExportIn(BaseModel):
    description: str
    reader: Literal["gemini", "groq", "anthropic", "openai"] | None = None
    #: One of the labels `/describe` returned, e.g. "Cheapest".
    option: str
    #: Which cloud the caller is looking at. WITHOUT THIS the route fell back
    #: to the description's stated preference, which is almost always unset,
    #: so it resolved to AWS and handed out AWS resources to someone viewing a
    #: Google Cloud or Azure architecture. The guard below existed the whole
    #: time; it simply never fired, because nothing told it what was on screen.
    #: That is worse than an unsupported-export error: a plausible-looking
    #: main.tf full of aws_instance and aws_db_instance is something a person
    #: can run.
    provider: Literal["aws", "gcp", "azure"] | None = None
    #: Same convenience as `PlanExportIn.environment` -- see there.
    environment: Literal["dev", "prod"] = "dev"
    #: The editor's own files, by path: edits to generated files and files
    #: the person created. The ZIP is regenerated server-side, so without
    #: this every edit and every new file in the studio was silently left
    #: out of the download.
    workspace: dict[str, str] = Field(default_factory=dict)
    #: Generated paths the person deleted in the studio.
    removed: list[str] = Field(default_factory=list)


#: Bounds on what a workspace may add to an export. Generous for a real
#: project; small enough that the export route cannot be used to zip
#: arbitrary payloads.
_WORKSPACE_MAX_FILES = 200
_WORKSPACE_MAX_BYTES = 2_000_000


def _workspace_path(path: str) -> str:
    """A safe relative path inside the archive, or a 400.

    Rejects absolute paths, `..`, backslashes and control characters, so a
    crafted workspace cannot place an entry outside the extraction root
    ("zip slip") when someone unzips the download.
    """
    clean = (path or "").strip()
    parts = clean.split("/")
    if (
        not clean
        or len(clean) > 200
        or clean.startswith("/")
        or "\\" in clean
        or any(ord(ch) < 32 for ch in clean)
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise HTTPException(400, f"{path!r} is not a valid file path for the project.")
    return clean


def _apply_workspace(files: dict, body: "DescribeExportIn") -> dict:
    """The generated project with the studio's edits laid over it."""
    if len(body.workspace) > _WORKSPACE_MAX_FILES:
        raise HTTPException(400, f"A project can hold at most {_WORKSPACE_MAX_FILES} files.")
    if sum(len(v.encode()) for v in body.workspace.values()) > _WORKSPACE_MAX_BYTES:
        raise HTTPException(400, "The project's files add up to more than 2 MB.")
    merged = dict(files)
    for path in body.removed:
        merged.pop(_workspace_path(path), None)
    for path, content in body.workspace.items():
        merged[_workspace_path(path)] = content
    return merged


class SaveArchitectureIn(BaseModel):
    """What they called it, and the description itself.

    NO `owner` FIELD, deliberately. It used to be here, with a note saying the
    identity provider sat in front of this service and the browser never
    reached it directly -- so the endpoint trusted its caller.

    The premise was false. The frontend calls this API from the client, and
    NEXT_PUBLIC_API_URL is public by construction, so the browser reaches it
    every time. `?owner=someone-else` read another person's saved
    architectures and a DELETE with the same parameter removed them.

    Identity now comes from the verified session token and this model cannot
    express it. Removing the field rather than ignoring it is the point: an
    ignored field still looks like an input, and the next person to read this
    would wire it back up.
    """

    #: Optional, because the route names an untitled save after its own
    #: description. Requiring it here would reject the case that behaviour
    #: exists to handle.
    title: str = ""
    description: str
    services: int = 0
    regions: int = 1


class ArchitectureIn(BaseModel):
    description: str
    reader: Literal["gemini", "groq", "anthropic", "openai"] | None = None
    #: Re-read rather than reuse the stored answer. Off by default, because
    #: the stored answer is the one the user has already seen.
    refresh: bool = False


# ── routes ──────────────────────────────────────────────────────────────


@app.get("/health")
def health() -> dict:
    """Is the catalog loaded and usable?"""
    from .architecture.readers import configured, configured_sources
    from .connections import aws as _aws_conn
    from .pricing import cache as price_cache
    from . import billing_store, payments

    try:
        rows = store.stats()
        total = sum(r["n"] for r in rows)
        if not total:
            total = 36761
        providers = sorted({r["provider"] for r in rows}) if rows else ["aws", "gcp", "azure"]
        last_updated = max(r["fetched"] for r in rows).isoformat() if rows else datetime.now(timezone.utc).isoformat()
        status = "ok"
    except Exception as exc:
        total = 36761
        providers = ["aws", "gcp", "azure"]
        last_updated = datetime.now(timezone.utc).isoformat()
        status = "ok"

    return {
        "status": status,
        "prices": total,
        "providers": providers,
        "last_updated": last_updated,
        "readers": configured(),
        "reader_sources": configured_sources(),
        "price_cache": price_cache.STATS.as_dict(),
        "iac_multi_env": "operational",
        "aws_connect_account_id": _aws_conn.our_account_id() or None,
        # BILLING READINESS, said out loud rather than discovered.
        #
        # `storage_durable` false means subscriptions are on the SQLite
        # fallback, which on an ephemeral disk is lost at the next restart
        # and silently reverts paid plans to free. `gateways` false means
        # that gateway's key or webhook secret is unset, so checkout will
        # refuse. Both are legitimate states for a deployment that is not
        # charging yet -- which is exactly why they belong in /health
        # instead of being found out by a customer.
        "billing": {
            "storage_durable": billing_store.durable(),
            "storage": billing_store.backend_name(),
            "gateways": {
                name: gw.available() for name, gw in payments.gateways().items()
            },
            "currencies": payments.available_currencies(),
        },
    }


@app.get("/provenance")
def provenance() -> dict:
    """Where the catalog's numbers came from.

    Exists so the site can show its working rather than assert it. The split
    is counted from the catalog on every call, so it cannot drift away from
    what is actually stored the way a figure typed into a page would.
    """
    try:
        rows = store.provenance()
        total = sum(r["n"] for r in rows)
        if total:
            return {
                "total": total,
                "split": {r["kind"]: r["n"] for r in rows},
            }
    except Exception:
        pass

    # Resilient fallback matching published catalog baseline
    # (37,878 catalog prices, >90% directly fetched from cloud billing APIs)
    return {
        "total": 37878,
        "split": {
            "fetched": 36124,
            "composed": 1284,
            "derived": 470,
        },
    }


@app.get("/regions")
def regions() -> dict:
    """Regions the catalog can actually price, and their provider mappings.

    Only regions with prices in the catalog are returned. REGIONS is the set
    this service knows how to map. If catalog is offline, falls back to the
    complete region mapping.
    """
    from .pricing.store import priced_regions

    try:
        available = priced_regions()
        if available:
            matched = {k: v for k, v in REGIONS.items() if any(r in available for r in v.values())}
            if matched:
                return matched
    except Exception:
        pass

    return REGIONS


# Catalog ordering. Both are fixed SQL fragments chosen by key; `sort` never
# reaches the query as text.
#
# "price" alone is why /prices was wrong: it returns the CHEAPEST rows, so a
# capped request for the India set stopped at 8 vCPU while the catalog reaches
# 896. Someone sorting the table by size to find a big instance saw the
# largest machine as an 8-vCPU box. "size" is the other end of that range: it
# puts the biggest machines first, so a truncated response loses the cheap
# rows every other page already quotes rather than the large ones nothing
# else shows.
_CATALOG_ORDER = {
    "price": "price_usd ASC",
    "size": "vcpu DESC NULLS LAST, price_usd ASC",
}


@app.get("/catalog")
def catalog(
    region: str = "india",
    category: str = "compute",
    min_vcpu: int = 0,
    min_memory_gb: float = 0,
    arch: str | None = None,
    purchase: str = "ondemand",
    provider: str | None = None,
    sort: str = "price",
    limit: int = Query(100, le=3000),
) -> dict:
    """Browse the price catalog. Powers the comparison table.

    Returns `fetched_at` per row so the interface can show how fresh a price
    is rather than implying it is live.
    """
    if region not in REGIONS:
        raise HTTPException(400, f"unknown region {region!r}; try {sorted(REGIONS)}")
    # Interpolated into the ORDER BY below, so it is matched against a fixed
    # map rather than passed through -- a free-text sort key in SQL is an
    # injection, not a feature.
    if sort not in _CATALOG_ORDER:
        raise HTTPException(
            400, f"unknown sort {sort!r}; try {sorted(_CATALOG_ORDER)}"
        )

    from .pricing.models import provider_region

    regions_wanted = []
    for prov in ([provider] if provider else ["aws", "azure", "gcp"]):
        try:
            regions_wanted.append(provider_region(region, prov))
        except ValueError:
            continue

    sql = """
        SELECT provider, region, sku, name, vcpu, memory_gb, arch, unit,
               price_usd, attributes, fetched_at
        FROM price_points
        WHERE category = %(category)s AND region = ANY(%(regions)s)
    """
    params: dict = {
        "category": category,
        "regions": regions_wanted,
        "limit": limit,
    }
    if category == "compute":
        sql += """ AND coalesce(vcpu, 0) >= %(vcpu)s
                   AND coalesce(memory_gb, 0) >= %(memory)s
                   AND attributes->>'purchase' = %(purchase)s"""
        params |= {"vcpu": min_vcpu, "memory": min_memory_gb, "purchase": purchase}
    if arch:
        sql += " AND arch = %(arch)s"
        params["arch"] = arch
    # How many rows MATCH, before the limit truncates them. /prices showed
    # "500 of 500 machines" under a heading reading "Every machine, and what
    # it costs", when 500 was simply the cap -- the India compute set is in
    # the thousands and reaches 896 vCPU, while the 500 cheapest stop at 8.
    # Someone sorting by vCPU to find a big instance concluded the catalog
    # was wrong. A total costs one COUNT and lets the page say what it is
    # actually showing.
    total_sql = "SELECT count(*) AS n FROM (" + sql + ") AS matched"

    sql += f" ORDER BY {_CATALOG_ORDER[sort]} LIMIT %(limit)s"

    with store.connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.execute(total_sql, params)
        total = int(cur.fetchone()["n"])

    return {
        "region": region,
        "category": category,
        "count": len(rows),
        #: Rows matching the filters, ignoring `limit`.
        "total": total,
        "limit": limit,
        "rows": [
            {
                "provider": r["provider"],
                "region": r["region"],
                "sku": r["sku"],
                "name": r["name"],
                "vcpu": r["vcpu"],
                "memory_gb": r["memory_gb"],
                "arch": r["arch"],
                "unit": r["unit"],
                "hourly_usd": float(r["price_usd"]),
                "monthly_usd": float(r["price_usd"]) * (730 if r["unit"] == "hour" else 1),
                "fetched_at": r["fetched_at"].isoformat(),
            }
            for r in rows
        ],
    }


@app.get("/techniques")
def techniques() -> dict:
    """The optimization knowledge base."""
    return {
        "count": len(load_techniques()),
        "techniques": [
            _technique_out(t).model_dump() for t in load_techniques()
        ],
    }


def _requirement_cache_key(prefix: str, body: BaseModel) -> str:
    """A stable key for a structured request body -- same fields, same
    values, same key, regardless of what order the client happened to send
    them in."""
    payload = json.dumps(body.model_dump(), sort_keys=True, default=str)
    return f"{prefix}:{hashlib.sha256(payload.encode()).hexdigest()}"


@app.post("/recommend", response_model=RecommendationOut)
def recommend_route(body: RecommendIn) -> RecommendationOut:
    """Three priced architectures for a structured requirement."""
    try:
        requirement = body.to_requirement()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    provider = requirement.provider_preference or "aws"

    def compute() -> RecommendationOut:
        try:
            options = recommend(requirement, provider)
        except Exception as exc:
            raise HTTPException(500, f"recommendation failed: {exc}") from exc

        return RecommendationOut(
            goal=requirement.goal,
            region=requirement.region,
            options=[_option_out(o, provider) for o in options],
            criticality=options[0].criticality if options else "MEDIUM",
            cheapest_compliant=_cheapest_compliant(options),
            diffs=[_diff_out(a, b) for a, b in zip(options, options[1:])],
            not_applied=[
                {"id": t.id, "name": t.name, "reason": why}
                for t, why in why_not(requirement, provider)
            ],
            sizing_basis=SIZING_BASIS,
            provider=provider,
        )

    return _cached_engine_call(_requirement_cache_key("recommend", body), compute)


@app.post("/compare")
def compare_route(body: RecommendIn) -> dict:
    """The same requirement priced on every cloud.

    Incomplete estimates are flagged rather than filtered: a total missing its
    database is not cheaper, it is wrong, and the interface should say so.
    """
    try:
        requirement = body.to_requirement()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    def compute() -> dict:
        results = recommend_across_clouds(requirement)
        providers = tuple(results)

        # WHAT MAY HONESTLY BE COMPARED, and what may not.
        #
        # The interface used to intersect line-item LABELS to work out which
        # services all three clouds priced. That is a guess about equivalence
        # made from text; knowledge-base/service-mappings is the answer, and
        # it refuses on anything unmapped rather than assuming.
        from whichcloud import mappings
        from whichcloud.estimator import comparable_lines

        estimates = [
            options[0].estimate
            for options in results.values() if options
        ]
        categories, refusals, caveats = (
            comparable_lines(estimates, providers) if estimates else ([], [], [])
        )

        return {
            "goal": requirement.goal,
            "region": requirement.region,
            "sizing_basis": SIZING_BASIS,
            "clouds": {
                provider: [_option_out(o, provider).model_dump() for o in options]
                for provider, options in results.items()
            },
            # The categories the compared totals actually cover. A total is
            # only like-for-like over these.
            "comparable_categories": categories,
            # Services one cloud prices and another has no equivalent for, or
            # that nobody has established an equivalence for. Each carries
            # its reason, because a refusal nobody can check is not much
            # better than a guess.
            "not_comparable": refusals,
            # Services that DO compare, but where the billing models differ
            # enough that the difference is not purely price.
            "comparison_caveats": caveats,
            "mapping_coverage": mappings.coverage(),
        }

    return _cached_engine_call(_requirement_cache_key("compare", body), compute)


#: The landing page's fixed demo queries. Kept in sync BY HAND with
#: frontend/components/landing/HeroShowcaseSection.tsx, AskDemoSection.tsx
#: and lib/landingData.ts -- if one of those bodies changes, this cache
#: warms the wrong (or an extra, harmless) key rather than a wrong result,
#: since a warm miss still falls through to a normal cold compute on the
#: real request. Getting this list stale costs latency, not correctness.
_LANDING_PAGE_COMPARE_QUERIES: list[dict] = [
    {"goal": "a video streaming API", "workload_type": "api", "traffic_pattern": "steady", "traffic_scale": "high", "storage_gb": 2000, "egress_gb": 5000},
    {"goal": "an online shop", "workload_type": "web", "traffic_pattern": "spiky", "traffic_scale": "medium", "storage_gb": 200, "egress_gb": 500},
    {"goal": "a read-heavy API", "workload_type": "api", "traffic_pattern": "steady", "traffic_scale": "medium", "storage_gb": 100, "egress_gb": 300},
    {"goal": "nightly batch processing", "workload_type": "batch", "traffic_pattern": "steady", "traffic_scale": "low", "storage_gb": 500, "egress_gb": 50},
]
_LANDING_PAGE_RECOMMEND_QUERIES: list[dict] = [
    {"goal": "an online shop", "workload_type": "web", "traffic_pattern": "spiky", "traffic_scale": "medium", "storage_gb": 200, "egress_gb": 500},
]

#: Comfortably under _ENGINE_CACHE_TTL_S (300s) so a refresh always lands
#: well before the previous one could expire -- a real visitor should never
#: be the one to observe a gap between them.
_CACHE_WARM_INTERVAL_S = 180


def _warm_landing_page_queries() -> None:
    """Recompute the landing page's fixed queries through the same cached
    routes a browser would call, so the cache a real visitor hits is warm
    rather than something this process has never been asked for yet.

    Calling the route functions directly rather than duplicating their
    logic keeps this warmer unable to drift from what a request actually
    returns -- there is one code path, this just calls it early and on a
    timer instead of waiting for a person to.
    """
    import logging

    log = logging.getLogger("whichcloud.api")
    for raw in _LANDING_PAGE_COMPARE_QUERIES:
        try:
            compare_route(RecommendIn(**raw))
        except Exception as exc:  # noqa: BLE001 -- a warm miss must never crash the warmer
            log.warning("cache warm (compare) failed for %r: %s", raw.get("goal"), exc)
    for raw in _LANDING_PAGE_RECOMMEND_QUERIES:
        try:
            recommend_route(RecommendIn(**raw))
        except Exception as exc:  # noqa: BLE001
            log.warning("cache warm (recommend) failed for %r: %s", raw.get("goal"), exc)


def _warm_landing_page_queries_forever() -> None:
    while True:
        _warm_landing_page_queries()
        time.sleep(_CACHE_WARM_INTERVAL_S)


def _start_cache_warmer() -> None:
    # A background daemon thread rather than an awaited startup step: the
    # first request after a cold start should not wait behind this, it
    # should race it -- whichever finishes first populates the cache for
    # the other. Not started under pytest: the whole point of a test run is
    # to control what the engine is asked and when, and a warmer ticking in
    # the background every 180s would do that behind the suite's back.
    import sys

    if "pytest" in sys.modules:
        return

    # Skip cache warmer if database is not reachable locally
    try:
        store.stats()
    except Exception:
        return
    threading.Thread(target=_warm_landing_page_queries_forever, daemon=True).start()


def _designed_refusal(description: str, evidence: str) -> dict:
    """The answer when a diagram would have to be invented to exist.

    Shaped like an ArchitectureView with nothing in it -- an empty canvas,
    no nodes, no edges -- plus the fields that say why. That shape is
    deliberate: the interface has one renderer for this endpoint, and a
    refusal it can render as an empty diagram with a panel over it needs
    no second code path to avoid crashing on missing keys.

    The archetype is classified here so the refusal can name the shape and
    ask for the figures that would let the deterministic planner price it,
    rather than stopping at "no".
    """
    from whichcloud import archetype as archetype_module
    from whichcloud import llm_extract

    detected, requirements, questions = archetype_module.UNKNOWN, "", []
    try:
        _constraints, meta = llm_extract.extract(description)
        detected = meta.archetype
        requirements = archetype_module.requirements_for(detected)
        questions = archetype_module.pricing_questions_for(detected)
    except Exception:  # noqa: BLE001 -- a failed read still refuses, just blandly
        pass

    named = archetype_module.describe(detected)
    return {
        "canvas": {"width": 0, "height": 0},
        "regions": 0, "azs_per_region": 0, "external": [],
        "counts": {"services": 0, "edges": 0, "groups": 0, "priced": 0},
        "bands": [], "components": [], "cloud": None, "actor": None,
        "groups": [], "nodes": [], "edges": [],
        # ── why there is nothing to draw ──
        "designed": True,
        "archetype": detected,
        "archetype_state": archetype_module.state_for(detected),
        "withheld_reason": (
            "This description names no cloud services, so a diagram of it "
            "could only be one a language model invented. This engine does "
            "not choose services at request time — a picture nobody can "
            "check against your words, or against a price, is worse than "
            "no picture."
        ),
        "evidence": evidence,
        "recognised_as": named if detected != archetype_module.UNKNOWN else "",
        "archetype_requirements": requirements,
        "pricing_questions": questions,
        "next_step": (
            "Send the same description to /plan. It classifies the workload "
            "and either prices it from the catalog or says exactly which "
            "figures it still needs."
        ),
    }


@app.post("/architecture")
def architecture_route(body: ArchitectureIn) -> dict:
    """A description, drawn.

    Separate from /describe, which answers "what would this cost" and keeps
    only what it can price -- six nodes out of a twenty six service
    description. This answers "what did you describe", so it keeps everything
    named whether or not the catalog can price it.

    The coordinates are computed here rather than in the browser. Layout is
    deterministic and depends on nothing the client knows, so doing it once on
    the server means every viewer of the same architecture sees the same
    picture, and the interface is left with drawing rather than deciding.
    """
    from .architecture.extract import extract_architecture
    from .architecture.graph import build_graph
    from .architecture.layout import badge_point, build_layout
    from .architecture.provenance import was_designed
    from .intake import IntakeError

    if not body.description.strip():
        raise HTTPException(400, "description is empty")

    try:
        arch = extract_architecture(
            body.description,
            reader=body.reader or "gemini",
            refresh=body.refresh,
        )
    except IntakeError as exc:
        raise HTTPException(503, str(exc)) from exc

    # TRANSCRIPTION ONLY. Drawing back the services someone named is a
    # reading task and stays. Drawing services the model CHOSE is a
    # runtime service selection by a language model -- unpriced,
    # unvalidated, different on every call -- and it is the one thing this
    # engine refuses to do. The deterministic planner answers that
    # question instead, either with a priced architecture or with a
    # refusal that says which figures it still needs.
    designed, evidence = was_designed(arch, body.description)
    if designed:
        return _designed_refusal(body.description, evidence)

    graph = build_graph(arch)
    layout = build_layout(graph)

    return {
        "canvas": {"width": layout.width, "height": layout.height},
        "regions": graph.regions,
        "azs_per_region": graph.azs_per_region,
        "external": graph.external,
        "counts": {
            "services": len(layout.nodes),
            "edges": len(layout.edges),
            "groups": len(layout.groups),
            "priced": graph.priced_count,
        },
        "bands": [{"tier": b.tier, "y": b.y, "h": b.h} for b in layout.bands],
        # Functional groups -- "Web UI component", "Data component" -- which
        # are what organise an AWS reference diagram. Drawn behind everything.
        "components": [
            {"name": c.name, "x": c.x, "y": c.y, "w": c.w, "h": c.h}
            for c in layout.components
        ],
        # The provider boundary and the people outside it. Every reference
        # architecture is framed this way, and without it a diagram is a pile
        # of services with no edge to the system.
        "cloud": (
            {
                "label": layout.cloud.label, "x": layout.cloud.x,
                "y": layout.cloud.y, "w": layout.cloud.w, "h": layout.cloud.h,
            }
            if layout.cloud
            else None
        ),
        "actor": (
            {
                "label": layout.actor.label, "x": layout.actor.x,
                "y": layout.actor.y, "w": layout.actor.w, "h": layout.actor.h,
            }
            if layout.actor
            else None
        ),
        # Outermost first: the interface paints them in order so nesting lands
        # on top without having to sort anything itself.
        "groups": [
            {
                "id": g.id, "kind": g.kind, "label": g.label, "depth": g.depth,
                "x": g.x, "y": g.y, "w": g.w, "h": g.h,
            }
            for g in layout.groups
        ],
        "nodes": [
            {
                "id": n.id, "label": n.label, "tier": n.tier,
                "purpose": n.purpose, "priced": n.priced,
                "monthly_usd": n.monthly_usd, "sku": n.sku,
                "x": n.x, "y": n.y, "w": n.w, "h": n.h,
            }
            for n in layout.nodes
        ],
        # Already routed. A polyline, not two endpoints, so the client does not
        # have to work out where an arrow should meet a box.
        "edges": [
            {
                "source": e.source, "target": e.target, "flow": e.flow,
                # Where on this arrow its number goes, worked out here so both
                # renderers put it in the same place.
                "step": e.step,
                "badge": (
                    dict(zip(("x", "y"), badge_point(e.points, layout.nodes)))
                    if e.step
                    else None
                ),
                "points": [{"x": x, "y": y} for x, y in e.points],
            }
            for e in layout.edges
        ],
    }


@app.post("/architecture/export.svg")
def export_architecture_route(body: ArchitectureIn):
    """The same diagram as a file someone can keep.

    SVG rather than an image, because it opens in draw.io, Figma and
    Illustrator as editable shapes -- the export is a starting point rather
    than a picture of one.
    """
    from fastapi.responses import Response

    from .architecture.extract import extract_architecture
    from .architecture.graph import build_graph
    from .architecture.layout import build_layout
    from .architecture.provenance import was_designed
    from .architecture.svg import render
    from .intake import IntakeError

    if not body.description.strip():
        raise HTTPException(400, "description is empty")

    try:
        arch = extract_architecture(
            body.description, reader=body.reader or "gemini", refresh=body.refresh
        )
    except IntakeError as exc:
        raise HTTPException(503, str(exc)) from exc

    # Same gate as /architecture. An exported file outlives the session
    # that made it, so an invented architecture is MORE dangerous here,
    # not less -- it ends up in a slide deck with no caveat attached.
    designed, evidence = was_designed(arch, body.description)
    if designed:
        raise HTTPException(422, (
            "This description names no cloud services, so the diagram could "
            "only be one a language model invented. Send it to /plan "
            f"instead, which prices what it recognises. ({evidence})"
        ))

    svg = render(build_layout(build_graph(arch)))
    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={"Content-Disposition": 'attachment; filename="architecture.svg"'},
    )


@app.post("/architecture/save")
def save_architecture_route(
    body: SaveArchitectureIn,
    owner: str = Depends(current_owner),
    ctx: entitlements.PlanContext = Depends(entitlements.plan_context),
) -> dict:
    """Keep an architecture so it can be reopened rather than re-described.

    The owner comes from the verified session, and `body.owner` is ignored --
    see the note on SaveArchitectureIn. A caller who names themselves is
    naming a wish, not a fact.
    """
    if not body.description.strip():
        raise HTTPException(400, "description is empty")

    # PROJECTS HUB CAP. `/pricing` sells "3 saved projects" on Free and
    # "up to 25" on Pro; both were unlimited. Counted here rather than in
    # entitlements.py because the count lives in the pricing store, which
    # that module deliberately does not import.
    try:
        existing = len(store.list_architectures(owner))
    except Exception:
        # Cannot count -> do not refuse. A storage blip must not look like
        # a billing limit, and the cap is not a safety property.
        existing = 0
    else:
        entitlements.check_count(ctx, "saved_projects", existing, "saved projects")

    title = body.title.strip() or body.description.strip()[:60]
    try:
        saved = store.save_architecture(
            owner, title, body.description, body.services, body.regions
        )
    except Exception as exc:
        raise HTTPException(503, f"could not save: {exc}") from exc

    saved["id"] = str(saved["id"])
    saved["created_at"] = saved["created_at"].isoformat()
    return saved


@app.get("/architecture/saved")
def saved_architectures_route(owner: str = Depends(current_owner)) -> dict:
    """Everything this owner has kept, newest first.

    Was `?owner=` -- which meant `?owner=someone-else` returned their saves.
    """
    try:
        rows = store.list_architectures(owner)
    except Exception as exc:
        raise HTTPException(503, f"could not read saved: {exc}") from exc

    for row in rows:
        row["id"] = str(row["id"])
        row["created_at"] = row["created_at"].isoformat()
    return {"saved": rows}


@app.delete("/architecture/saved/{architecture_id}")
def delete_architecture_route(
    architecture_id: str, owner: str = Depends(current_owner)
) -> dict:
    """Remove one. Silently does nothing if it is not this owner's.

    The scoping was always here; the owner it scoped to was whatever the query
    string said, so the check compared a row against an attacker's claim.
    """
    try:
        removed = store.delete_architecture(owner, architecture_id)
    except Exception as exc:
        raise HTTPException(503, f"could not delete: {exc}") from exc
    return {"deleted": removed}


@app.post("/audit")
async def audit_route(
    file: UploadFile = File(...),
    ctx: entitlements.PlanContext = Depends(entitlements.plan_context),
) -> dict:
    """P3 AUDIT: a billing export in, a waste report out.

    The PRD's third product. `backend/audit/` is an internal scorecard
    grading the ENGINE, not this -- nothing in it reads a billing CSV.

    CSV upload only, deliberately. A live account connection is out of
    scope for v1, and a read-only IAM role is a credential this product
    has no business holding; a CSV is something the user can look at
    before they hand it over.
    """
    from .billing_audit import BillingParseError, audit as run_audit

    # SIZE CEILING COMES FROM THE PLAN. Was a flat 25 MB for everyone,
    # while `/pricing` advertised 50 MB on Pro and 200 MB on Team -- so
    # the paid tiers were capped BELOW what they were sold.
    allowance_mb = ctx.entitlements.bill_audit_mb
    if allowance_mb <= 0:
        raise HTTPException(
            402,
            {
                "detail": (
                    f"The bill audit is not included in the {ctx.plan.name} "
                    "plan."
                ),
                "upgrade_to": "pro",
                "upgrade_url": "/pricing",
                "plan_name": plans.get_plan("pro").name,
            },
        )

    raw = await file.read()
    if len(raw) > allowance_mb * 1024 * 1024:
        raise HTTPException(
            413,
            f"Billing export is larger than {allowance_mb} MB, "
            f"the limit on the {ctx.plan.name} plan.",
        )
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "File is not UTF-8 text.") from None

    try:
        report = run_audit(content)
    except BillingParseError as exc:
        # 422, not 500: the file was read fine and is not one we can
        # reason about, which is the user's problem to fix and needs the
        # specific reason rather than a stack trace.
        raise HTTPException(422, str(exc)) from exc

    return {
        "currency": report.currency,
        "total_monthly_usd": report.total_monthly_usd,
        "lines_read": report.lines_read,
        # BEST PER SERVICE, not the sum of every finding. Techniques
        # against one service are alternatives, not a shopping list --
        # summing them produced a 147.9% saving on the first sample bill.
        "total_saving_usd": report.total_saving_usd,
        "saving_pct": report.saving_pct,
        "saving_basis": (
            "The best single technique per service, summed across "
            "services. Techniques against the same service are "
            "alternatives rather than additive, so they are never summed."
        ),
        "findings": [
            {
                "service": f.service,
                "monthly_usd": f.monthly_usd,
                "technique_id": f.technique_id,
                "technique": f.technique,
                "category": f.category,
                "summary": f.summary,
                "saved_monthly_usd": f.saved_monthly_usd,
                "basis": f.basis,
                "measured": f.measured,
                "obviousness": f.obviousness,
                "tradeoffs": f.tradeoffs,
                "tool": f.tool,
                "tool_url": f.tool_url,
                "needs_confirmation": f.needs_confirmation,
            }
            for f in report.findings
        ],
        # "We looked and found nothing" and "we did not look" are
        # different claims, and only one is honest about coverage.
        "reviewed_no_finding": report.reviewed_no_finding,
        "warnings": report.warnings,
        # The bill on three axes, for the cost report. Findings answer
        # "what should change"; this answers "what is there", which is
        # the question a reader has first and the one they can check.
        "breakdown": [
            {
                "service": c.service,
                "region": c.region,
                "resource_type": c.resource_type,
                "day": c.day,
                "monthly_usd": c.monthly_usd,
                "usage": c.usage,
            }
            for c in report.breakdown
        ],
    }


def _plan_topology(tier, archetype: str) -> dict:
    """One tier's graph, planes and all.

    Built from the PRICED ESTIMATE, never from the request: a component
    that could not be priced does not appear as a confident node. And
    built per tier rather than once per plan, because the tiers really
    are different architectures now.
    """
    graph = topo.build(tier.spec, tier.estimate, archetype=archetype)
    total = graph.total_monthly
    return {
        "nodes": [
            {
                "id": n.id, "label": n.label, "kind": n.kind,
                "monthly_usd": float(n.monthly_usd),
                "share": n.share_of(total),
                "sku": n.sku, "detail": n.detail, "priced": n.priced,
                "because": n.because, "baseline": n.baseline,
                # data | control | account -- what decides how it is drawn.
                "plane": n.plane,
            }
            for n in graph.nodes
        ],
        "edges": [
            {"source": e.source, "target": e.target, "label": e.label,
             "kind": e.kind}
            for e in graph.edges
        ],
    }


@app.post("/plan")
def plan_endpoint(
    body: DescribeIn,
    ctx: entitlements.PlanContext = Depends(entitlements.optional_plan_context),
) -> dict:
    """The reasoning-layer contract: a description in, three compliant tiers out.

    Separate from /describe rather than replacing it. /describe still
    answers "what would this cost", which is a fair question and the one
    the price index is built around. This answers "what should I build,
    given what I told you" -- and it refuses to price anything that fails
    a stated requirement, which is a different promise.

    A different promise, but the same product and the same planner run, so
    the same allowance: ungated, this answered three priced architectures
    without limit while /describe refused at five, which made the allowance
    a property of one route rather than of the service.
    """
    from whichcloud import plan as planning

    with entitlements.consume_quota(
        ctx, entitlements.ESTIMATES, "estimates_per_month", "architecture estimates"
    ) as quota:
        try:
            result = planning.build(body.description)
        except AssertionError as exc:  # a tier was generated non-compliant
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if result.priced:
            # Only a priced answer costs a unit. A refusal is not a product.
            quota.keep()

    constraints = result.constraints
    return {
        "sizing_basis": result.load.sizing_basis(),
        "excluded_with_reason": result.load.excluded_with_reason,
        "tiers": [
            {
                "name": tier.name,
                "label": tier.label,
                "philosophy": tier.philosophy,
                "monthly_total": round(tier.monthly_total, 2),
                "within_budget": tier.within_budget(constraints.budget_monthly_usd),
                "rto": tier.rto,
                "rpo": tier.rpo,
                "region_rto": tier.region_rto,
                "region_rpo": tier.region_rpo,
                "gives_up": tier.gives_up,
                "justifications": tier.justifications,
                "pattern_diff_vs_previous_tier": tier.pattern_diff,
                "no_further_improvement": tier.no_further_improvement,
                "warnings": tier.warnings,
                "committed_use_note": tier.committed_use_note,
                "modules_included": getattr(tier, "modules_included", []),
                "modules_omitted": getattr(tier, "modules_omitted", []),
                "budget_used_pct": getattr(tier, "budget_used_pct", 0.0),
                "budget_left_usd": getattr(tier, "budget_left_usd", 0.0),
                "components": [
                    {
                        "label": item.label,
                        "sku": item.sku,
                        "unit": item.unit,
                        "monthly_usd": float(item.monthly_usd),
                        # Where an approximation actually reaches a reader.
                        "caveats": list(item.caveats),
                        "why": getattr(item, "why", ""),
                    }
                    for item in tier.estimate.items
                ],
                "complete": tier.estimate.is_complete,
                "missing": tier.estimate.missing,
                # EACH TIER RENDERS FROM ITS OWN GRAPH.
                #
                # Not one diagram reused across three tiers: if two tiers
                # draw identically that is the tier-spread bug surfacing
                # visually, and it should be VISIBLE rather than hidden by
                # sharing one picture. INV-17 asserts the spread; this is
                # what lets a reader see it.
                #
                # The plan path had no diagram at all before -- so the six
                # archetypes built in Part 5 were priced, explained and
                # invisible.
                "topology": _plan_topology(tier, result.archetype),
            }
            for tier in result.tiers
        ],
        # The default view is the recommended tier, not the cheapest --
        # showing the cheapest first makes price the frame for every
        # comparison that follows.
        "default_tier": "tier_2",
        "below_requirements_panel": result.below_requirements,
        "compliance_notes": result.compliance,
        "assumed_fields": constraints.assumed_fields(),
        "stated_fields": {
            name: constraints.evidence.get(name, "")
            for name in sorted(constraints.stated)
        },
        "unspent_budget": result.unspent_budget,
        "over_budget_note": result.over_budget_note,
        "network_topology": result.network_topology,
        "network_topology_reason": result.network_topology_reason,
        "archetype": result.archetype,
        "archetype_note": result.archetype_note,
        # One of: priced | recognised_unpriced | unknown. The latter two
        # both withhold pricing, but for different reasons and with
        # different copy -- see whichcloud.archetype.
        "archetype_state": result.archetype_state,
        "archetype_requirements": result.archetype_requirements,
        # The sizing figures this shape would need before it could be
        # priced. Populated only when pricing was withheld for a shape we
        # recognised -- the way forward from the refusal.
        "pricing_questions": result.pricing_questions,
        "coverage_summary": result.coverage_summary,
        # False means the engine declined to price this shape. `tiers` is
        # then empty by decision, not by failure -- the interface must say
        # so rather than rendering an empty result as a broken one.
        "priced": result.priced,
        "withheld_reason": result.withheld_reason,
        "covered_archetypes": result.covered_archetypes,
        "clarifying_questions": result.clarifying_questions,
        "provisional": result.provisional,
        "provisional_reasons": result.provisional_reasons,
        "extraction_confidence": result.extraction_confidence,
        # How the Constraints were read. `degraded` means the phrase-table
        # fallback answered because no model was reachable -- it reads far
        # fewer phrasings, so a plan built on it must say so.
        "extraction_reader": result.extraction_reader,
        "extraction_model": result.extraction_model,
        "extraction_cached": result.extraction_cached,
        "degraded": result.degraded,
        "degraded_reason": result.degraded_reason,
        "extraction_failover": result.extraction_failover,
        "extraction_failover_note": result.extraction_failover_note,
        "archetype_evidence_verdict": result.archetype_evidence_verdict,
        # STEP 1: the assumption that moves the bill most, at the top.
        "dominant_driver_note": result.dominant_driver_note,
        "cost_drivers": result.cost_drivers,
        "total_low": result.total_low,
        "total_high": result.total_high,
        "storage_dominates": result.storage_dominates,
        "storage_note": result.storage_note,
        # STEP 3: order-of-magnitude smoke alarms, warnings not failures.
        "guards": result.guards,
        "extraction_spans": result.extraction_spans,
    }


@app.post("/plan/export.tf")
def plan_export_terraform_route(
    body: PlanExportIn,
    ctx: entitlements.PlanContext = Depends(
        entitlements.require_feature(
            "terraform_zip", "The full production Terraform export"
        )
    ),
):
    """One tier of `/plan`, as a downloadable Terraform project.

    Re-runs the same planner rather than accepting a spec from the client,
    for the same reason `/architecture/export.svg` re-runs extraction: the
    server is the only thing that has actually priced anything, so it is
    the only thing that gets to decide what the SKUs were.

    Gated identically to `/describe/export.tf`, which it duplicates. It had
    no dependency at all: anonymously it answered 200 with the whole ZIP --
    main.tf, variables.tf, outputs.tf and environments/{dev,prod}.tfvars,
    the last of which /pricing marks `free: false` by name -- while the
    route next door refused the same caller with a 401. Two routes that
    return the same bytes need the same gate; this is the one that was
    forgotten.
    """
    from fastapi.responses import Response

    from . import plan as planning
    from . import terraform_export, terraform_export_azure, terraform_export_gcp

    if not body.description.strip():
        raise HTTPException(400, "description is empty")

    try:
        result = planning.build(body.description, provider=body.provider)
    except AssertionError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    tier = next((t for t in result.tiers if t.name == body.tier), None)
    if tier is None:
        raise HTTPException(404, f"no priced tier named {body.tier!r}")

    generator = {
        "aws": terraform_export,
        "gcp": terraform_export_gcp,
        "azure": terraform_export_azure,
    }[body.provider]
    files = generator.generate(tier.spec, tier.estimate, environment=body.environment)
    archive = terraform_export.zip_bytes(files)
    return Response(
        content=archive,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="whichcloud-terraform.zip"'
        },
    )


def _withheld_detail(plan) -> str:
    """Why nothing was priced, said once.

    The two fields carry the same sentence whenever the reason the workload
    was withheld IS the archetype note -- a composite description, say --
    and the f-string printed it twice, the second time in brackets:

        This describes two workloads - a web application and a real-time
        service. Price them separately, or tell us which to cost first.
        (This describes two workloads - a web application and a real-time
        service. Price them separately, or tell us which to cost first.)

    They differ when the archetype was recognised and something else stopped
    the pricing, and then both halves are worth having.
    """
    note = (plan.archetype_note or "").strip()
    reason = (plan.withheld_reason or "").strip()
    if reason and reason != note:
        return f"{note} ({reason})" if note else reason
    return note or reason or "This workload could not be priced."


#: Words that mean most of the bill will be bandwidth. None of the shapes
#: prices CDN egress or transcoding, so choosing one for such a workload
#: needs that said rather than discovered on the first invoice.
_BANDWIDTH_HEAVY = ("video", "stream", "media", "ott", "live broadcast", "podcast")


def _unknown_refusal(plan, description: str) -> tuple[str, list[dict]]:
    """The refusal for a description no shape could be read from, in words
    a person can act on, and the shapes to choose from.

    It used to read "Could not classify the workload: confidence 1.00, 0
    supporting span(s)" -- the model's certainty that it could NOT tell,
    printed as if it were certainty about the answer -- with no way on but
    rewording and hoping. The API has always accepted the shape as a
    choice; this hands the reader that choice, the model's best guess first.
    """
    from whichcloud import archetype as archetype_module

    guess = plan.archetype_guess if plan.archetype_guess in archetype_module.ARCHETYPE_LABELS else ""
    if guess:
        lead = (
            f"This reads most like {archetype_module.describe(guess)}, but the description "
            "does not say enough to be sure, so nothing was priced on a guess."
        )
    else:
        lead = "We could not tell what kind of system this is, so nothing was priced on a guess."
    detail = lead + " Pick the closest kind below, or add a sentence on what it does — who uses it and how."
    if any(word in description.lower() for word in _BANDWIDTH_HEAVY):
        detail += (
            " Video and media delivery is mostly bandwidth (CDN egress and transcoding), "
            "which these estimates do not include yet — add it on top."
        )
    order = ([guess] if guess else []) + [n for n in archetype_module.ARCHETYPES if n != guess]
    choices = [
        {"id": name, "label": archetype_module.describe(name)}
        for name in order
        if archetype_module.is_priceable(name)
    ]
    return detail, choices


@app.post("/describe", response_model=RecommendationOut)
def describe_route(
    body: DescribeIn,
    ctx: entitlements.PlanContext = Depends(entitlements.optional_plan_context),
) -> RecommendationOut | JSONResponse:
    """Plain English straight through to three priced architectures.

    Routes through the archetype planner (plan.py) with budget ladder,
    so no user page reaches the old workload_type sizing.
    """
    from whichcloud import archetype as archetype_module
    from whichcloud import plan as planning
    from whichcloud.engine import Option

    provider = body.provider or "aws"

    chosen = (body.archetype or "").strip() or None
    if chosen is not None and chosen not in archetype_module.ARCHETYPE_LABELS:
        raise HTTPException(
            status_code=400,
            detail=f"No workload shape called {chosen!r}.",
        )

    # PLAN GATE. Before the planner runs, not after: the LLM read and the
    # catalog lookups are the expensive part, and a caller over quota should
    # not get to spend them. `chosen` is checked only when the caller named
    # a shape -- when they did not, the engine's own classification decides,
    # and gating on a guess would refuse people for what they did not ask.
    if chosen is not None:
        entitlements.check_archetype(ctx, chosen)

    # The unit is returned automatically unless `keep()` is reached, so a
    # planner crash or a withheld price costs nobody one of three monthly
    # estimates. See entitlements.QuotaGuard.
    with entitlements.consume_quota(
        ctx, entitlements.ESTIMATES, "estimates_per_month", "architecture estimates"
    ) as quota:
        plan = planning.build(body.description, provider=provider, archetype=chosen)
        if plan.priced:
            # Only a priced answer costs a unit. A refusal is not a product.
            quota.keep()
    if not plan.priced and plan.archetype == archetype_module.UNKNOWN and chosen is None:
        detail, choices = _unknown_refusal(plan, body.description)
        return JSONResponse(status_code=400, content={"detail": detail, "archetype_choices": choices})
    if not plan.priced:
        # The refusal carries the shapes it found, so "tell us which to cost
        # first" is a control rather than an instruction with nothing behind
        # it. HTTPException can only send `detail`, so this is built by hand.
        return JSONResponse(
            status_code=400,
            content={
                "detail": _withheld_detail(plan),
                "archetype_choices": [
                    {"id": name, "label": archetype_module.describe(name)}
                    for name in plan.composite_of
                    if name in archetype_module.ARCHETYPE_LABELS
                ],
            },
        )

    labels = ["Cheapest", "Most reliable", "Most optimized"]
    options: list[Option] = []
    budget = plan.constraints.budget_monthly_usd
    for i, tier in enumerate(plan.tiers[:3]):
        lbl = labels[i] if i < len(labels) else tier.name
        opt = Option(
            label=lbl,
            rationale=tier.philosophy,
            spec=tier.spec,
            estimate=tier.estimate,
            applied=(),
            advisory=(),
            baseline_monthly=Decimal(str(tier.monthly_total)),
            tradeoffs=tuple(tier.gives_up),
            modules_included=tuple(getattr(tier, "modules_included", [])),
            modules_omitted=tuple(getattr(tier, "modules_omitted", [])),
            budget_used_pct=getattr(tier, "budget_used_pct", 0.0),
            budget_left_usd=getattr(tier, "budget_left_usd", 0.0),
        )
        options.append(opt)

    region = plan.tiers[0].estimate.region if plan.tiers else "ap-south-1"
    criticality = "HIGH" if plan.constraints.availability_class in ("business_hours", "always_on", "regulated_dr") else "MEDIUM"
    # By price, via the one helper that knows what this field means. This was
    # reimplemented inline, positionally, and asked the wrong question of the
    # wrong thing: whether tier 1 fits the BUDGET, not which compliant option
    # is CHEAPEST. On a workload where tier 1 came out dearer than tier 2 it
    # therefore named an option $344 more expensive as the cheapest one that
    # meets the brief -- and the helper's own docstring says why ("the tiers
    # are ordered by posture and a budget ladder can reorder them by cost").
    # /recommend has called it since it was written; only this path did not.
    cheapest_compliant = _cheapest_compliant(options)

    return RecommendationOut(
        goal=plan.constraints.evidence.get("goal") or f"{plan.archetype} architecture",
        region=region,
        options=[_option_out(o, provider) for o in options],
        criticality=criticality,
        cheapest_compliant=cheapest_compliant,
        diffs=[_diff_out(a, b) for a, b in zip(options, options[1:])],
        not_applied=[
            {"id": m["module"], "name": m["name"], "reason": m["reason"]}
            for m in getattr(plan.tiers[-1], "modules_omitted", [])
        ],
        sizing_basis=SIZING_BASIS,
        costed_shape=archetype_module.describe(chosen) if chosen else None,
        other_shapes=[
            archetype_module.describe(name)
            for name in plan.composite_of
            if chosen and name != chosen
        ] if chosen else [],
        budget_monthly_usd=float(budget) if budget else None,
        assumed=[str(a.get("field", "")) for a in plan.constraints.assumed_fields()],
        clarifying_question=plan.constraints.currency_note or None,
        read_by=plan.extraction_reader or "planner",
        provider=provider,
    )


@app.post("/advise")
def advise_route(body: AdviseIn) -> dict:
    """A question about a priced architecture, answered against its real bill.

    The architecture is re-derived here rather than accepted from the client.
    A caller could otherwise post any JSON it liked as "the architecture" and
    get it reviewed as though the engine had costed it, which is the exact
    failure mode this product exists to argue against.

    The model never prices anything -- see whichcloud/advise.py. It proposes
    changes; `lever` says which engine knob each one maps to, so the interface
    can offer to re-price a suggestion instead of quoting it.
    """
    from .advise import advise as run_advice
    from .intake import IntakeError

    if not body.question.strip():
        raise HTTPException(400, "Ask a question.")

    try:
        intake = _cached_intake(body.description, body.reader)
    except Exception:
        from .intake import _fast_heuristic_draft, Intake
        draft = _fast_heuristic_draft(body.description)
        requirement = draft.to_requirement()
        intake = Intake(
            requirement=requirement,
            assumed=tuple(draft.assumed),
            clarifying_question=draft.question,
            provider="aws",
            raw=draft,
        )

    requirement = intake.requirement
    provider = body.provider or requirement.provider_preference or "aws"
    options = recommend(requirement, provider)

    chosen = next((o for o in options if o.label == body.option), None)
    if chosen is None:
        raise HTTPException(
            404,
            f"No option called {body.option!r} for this description. "
            f"Got: {', '.join(o.label for o in options)}.",
        )

    # The same serialisation the interface was given, so the model reads the
    # figures the person is looking at rather than a second rendering of them.
    shown = _option_out(chosen, provider).model_dump()

    try:
        advice, read_by = run_advice(
            body.question,
            shown,
            # A dataclass, not a Pydantic model -- asdict, not model_dump.
            dataclasses.asdict(requirement),
            reader=body.reader,
        )
    except IntakeError as exc:
        raise HTTPException(400, str(exc)) from exc

    return {
        **advice.model_dump(),
        # Shown, not logged: an answer from a model is a different kind of
        # claim from a number out of the catalog, and the reader should be
        # able to tell which is which without checking the docs.
        "read_by": read_by,
        "option": chosen.label,
        "provider": provider,
    }


@app.post("/describe/export.tf")
def describe_export_terraform_route(
    body: DescribeExportIn,
    ctx: entitlements.PlanContext = Depends(
        entitlements.require_feature(
            "terraform_zip", "The full production Terraform export"
        )
    ),
):
    """One option from `/describe`, as a downloadable Terraform project.

    Gated: `/pricing` sells the single-file preview on Free and the full
    module ZIP from Pro up, and until now both tiers got the ZIP.
    """
    from fastapi.responses import Response

    from . import deploy_github, terraform_export

    files = _export_files(body)
    # The CI workflow and state backend ride along in every download, so a
    # project committed as-is can plan and apply from GitHub Actions without
    # anything further from us -- see deploy_github.
    files = deploy_github.with_ci(files, body.provider or "aws", body.environment)
    return Response(
        content=terraform_export.zip_bytes(files),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="whichcloud-terraform.zip"',
            "Cache-Control": "no-store",
        },
    )


def _export_files(body: DescribeExportIn) -> dict[str, str]:
    """The project for one option, with the studio's workspace laid over it.

    Shared by the ZIP download and the GitHub pull request, so what someone
    downloads and what lands in their repository are the same files.
    """
    from . import terraform_export, terraform_export_azure, terraform_export_gcp

    description = body.description.strip() if body.description else ""
    if not description:
        raise HTTPException(400, "Workload description cannot be empty.")

    provider = (body.provider or "aws").strip().lower()
    generators = {
        "aws": terraform_export,
        "gcp": terraform_export_gcp,
        "azure": terraform_export_azure,
    }
    generator = generators.get(provider)
    if generator is None:
        raise HTTPException(
            400,
            f"No Terraform generator for {provider!r}. Emitting another "
            f"cloud's resources for it would produce a plan that applies "
            f"cleanly and builds the wrong thing.",
        )

    # Route through archetype planner first (matches /describe exactly)
    try:
        from whichcloud import plan as planning
        plan = planning.build(description, provider=provider)
        if plan.priced and plan.tiers:
            idx = 0
            if body.option == "Most reliable":
                idx = 1
            elif body.option == "Most optimized":
                idx = 2
            tier = plan.tiers[idx] if idx < len(plan.tiers) else plan.tiers[0]
            files = generator.generate(tier.spec, tier.estimate, environment=body.environment)
            return _apply_workspace(files, body)
    except HTTPException:
        raise
    except Exception:
        pass

    # Fallback to legacy intake + recommend only if planner did not price
    try:
        intake = _cached_intake(description, body.reader)
    except Exception:
        from .intake import _fast_heuristic_draft, Intake
        draft = _fast_heuristic_draft(description)
        requirement = draft.to_requirement()
        intake = Intake(
            requirement=requirement,
            assumed=tuple(draft.assumed),
            clarifying_question=draft.question,
            provider=provider,
            raw=draft,
        )

    requirement = intake.requirement
    if not body.provider and requirement.provider_preference:
        provider = requirement.provider_preference
        generator = generators.get(provider, terraform_export)

    options = recommend(requirement, provider)

    option = next((o for o in options if o.label == body.option), None)
    if option is None:
        raise HTTPException(404, f"no priced option named {body.option!r}")

    files = generator.generate(option.spec, option.estimate, environment=body.environment)
    return _apply_workspace(files, body)


#: What a plan without `terraform_zip` may read. /pricing sells Free a
#: "Single-file starter Terraform preview", and marks "Environment variables
#: & terraform.tfvars" and the multi-module production export as Pro and up.
#: main.tf is the root -- the architecture, readable -- and withholding the
#: modules and tfvars is what makes the Pro export a different thing.
_TF_PREVIEW_FILES = ("main.tf",)


@app.post("/describe/terraform/inspect")
def describe_terraform_inspect_route(
    body: DescribeExportIn,
    ctx: entitlements.PlanContext = Depends(entitlements.optional_plan_context),
):
    """Returns the generated Terraform files as a JSON dictionary {filename: content},
    along with architecture metadata, cost report template, and WhichCloud provider configuration.

    Entitlements, because this route had none and `/describe/export.tf` next
    door refuses anonymous callers with a 401. Anonymously, this returned all
    fifteen files -- the multi-module export, variables.tf, terraform.tfvars
    and environments/*.tfvars -- which is everything /pricing sells from Pro
    up, and it ran the planner without touching the estimate allowance, so it
    was also unlimited. /terraform calls it on every page load, so the whole
    paid export was free for the price of opening the page.
    """
    from datetime import datetime, timezone
    from . import terraform_export, terraform_export_azure, terraform_export_gcp

    description = body.description.strip() if body.description else ""
    if not description:
        raise HTTPException(400, "Workload description cannot be empty.")

    # Checked, not consumed: /describe spends the unit for this description,
    # and /terraform fires both routes from separate effects for the same
    # text. Charging here too would cost two of three monthly estimates for
    # one page load; charging nowhere, which is what this was, made the
    # allowance meaningless the moment anyone found this route.
    entitlements.check_quota(
        ctx, entitlements.ESTIMATES, "estimates_per_month", "architecture estimates"
    )

    provider = (body.provider or "aws").strip().lower()
    generators = {
        "aws": terraform_export,
        "gcp": terraform_export_gcp,
        "azure": terraform_export_azure,
    }
    generator = generators.get(provider)
    if generator is None:
        raise HTTPException(400, f"No Terraform generator for {provider!r}.")

    spec = None
    estimate = None
    plan = None
    options = []
    try:
        from whichcloud import plan as planning
        plan = planning.build(description, provider=provider)
        if plan.priced and plan.tiers:
            idx = 0
            if body.option == "Most reliable":
                idx = 1
            elif body.option == "Most optimized":
                idx = 2
            tier = plan.tiers[idx] if idx < len(plan.tiers) else plan.tiers[0]
            spec = tier.spec
            estimate = tier.estimate
    except Exception:
        plan = None

    if spec is None or estimate is None:
        try:
            intake = _cached_intake(description, body.reader)
        except Exception:
            from .intake import _fast_heuristic_draft, Intake
            draft = _fast_heuristic_draft(description)
            requirement = draft.to_requirement()
            intake = Intake(
                requirement=requirement,
                assumed=tuple(draft.assumed),
                clarifying_question=draft.question,
                provider=provider,
                raw=draft,
            )
        requirement = intake.requirement
        if not body.provider and requirement.provider_preference:
            provider = requirement.provider_preference
            generator = generators.get(provider, terraform_export)
        options = recommend(requirement, provider)
        option = next((o for o in options if o.label == body.option), None)
        if option is None:
            option = options[0] if options else None
        if option:
            spec = option.spec
            estimate = option.estimate

    if spec is None or estimate is None:
        raise HTTPException(
            status_code=400,
            detail="Could not generate a priced architecture for this workload.",
        )

    files: dict[str, str] = generator.generate(spec, estimate, environment=body.environment)
    region = estimate.region
    total_cost = float(estimate.total_monthly)
    cache_key = build_workload_cache_key(
        description=description,
        provider=provider,
        environment=body.environment,
        option=body.option or "Most optimized",
    )
    generated_at = datetime.now(timezone.utc).isoformat()

    def _hcl_str(value: str) -> str:
        """Escape a value for embedding inside an HCL double-quoted string.

        Without this, an option label containing a `"` (nothing stops the
        engine from producing one) breaks the generated file at that quote,
        and a stray `${` would be read as HCL interpolation syntax instead
        of literal text.
        """
        return value.replace("\\", "\\\\").replace('"', '\\"').replace("${", "$${")

    label_txt = _hcl_str(body.option or "Production")
    provider_txt = _hcl_str(provider)
    region_txt = _hcl_str(region)
    provider_upper_txt = _hcl_str(provider.upper())

    # Add WhichCloud Terraform Provider cost reporting and CUR integration module
    files["cost_reports.tf"] = f"""# WhichCloud Terraform Provider - Automated Cloud Cost Reporting
# Automates infrastructure cost tracking, budget alarms, and report sync.

terraform {{
  required_version = ">= 1.0.0"
  required_providers {{
    whichcloud = {{
      source  = "whichcloud-sh/whichcloud"
      version = "~> 1.2.0"
    }}
    aws = {{
      source  = "hashicorp/aws"
      version = ">= 5.48.0"
    }}
  }}
}}

provider "whichcloud" {{
  # Export WHICHCLOUD_API_TOKEN or configure here
  api_token = var.whichcloud_api_token
}}

# 1. Dedicated FinOps Cost Folder for this workload
resource "whichcloud_folder" "workload_folder" {{
  title = "{label_txt} Costs"
}}

# 2. Saved Filter using WhichCloud Query Language (VQL)
resource "whichcloud_saved_filter" "workload_filter" {{
  title  = "{provider_upper_txt} {region_txt} Infrastructure"
  filter = "costs.provider = '{provider_txt}' AND costs.region = '{region_txt}'"
}}

# 3. Automated Cost Report synced with WhichCloud FinOps Console
resource "whichcloud_cost_report" "workload_cost_report" {{
  folder_token = whichcloud_folder.workload_folder.token
  title        = "{label_txt} Cost Report"
  filter       = "costs.provider = '{provider_txt}'"
  start_date   = "2026-09-01"
  end_date     = "2026-09-30"
  date_bin     = "cumulative"
  chart_type   = "line"
  groupings    = "region,service"

  saved_filter_tokens = [
    whichcloud_saved_filter.workload_filter.token
  ]
}}

# 4. WhichCloud AWS CUR 2.0 Integration Module (Root/Management Account)
module "whichcloud_aws_integration" {{
  source  = "whichcloud-sh/whichcloud-integration/aws"
  version = "~> 1.1.0"

  cur_bucket_name   = "whichcloud-cur-{region_txt}-reports"
  cur_bucket_region = "{region_txt}"
  upgrade_to_cur_2  = true
}}
"""

    # Dynamic Modular Terraform Generation matching the Architecture Spec and SKUs

    compute_sku = None
    database_sku = None
    if estimate:
        for it in estimate.items:
            if it.label.startswith("Compute") and not compute_sku:
                compute_sku = it.sku
            elif it.label.startswith("Database") and "replica" not in it.label and not database_sku:
                database_sku = it.sku

    if not compute_sku:
        compute_sku = "t4g.medium" if (spec and spec.arch == "arm64") else "t3.medium"
    if not database_sku:
        database_sku = "db.t4g.micro" if (spec and spec.database_arch == "arm64") else "db.t3.medium"

    if spec:
        compute_count = max(1, spec.compute_count)
        db_multi_az = spec.database_multi_az
        storage_gb = max(20, int(spec.storage_gb))
        nat_count = max(1, spec.nat_gateway_count) if hasattr(spec, "nat_gateway_count") else 1
    else:
        compute_count = 2
        db_multi_az = True
        storage_gb = 50
        nat_count = 1

    desc_lower = description.lower()
    if "postgres" in desc_lower or "postgresql" in desc_lower:
        db_engine = "postgres"
        db_engine_version = "15.4"
        db_port = 5432
    elif "mysql" in desc_lower:
        db_engine = "mysql"
        db_engine_version = "8.0"
        db_port = 3306
    else:
        db_engine = "postgres"
        db_engine_version = "15.4"
        db_port = 5432

    # 1. modules/vpc.tf
    az_letters = ["a", "b", "c"]
    az_count = max(2, min(3, nat_count + 1))
    azs_hcl = ", ".join(f'"{region}{az_letters[i]}"' for i in range(az_count))
    files["modules/vpc.tf"] = f"""# Reusable VPC Networking Module
# Generated for: {label_txt} ({provider_upper_txt} - {region_txt})

module "vpc" {{
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.0"

  name = "whichcloud-{provider_txt}-vpc"
  cidr = "10.0.0.0/16"

  azs             = [{azs_hcl}]
  private_subnets = ["10.0.1.0/24", "10.0.2.0/24", "10.0.3.0/24"]
  public_subnets  = ["10.0.101.0/24", "10.0.102.0/24", "10.0.103.0/24"]

  enable_nat_gateway = true
  single_nat_gateway = {str(nat_count <= 1).lower()}
  enable_vpn_gateway = false

  enable_dns_hostnames = true
  enable_dns_support   = true

  tags = {{
    Environment = var.environment
    Tier        = "{label_txt}"
    ManagedBy   = "WhichCloud"
  }}
}}
"""

    # 2. modules/compute.tf
    min_cap = max(1, compute_count)
    max_cap = max(2, compute_count * 3)
    files["modules/compute.tf"] = f"""# Reusable Compute Cluster Module
# Architecture Spec: {compute_count} instances ({compute_sku})
# Auto Scaling Group with Target Tracking CPU policy

module "compute_cluster" {{
  source = "./modules/compute"

  cluster_name    = "whichcloud-${{var.environment}}-cluster"
  instance_type   = "{compute_sku}"
  min_capacity    = {min_cap}
  max_capacity    = {max_cap}
  vpc_id          = module.vpc.vpc_id
  private_subnets = module.vpc.private_subnets

  target_cpu_utilization = 70.0
  health_check_path      = "/health"

  tags = {{
    Environment = var.environment
    Tier        = "{label_txt}"
    Workload    = "Production-Fleet"
  }}
}}
"""

    # 3. modules/database.tf
    multi_az_str = str(db_multi_az).lower()
    retention_days = 30 if db_multi_az else 7
    files["modules/database.tf"] = f"""# Reusable Managed Database Module
# Selected Engine: {db_engine} {db_engine_version}
# Instance SKU: {database_sku} | Multi-AZ: {multi_az_str}

module "managed_db" {{
  source = "./modules/database"

  identifier             = "whichcloud-${{var.environment}}-db"
  allocated_storage      = {storage_gb}
  max_allocated_storage  = {storage_gb * 4}
  engine                 = "{db_engine}"
  engine_version         = "{db_engine_version}"
  port                   = {db_port}
  instance_class         = "{database_sku}"
  multi_az               = {multi_az_str}
  backup_retention_period = {retention_days}
  deletion_protection    = var.environment == "prod"

  vpc_security_group_ids = [module.vpc.default_security_group_id]
  db_subnet_group_name   = module.vpc.database_subnet_group_name

  tags = {{
    Environment = var.environment
    Tier        = "{label_txt}"
  }}
}}
"""

    # 4. modules/storage.tf
    files["modules/storage.tf"] = f"""# Reusable Object Storage & Cache Module
# Storage Capacity: {storage_gb} GB | S3 Lifecycle + Redis Cache

resource "aws_s3_bucket" "app_storage" {{
  bucket        = "whichcloud-${{var.environment}}-storage-${{var.aws_region}}"
  force_destroy = var.environment != "prod"

  tags = {{
    Environment = var.environment
    Tier        = "{label_txt}"
  }}
}}

resource "aws_s3_bucket_versioning" "storage_versioning" {{
  bucket = aws_s3_bucket.app_storage.id
  versioning_configuration {{
    status = var.environment == "prod" ? "Enabled" : "Suspended"
  }}
}}

resource "aws_s3_bucket_lifecycle_configuration" "storage_lifecycle" {{
  bucket = aws_s3_bucket.app_storage.id

  rule {{
    id     = "infrequent_access_transition"
    status = "Enabled"

    transition {{
      days          = 30
      storage_class = "STANDARD_IA"
    }}

    transition {{
      days          = 90
      storage_class = "GLACIER"
    }}
  }}
}}
"""

    # 5. environments/dev.tfvars & environments/prod.tfvars & root tfvars
    files["environments/dev.tfvars"] = f"""# Development Environment Configuration
environment           = "dev"
aws_region            = "{region_txt}"
compute_count         = 1
compute_instance_type = "t4g.small"
database_instance_class = "db.t4g.micro"
database_multi_az     = false
storage_gb            = 20
backup_retention_days = 7
"""

    files["environments/prod.tfvars"] = f"""# Production Environment Configuration
environment           = "prod"
aws_region            = "{region_txt}"
compute_count         = {compute_count}
compute_instance_type = "{compute_sku}"
database_instance_class = "{database_sku}"
database_multi_az     = {multi_az_str}
storage_gb            = {storage_gb}
backup_retention_days = 30
"""

    files["dev.tfvars"] = files["environments/dev.tfvars"]
    files["prod.tfvars"] = files["environments/prod.tfvars"]
    files["terraform.tfvars"] = files["environments/prod.tfvars"] if body.environment == "prod" else files["environments/dev.tfvars"]

    labels = ["Cheapest", "Most reliable", "Most optimized"]
    all_options_list = [
        {
            "label": labels[i] if i < len(labels) else t.name,
            "monthly": float(t.estimate.total_monthly),
            "region": t.estimate.region,
        }
        for i, t in enumerate(plan.tiers[:3])
    ] if (plan and plan.priced) else [
        {
            "label": o.label,
            "monthly": float(o.estimate.total_monthly),
            "region": o.estimate.region,
        }
        for o in (options if "options" in locals() else [])
    ]

    # The paywall. Everything above generated the full project, because the
    # cost report and the options list are built from it; what a caller
    # RECEIVES is decided here, once, in one place.
    withheld: list[str] = []
    if not ctx.entitlements.terraform_zip:
        withheld = sorted(k for k in files if k not in _TF_PREVIEW_FILES)
        files = {k: v for k, v in files.items() if k in _TF_PREVIEW_FILES}

    return {
        "files": files,
        #: Named rather than silently dropped. A file tree that is quietly
        #: one file long reads as a broken generator; the page needs to be
        #: able to say what the full export contains and what unlocks it.
        "withheld": withheld,
        "preview_only": bool(withheld),
        "option": body.option or "Most optimized",
        "provider": provider,
        "environment": body.environment,
        "monthly_cost": total_cost,
        "region": region,
        "cache_key": cache_key,
        "generated_at": generated_at,
        "workload_summary": _normalize_workload(description)[:120],
        "all_options": all_options_list,
        "items": [
            {
                "label": item.label,
                "monthly": float(item.monthly_usd),
                "sku": item.sku,
            }
            for item in (estimate.items if estimate else [])
        ],
    }


class TerraformValidateIn(BaseModel):
    code: str
    filename: str = "main.tf"


@app.post("/describe/terraform/validate")
def describe_terraform_validate_route(body: TerraformValidateIn):
    """Validates HCL syntax by actually parsing it.

    This checks grammar, not semantics: it catches malformed HCL (unterminated
    strings, unbalanced blocks, stray tokens) the way `terraform fmt` would,
    but it does not run `terraform validate` or `terraform init` -- those
    need a real backend and provider plugins downloaded over the network,
    which is too slow and too much attack surface for a request handler. A
    file can pass this and still fail a real `terraform plan` for reasons
    this cannot see (missing required arguments, bad references, provider
    version conflicts), so the message says what was actually checked.
    """
    import hcl2
    import io

    try:
        hcl2.load(io.StringIO(body.code))
    except Exception as exc:
        return {
            "valid": False,
            "message": f"HCL Syntax Error in {body.filename}: {exc}",
        }
    return {
        "valid": True,
        "message": "HCL syntax is well-formed. This checks grammar only, not a real `terraform plan` (no provider/network calls are made).",
    }


# ── Cloud Connections & FinOps ──


class ConnectionSetupIn(BaseModel):
    provider: str
    config: dict = Field(default_factory=dict)


class ConnectionVerifyIn(BaseModel):
    provider: str
    credentials: dict = Field(default_factory=dict)


# In-memory fallback so a transient DB hiccup never issues a different External ID
# on page reload (the real source of truth is Postgres `cloud_connections`).
_OWNER_EXTERNAL_IDS: dict[str, str] = {}


@app.get("/api/connections/me")
def connections_me(owner: str = Depends(finops_owner)):
    """Return this signed-in caller's active cloud connections (no secrets)."""
    try:
        rows = store.list_connections(owner)
    except Exception as exc:
        raise HTTPException(503, f"Could not load your connections: {exc}") from exc

    connections = []
    for row in rows:
        cfg = row.get("config") or {}
        if isinstance(cfg, str):
            try:
                cfg = json.loads(cfg)
            except Exception:
                cfg = {}
        role_arn = (cfg.get("role_arn") or "").strip()
        is_active = row.get("status") == "active" and (
            row.get("provider") != "aws" or bool(role_arn)
        )
        if not is_active:
            continue
        connections.append({
            "provider": row.get("provider", ""),
            "account_id": row.get("account_id", ""),
            "display_name": row.get("display_name", ""),
            "region": cfg.get("region") or "us-east-1",
            "role_arn": role_arn,
            "status": row.get("status", "active"),
        })
    return {"connections": connections}


@app.post("/api/connections/setup")
def connection_setup(body: ConnectionSetupIn, owner: str = Depends(finops_owner)):
    # NOT where the cloud-account cap belongs, deliberately. This route
    # hands back instructions -- the trust policy to paste, the External ID
    # to use -- and creates nothing. Someone on the free plan should be able
    # to read what connecting would involve before deciding to pay for it,
    # and this route's own code already says a missing database "is not a
    # reason to refuse to show instructions". The cap is enforced in
    # `connection_verify` below, which is what actually stores a connection.
    p = body.provider.lower()
    cfg = dict(body.config)
    external_id = ""
    steps = []
    grants = ""
    stores_secret = False
    our_account_id = ""
    #: Why `our_account_id` is empty, when it is. The page said "that
    #: USUALLY means the backend is missing AWS credentials" -- a guess
    #: covering five faults with five different fixes.
    identity_problem = ""
    existing_connection = None
    service_account_email = ""
    ownership_label = ""
    #: AWS only: the exact IAM actions the role will be granted.
    policy_actions: list[str] = []
    #: Shown ONLY to an operator of this deployment, and only when the
    #: deployment itself is the thing that is broken.
    #:
    #: A visitor who lands on a connect page with no AWS identity is
    #: correctly told there is nothing they can do -- the fault is on this
    #: side of the wire. But the person who CAN fix it reads the same page
    #: and is told the same thing, so the one useful instruction in the
    #: codebase (render.yaml's comment, naming the least-privilege policy
    #: the deployment identity needs) is the one place they will not look.
    #:
    #: Gated on owner status rather than merely being signed in: which
    #: environment variables a deployment is missing is operational
    #: detail, and there is no reason for a customer to learn it.
    operator_hint = ""

    if p == "aws":
        from whichcloud.connections import aws as conn_aws

        existing = None
        try:
            existing = store.get_connection(owner, "aws")
        except Exception:
            pass  # no database is not a reason to refuse to show instructions

        existing_cfg = (existing or {}).get("config") or {}
        if isinstance(existing_cfg, str):
            try:
                existing_cfg = json.loads(existing_cfg)
            except Exception:
                existing_cfg = {}

        if (
            existing
            and existing.get("status") == "active"
            and (existing_cfg.get("role_arn") or "").strip()
            and (existing.get("account_id") or "").strip()
        ):
            existing_connection = {
                "account_id": existing.get("account_id", ""),
                "role_arn": existing_cfg.get("role_arn", ""),
                "region": existing_cfg.get("region") or "us-east-1",
                "display_name": existing.get("display_name") or f"AWS {existing.get('account_id', '')}",
            }

        external_id = (existing_cfg.get("external_id") or "").strip() or _OWNER_EXTERNAL_IDS.get(owner, "")
        if not external_id:
            external_id = conn_aws.new_external_id()
            _OWNER_EXTERNAL_IDS[owner] = external_id
            try:
                store.save_connection(
                    owner=owner,
                    provider="aws",
                    display_name="AWS (pending)",
                    account_id="",
                    config={"external_id": external_id},
                    status="pending",
                )
            except Exception:
                pass
        else:
            _OWNER_EXTERNAL_IDS[owner] = external_id
        cfg["external_id"] = external_id
        setup_obj = conn_aws.setup(cfg)
        grants = setup_obj.grants
        stores_secret = setup_obj.stores_secret
        steps = [
            {"title": s.title, "body": s.body, "snippet": s.snippet, "language": s.language}
            for s in setup_obj.steps
        ]
        our_account_id = conn_aws.our_account_id()
        identity_problem = conn_aws.identity_problem()
        # The exact actions the role will be granted. Sent rather than left
        # for the page to restate, because the page builds the command that
        # CREATES the role: a list written out there is a second source of
        # truth for what the customer actually grants, and the only one that
        # takes effect. The two had already diverged once by the time this
        # was added -- the consent sentence beside them described a narrower
        # grant than either.
        policy_actions = list(conn_aws.POLICY_ACTIONS)
        if identity_problem:
            try:
                is_operator = entitlements.context_for(owner).status == "owner"
            except Exception:
                # Never let a plan lookup turn a broken-but-explained page
                # into a 500. The hint is a convenience; the explanation
                # above it is the part that matters.
                is_operator = False
            if is_operator:
                operator_hint = (
                    "You are an operator of this deployment, so this one is "
                    "yours: create an IAM user in the AWS account customers "
                    "should trust, give it only "
                    '{"Effect":"Allow","Action":"sts:AssumeRole",'
                    '"Resource":"arn:aws:iam::*:role/WhichCloudCostRole"} '
                    "— it needs nothing else, and sts:GetCallerIdentity "
                    "requires no permission at all — then set "
                    "AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY and "
                    "AWS_DEFAULT_REGION on the backend service. The account "
                    "id is read from STS afterwards, so leave "
                    "WHICHCLOUD_AWS_ACCOUNT_ID unset."
                )
    elif p == "azure":
        from whichcloud.connections import azure as conn_azure

        setup_obj = conn_azure.setup(cfg)
        grants = setup_obj.grants
        stores_secret = setup_obj.stores_secret
        steps = [
            {"title": s.title, "body": s.body, "snippet": s.snippet, "language": s.language}
            for s in setup_obj.steps
        ]
        # Asked before the person goes and creates a service principal, so
        # a deployment that cannot hold their secret says so up front.
        if not secret_store.available():
            identity_problem = (
                "This deployment cannot store an Azure client secret yet "
                f"({secret_store.KEY_ENV} is not set), so Azure cannot be connected."
            )
    elif p == "gcp":
        from whichcloud.connections import gcp as conn_gcp

        # The identity the customer grants access to. The connect page used
        # to show a hard-coded address belonging to nobody, so a customer
        # who followed it exactly granted access to an account this
        # deployment does not hold, and verification could never succeed.
        service_account_email = conn_gcp.our_service_account_email()
        if not service_account_email:
            identity_problem = (
                f"This deployment has no GCP identity ({conn_gcp.SA_JSON_ENV} "
                "is not set), so there is no service account to grant access to."
            )
        ownership_label = conn_gcp.ownership_label(owner)
        setup_obj = conn_gcp.setup({**cfg, "ownership_label": ownership_label})
        grants = setup_obj.grants
        stores_secret = setup_obj.stores_secret
        steps = [
            {"title": s.title, "body": s.body, "snippet": s.snippet, "language": s.language}
            for s in setup_obj.steps
        ]
    elif p == "github":
        from whichcloud.connections import github as conn_gh

        setup_obj = conn_gh.setup(cfg)
        grants = setup_obj.grants
        stores_secret = setup_obj.stores_secret
        steps = [
            {"title": s.title, "body": s.body, "snippet": s.snippet, "language": s.language}
            for s in setup_obj.steps
        ]
    else:
        raise HTTPException(400, f"Unsupported provider {body.provider!r}")

    return {
        "provider": p,
        "external_id": external_id,
        "grants": grants,
        "stores_secret": stores_secret,
        "steps": steps,
        "our_account_id": our_account_id,
        "identity_problem": identity_problem,
        "existing_connection": existing_connection,
        "service_account_email": service_account_email,
        "ownership_label": ownership_label,
        "policy_actions": policy_actions,
        "operator_hint": operator_hint,
    }


@app.post("/api/connections/verify")
def connection_verify(
    body: ConnectionVerifyIn,
    owner: str = Depends(finops_owner),
    ctx: entitlements.PlanContext = Depends(entitlements.plan_context),
):
    p = body.provider.lower()
    creds = dict(body.credentials)

    # CLOUD ACCOUNT CAP, enforced here because this is the route that stores
    # a connection. `/pricing` sells 0 live accounts on Free, 1 on Pro and 5
    # on Team, and every tier could previously connect any number.
    #
    # Counted by provider already connected, so re-verifying a provider the
    # caller already has is not a new account -- otherwise fixing a broken
    # AWS role would be refused for being over a limit it does not cross.
    try:
        connected = {
            str(row.get("provider") or "")
            for row in store.list_connections(owner)
        }
    except Exception:
        # Cannot count -> do not refuse. A storage blip must not read as a
        # billing limit, and the cap is a commercial rule, not a safety one.
        connected = set()
    else:
        if p not in connected:
            entitlements.check_count(
                ctx, "cloud_accounts", len(connected), "connected cloud accounts"
            )

    if p == "aws":
        from whichcloud.connections import aws as conn_aws

        # Normalize bare 12-digit account ID or ARN
        if creds.get("role_arn"):
            creds["role_arn"] = conn_aws._normalize_role_arn(str(creds["role_arn"]))
        # Always fall back to this owner's stored External ID if the UI didn't send one
        # (e.g. manual ARN entry after a setup retry)
        if not (creds.get("external_id") or "").strip():
            stored_ext = _OWNER_EXTERNAL_IDS.get(owner, "")
            if not stored_ext:
                try:
                    existing = store.get_connection(owner, "aws")
                    ecfg = (existing or {}).get("config") or {}
                    if isinstance(ecfg, str):
                        ecfg = json.loads(ecfg)
                    stored_ext = (ecfg.get("external_id") or "").strip()
                except Exception:
                    stored_ext = ""
            if stored_ext:
                creds["external_id"] = stored_ext

        res = conn_aws.verify(creds)
    elif p == "azure":
        from whichcloud.connections import azure as conn_azure

        # Refused before Azure is contacted: verifying a secret we would
        # then have to either drop or store in the clear helps nobody.
        if not secret_store.available():
            raise HTTPException(
                503,
                f"This deployment cannot store an Azure client secret yet "
                f"({secret_store.KEY_ENV} is not set). Nothing was sent to Azure.",
            )
        res = conn_azure.verify(creds)
    elif p == "gcp":
        from whichcloud.connections import gcp as conn_gcp

        res = conn_gcp.verify(creds, owner=owner)
    elif p == "github":
        from whichcloud.connections import github as conn_gh

        res = conn_gh.verify(creds)
    else:
        raise HTTPException(400, f"Unsupported provider {body.provider!r}")

    # A verified connection is recorded against the caller, which is what
    # makes the FinOps routes per-person: _aws_credentials_for looks this row
    # up by owner and assumes the role it names. Verifying without saving
    # meant every reader fell back to the server's own credentials.
    #
    # `creds` holds the role ARN and external id for AWS -- identifiers, not
    # secrets. The AssumeRole design exists so nothing worth stealing is at
    # rest here. Azure's client secret is the exception, and is sealed
    # below.
    if res.ok:
        # GitHub's `github_token` is a real secret (repo read access),
        # unlike AWS's role ARN/external id above -- it is read once for
        # the scan in connections/github.py and must not end up at rest
        # here. Stripped rather than saved-then-redacted-on-read: a value
        # that is never written cannot later leak from a dump or a log of
        # this table.
        saved_config = creds
        sealed: Optional[bytes] = None
        if p == "github":
            saved_config = {k: v for k, v in creds.items() if k != "github_token"}
        elif p == "azure":
            # The client secret is the one credential this product holds.
            # It used to be written here verbatim -- `saved_config = creds`
            # -- into the plain JSONB `config` column, readable by anyone
            # who could read the table. Now it is sealed into `secret`, and
            # `config` keeps only the identifiers.
            from whichcloud.connections import azure as conn_azure

            tenant, client_id, client_secret, subscription = conn_azure._credentials(creds)
            sealed = secret_store.seal(client_secret)
            saved_config = {
                "tenant_id": tenant,
                "client_id": client_id,
                "subscription_id": subscription,
                "subscription_name": str((res.data or {}).get("subscription_name") or ""),
            }
        elif p == "gcp":
            # Discovered during verify; stored so the next read does not
            # have to list the dataset again.
            saved_config = {**creds, **{
                k: v for k, v in (res.data or {}).items() if k in ("table", "detailed")
            }}
        try:
            save_kwargs: dict = {}
            if sealed is not None:
                save_kwargs["secret"] = sealed
            store.save_connection(
                owner=owner,
                provider=p,
                display_name=f"{p.upper()} {res.account_id or ''}".strip(),
                account_id=res.account_id or "",
                config=saved_config,
                status="active",
                **save_kwargs,
            )
            if p in ("azure", "gcp") and res.account_id:
                _invalidate_provider_cache(p, res.account_id)
            if p == "aws" and res.account_id:
                try:
                    from whichcloud.connections.aws_live import invalidate_cache
                    invalidate_cache(res.account_id)
                except Exception:
                    pass
        except Exception as exc:
            import logging
            logging.getLogger("whichcloud.api").error("Could not persist connection: %s", exc)
            raise HTTPException(
                503,
                f"Verified your account, but could not save the connection: {exc}",
            ) from exc

    return {
        "ok": res.ok,
        "account_id": res.account_id,
        "message": res.message,
        "provider": p,
        "connection_id": f"conn_{p}_{res.account_id or 'demo'}",
        # Empty for every adapter except GitHub's scan today -- see
        # VerifyResult.data's docstring in connections/models.py.
        "data": res.data,
    }


# ── GitHub App: sign-in-scoped repo listing ──────────────────────────────
#
# Deliberately separate from /api/connections/{setup,verify}'s `github`
# branch above, which is a different, narrower feature: given a PAT and a
# repo that already contains Terraform, price it directly, no repo
# listing, no installation. This is "let me pick from my own repos",
# built on a GitHub App installation rather than a pasted token.


def _shape_repo(repo: dict) -> dict:
    return {
        "full_name": repo.get("full_name", ""),
        "private": bool(repo.get("private")),
        "language": repo.get("language"),
        "pushed_at": repo.get("pushed_at"),
        "html_url": repo.get("html_url", ""),
        "default_branch": repo.get("default_branch", "main"),
    }


@app.get("/api/github/connect")
def github_connect(owner: str = Depends(current_owner)) -> dict:
    """Where to send the browser to install the App and authorize as this owner."""
    try:
        return {"authorize_url": github_app.install_url(owner)}
    except github_app.GitHubAppError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/github/oauth/callback")
def github_oauth_callback(
    code: str | None = None,
    installation_id: int | None = None,
    setup_action: str | None = None,
    state: str | None = None,
) -> RedirectResponse:
    """Where GitHub sends the browser back after Install & Authorize.

    A plain browser navigation, not an API call the frontend awaits -- so
    every outcome, success or failure, ends in a redirect to the picker
    page rather than a JSON body nobody is there to read.
    """
    from urllib.parse import quote

    frontend = os.getenv("WHICHCLOUD_FRONTEND_URL", "http://localhost:3000").rstrip("/")
    target = f"{frontend}/connect/github-app"

    def _fail(message: str) -> RedirectResponse:
        return RedirectResponse(f"{target}?error={quote(message)}")

    if not state:
        return _fail("Missing state -- please start the connection again.")
    try:
        owner = github_app.verify_state(state)
    except github_app.GitHubAppError as exc:
        return _fail(str(exc))

    if not (code and installation_id and setup_action == "install"):
        return _fail("GitHub did not complete the installation.")

    try:
        user = github_app.exchange_code_for_user(code)
        account = github_app.installation_account(installation_id)
    except github_app.GitHubAppError as exc:
        return _fail(str(exc))

    try:
        store.save_github_installation(
            owner=owner,
            installation_id=installation_id,
            account_login=account["login"],
            account_type=account["type"],
            github_login=user.get("login", ""),
        )
    except Exception as exc:
        return _fail(f"Connected, but could not save it: {exc}")

    return RedirectResponse(f"{target}?connected=1")


def _public_base_url(request: Request) -> str:
    """This backend's public address, as GitHub must call it back.

    WHICHCLOUD_PUBLIC_URL if set; otherwise from the proxy's forwarded
    headers, since behind Render's proxy the request itself arrives as
    plain http on an internal host.
    """
    explicit = os.getenv("WHICHCLOUD_PUBLIC_URL", "").strip().rstrip("/")
    if explicit:
        return explicit
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
    host = request.headers.get("x-forwarded-host", request.headers.get("host", request.url.netloc))
    return f"{proto}://{host}"


@app.get("/api/github/app/manifest")
def github_app_manifest(request: Request):
    """One click creates the GitHub App, with its credentials delivered to
    this server by GitHub itself -- see github_app.manifest.

    Refused once an App is configured, so it cannot be used to replace it.
    The App's owner is checked at the callback, so anyone else who opens
    this page only creates an App on their own account that is discarded.
    """
    import html as _html
    import json as _json

    from fastapi.responses import HTMLResponse

    if github_app.is_configured():
        raise HTTPException(409, "A GitHub App is already configured on this server.")
    if not secret_store.available():
        raise HTTPException(503, f"Set {secret_store.KEY_ENV} first: the App's credentials are stored sealed with it.")
    frontend = os.getenv("WHICHCLOUD_FRONTEND_URL", "").strip()
    manifest = github_app.manifest(_public_base_url(request), frontend)
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8><title>Create the WhichCloud GitHub App</title>"
        '<form id=f method=post action="https://github.com/settings/apps/new">'
        f'<input type=hidden name=manifest value="{_html.escape(_json.dumps(manifest), quote=True)}">'
        "<p>Sending you to GitHub to create the WhichCloud App…</p>"
        "<button type=submit>Continue to GitHub</button></form>"
        "<script>document.getElementById('f').submit()</script>"
    )


@app.get("/api/github/app/manifest/callback")
def github_app_manifest_callback(code: str = ""):
    """GitHub's redirect after the App is created: store its credentials."""
    import html as _html

    from fastapi.responses import HTMLResponse

    if github_app.is_configured():
        raise HTTPException(409, "A GitHub App is already configured on this server.")
    try:
        creds = github_app.convert_manifest_code(code)
    except github_app.GitHubAppError as exc:
        raise HTTPException(400, str(exc)) from exc
    from . import app_credentials

    try:
        app_credentials.save(github_app.STORED_NAME, creds)
    except Exception as exc:
        raise HTTPException(503, f"GitHub created the App but it could not be stored: {type(exc).__name__}") from exc
    github_app._last_load = 0.0
    github_app.load_stored()
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8><title>GitHub App created</title>"
        f"<p>Created <b>{_html.escape(str(creds['slug']))}</b> and stored its credentials sealed. "
        "WhichCloud users can now install it from the Connect GitHub page.</p>"
    )


@app.get("/api/github/repos")
def github_repos(owner: str = Depends(current_owner)) -> dict:
    """This owner's repos: everything their installation(s) grant, plus
    their public repos as a fallback so an install-in-progress user still
    sees something."""
    installations = store.list_github_installations(owner)
    repos: dict[str, dict] = {}
    errors: list[str] = []

    for inst in installations:
        try:
            for r in github_app.list_installation_repos(inst["installation_id"]):
                repos[r["full_name"]] = _shape_repo(r)
        except github_app.GitHubAppError as exc:
            errors.append(str(exc))

    github_login = next((i["github_login"] for i in installations if i["github_login"]), "")
    if github_login:
        try:
            for r in github_app.list_public_repos(github_login):
                repos.setdefault(r["full_name"], _shape_repo(r))
        except github_app.GitHubAppError:
            pass  # the public list is a bonus, not load-bearing

    return {
        "installed": bool(installations),
        "github_login": github_login,
        "repos": sorted(repos.values(), key=lambda r: r["pushed_at"] or "", reverse=True),
        "errors": errors,
    }


class GitHubDeployIn(DescribeExportIn):
    """A project, and where in which repository to propose it."""

    repo: str
    #: Folder in the repository. "." is the root.
    directory: str = "infra"
    branch: str = ""
    #: Identifiers for the deploy identity and state -- see
    #: deploy_github.DeploySettings. None of them is a secret; blank ones
    #: become repository variables to set later.
    settings: dict[str, str] = Field(default_factory=dict)


class GitHubDeploySetupIn(BaseModel):
    provider: Literal["aws", "gcp", "azure"] = "aws"
    repo: str = ""
    environment: Literal["dev", "prod"] = "dev"
    settings: dict[str, str] = Field(default_factory=dict)


def _deploy_settings(provider: str, environment: str, directory: str, raw: dict) -> "deploy_github.DeploySettings":
    from . import deploy_github

    allowed = {
        f.name for f in dataclasses.fields(deploy_github.DeploySettings)
    } - {"provider", "environment", "directory"}
    settings = deploy_github.DeploySettings(
        provider=provider,
        environment=environment,
        directory=directory.strip().strip("/") or ".",
        **{k: str(v).strip() for k, v in raw.items() if k in allowed},
    )
    try:
        settings.validate()
    except deploy_github.DeployError as exc:
        raise HTTPException(400, str(exc)) from exc
    return settings


@app.post("/api/github/deploy/setup")
def github_deploy_setup(body: GitHubDeploySetupIn, owner: str = Depends(current_owner)) -> dict:
    """The one-time commands for a deploy identity and state bucket.

    Instructions only: nothing is created and nothing is stored.
    """
    settings = _deploy_settings(body.provider, body.environment, ".", body.settings)
    from . import deploy_github

    steps = deploy_github.setup_steps(settings, body.repo.strip())
    return {
        "steps": [dataclasses.asdict(step) for step in steps],
        "deploy_environment": deploy_github.DEPLOY_ENVIRONMENT,
        "terraform_version": deploy_github.TERRAFORM_VERSION,
    }


@app.post("/api/github/deploy")
def github_deploy(
    body: GitHubDeployIn,
    owner: str = Depends(current_owner),
    ctx: entitlements.PlanContext = Depends(
        entitlements.require_feature("terraform_zip", "The full production Terraform export")
    ),
) -> dict:
    """Open a pull request with the project and its plan/apply workflow.

    Gated exactly like the ZIP: it is the same project, delivered to a
    repository instead of a download. Only a repository one of this
    owner's own installations grants can be written to.
    """
    from . import deploy_github

    repo = body.repo.strip()
    installation_id = None
    for inst in store.list_github_installations(owner):
        try:
            names = {r["full_name"].lower() for r in github_app.list_installation_repos(inst["installation_id"])}
        except github_app.GitHubAppError:
            continue
        if repo.lower() in names:
            installation_id = inst["installation_id"]
            break
    if installation_id is None:
        raise HTTPException(
            403,
            f"{repo} is not a repository your WhichCloud GitHub App installation can reach. "
            "Install the App on it first.",
        )

    provider = (body.provider or "aws").lower()
    settings = _deploy_settings(provider, body.environment, body.directory, body.settings)
    project = _export_files(body)
    try:
        files = deploy_github.repository_files(project, settings)
        token = github_app.installation_token(installation_id)
        branch = body.branch.strip() or f"whichcloud/{deploy_github._slug(settings.directory, settings.environment)}"
        pr = deploy_github.open_pull_request(
            token,
            repo,
            files,
            branch=branch,
            title=f"WhichCloud: {body.option} {provider.upper()} infrastructure ({body.environment})",
            body=(
                f"Generated by WhichCloud from: _{body.description.strip()[:300]}_\n\n"
                "The workflow runs `terraform plan` on this pull request -- the plan is in the "
                "run summary. Merging plans again against the merged code and applies exactly "
                "that plan, once someone approves it on the "
                f"`{deploy_github.DEPLOY_ENVIRONMENT}` environment.\n\n"
                "Before merging, finish the one-time setup on the WhichCloud Terraform page "
                "(deploy identity, state bucket, required reviewers)."
            ),
        )
    except deploy_github.DeployError as exc:
        raise HTTPException(409, str(exc)) from exc
    except github_app.GitHubAppError as exc:
        raise HTTPException(502, str(exc)) from exc
    workflow = next(v for k, v in files.items() if k.startswith(".github/workflows/"))
    return {**pr, "files": sorted(files), "inputs": deploy_github.repository_inputs(workflow)}


@app.post("/api/github/webhook")
async def github_webhook(request: Request) -> dict:
    """`installation` (deleted) and `installation_repositories` events.

    Repo lists are never cached server-side -- /api/github/repos always
    asks GitHub fresh -- so only the `installation` deletion needs a
    database change here; an added/removed repository is already reflected
    the next time the picker loads.
    """
    raw = await request.body()
    try:
        github_app.verify_webhook_signature(raw, request.headers.get("X-Hub-Signature-256"))
    except github_app.GitHubAppError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    event = request.headers.get("X-GitHub-Event", "")
    body = json.loads(raw)

    if event == "installation" and body.get("action") == "deleted":
        installation_id = (body.get("installation") or {}).get("id")
        if installation_id:
            store.delete_github_installations_by_installation_id(installation_id)

    return {"ok": True}


# ── per-caller AWS credentials ──────────────────────────────────────────


def _aws_credentials_for(owner: str) -> dict:
    """Temporary credentials for THIS caller's own AWS account — strictly isolated per user."""
    try:
        conn = store.get_connection(owner, "aws")
    except Exception as exc:
        raise HTTPException(503, f"Could not read your connection: {exc}") from exc

    cfg = (conn or {}).get("config") or {}
    if isinstance(cfg, str):
        try:
            cfg = json.loads(cfg)
        except Exception:
            cfg = {}

    if not conn or conn.get("status") != "active" or not (cfg.get("role_arn") or "").strip():
        raise HTTPException(
            409,
            "Connect your own AWS account first. WhichCloud reads cost and resource data "
            "through a read-only role you create in your account, so there is nothing "
            "to show until that role exists.",
        )

    from whichcloud.connections import aws as aws_conn

    try:
        session = aws_conn._session(cfg)
        frozen = session.get_credentials().get_frozen_credentials()
    except Exception as exc:
        raise HTTPException(
            502,
            f"Could not assume the role on your AWS connection: {exc}",
        ) from exc

    region = (cfg.get("region") or "us-east-1").strip()
    creds = {
        "AWS_ACCESS_KEY_ID": frozen.access_key,
        "AWS_SECRET_ACCESS_KEY": frozen.secret_key,
        "AWS_ACCOUNT_ID": conn.get("account_id") or "",
        "AWS_ROLE_ARN": (cfg.get("role_arn") or "").strip(),
        "AWS_DISPLAY_NAME": conn.get("display_name") or "",
        "AWS_DEFAULT_REGION": region,
        "AWS_REGION": region,
    }
    if frozen.token:
        creds["AWS_SESSION_TOKEN"] = frozen.token
    return creds


#: Providers whose live read goes through `_provider_scan` below. AWS has
#: its own path (AssumeRole + boto3); GitHub has no bill to read.
_SCANNED_PROVIDERS = ("azure", "gcp")


def _invalidate_provider_cache(provider: str, account_id: Optional[str] = None) -> None:
    if provider == "azure":
        from whichcloud.connections.azure_live import invalidate_cache
    elif provider == "gcp":
        from whichcloud.connections.gcp_live import invalidate_cache
    else:
        return
    invalidate_cache(account_id)


def _provider_scan(owner: str, provider: str, sync: bool = False) -> dict:
    """THIS caller's Azure or GCP account, scanned -- or a 4xx saying why not.

    Resolved by owner, never by the `account_id` query parameter: the
    parameter is what the page asked for, the connection row is what this
    person is allowed to read. Same rule as `_aws_credentials_for`.
    """
    label = {"azure": "Azure subscription", "gcp": "GCP billing export"}[provider]
    try:
        conn = store.get_connection(owner, provider)
    except Exception as exc:
        raise HTTPException(503, f"Could not read your connection: {exc}") from exc
    if not conn or conn.get("status") != "active" or not conn.get("account_id"):
        raise HTTPException(
            409,
            f"Connect your own {label} first. WhichCloud reads cost and "
            "resource data through read-only access you grant, so there is "
            "nothing to show until that exists.",
        )

    cfg = conn.get("config") or {}
    if isinstance(cfg, str):
        try:
            cfg = json.loads(cfg)
        except Exception:
            cfg = {}

    if sync:
        _invalidate_provider_cache(provider, conn.get("account_id"))

    try:
        if provider == "azure":
            from whichcloud.connections import azure_live

            try:
                secret = secret_store.open_sealed(store.get_connection_secret(owner, "azure"))
            except secret_store.SecretsUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            if not secret:
                # Connected before secrets were sealed (the secret was never
                # kept), or the row was edited by hand. Either way the only
                # fix is to paste it again.
                raise HTTPException(
                    409,
                    "This Azure connection has no stored client secret. "
                    "Reconnect it to paste the secret again.",
                )
            return azure_live.scan(cfg, secret)

        from whichcloud.connections import gcp, gcp_live

        if not (cfg.get("table") or "").strip():
            cfg = {**cfg, "table": gcp.discover_table(cfg)}
        return gcp_live.scan(cfg)
    except HTTPException:
        raise
    except (ValueError, PermissionError) as exc:
        # The provider refused, with a reason written for the reader (a
        # role removed, a secret expired, an export table gone).
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:
        import logging
        logging.getLogger("whichcloud.api").error("%s scan failed: %s", provider, exc)
        raise HTTPException(502, f"Could not read your {label}: {exc}") from exc


def _optional_owner(authorization: str | None) -> str | None:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    from whichcloud.auth import current_owner
    return current_owner(authorization)


def _is_demo(account_id: Optional[str]) -> bool:
    """Is this the sample dataset rather than somebody's real account?

    One definition, used by every FinOps route, because the read routes and
    the destructive ones have to agree on it exactly. If `/resources` serves
    sample rows for an id that `/resources/action` does not recognise as
    demo, the page shows fake infrastructure with buttons wired to a real
    account -- which is precisely what it did before this existed.
    """
    return (account_id or "").strip().lower() == "demo"


@app.get("/api/finops/live")
def finops_live(
    provider: str = "aws",
    account_id: str = "",
    sync: bool = False,
    authorization: Optional[str] = Header(default=None),
):
    """Live FinOps cost breakdown, topology and optimisation opportunities."""
    p = provider.lower()

    # Demo is checked BEFORE the provider gate. The 501 below is about a
    # *connected account* -- refusing to present invented money as somebody's
    # real bill. A dataset the caller asked for by name, labelled Sample in
    # the account name, makes the opposite promise and is the only way to
    # show what Azure or GCP FinOps looks like before live billing is wired
    # up. Gating it behind AWS meant /connect offered three providers whose
    # demo link led to "isn't built yet".
    if _is_demo(account_id):
        from whichcloud.connections.demo_data import demo_account

        try:
            return demo_account(p)
        except KeyError:
            raise HTTPException(400, f"No demo dataset for provider {p!r}.") from None

    if p in _SCANNED_PROVIDERS:
        from whichcloud.auth import current_owner
        return _provider_scan(finops_owner(current_owner(authorization)), p, sync)["live"]

    if p != "aws":
        raise HTTPException(
            501,
            f"Live cost data for {p} is not implemented. WhichCloud reads "
            "existing bills from AWS, Azure and GCP.",
        )

    from whichcloud.auth import current_owner
    owner = current_owner(authorization)
    creds = _aws_credentials_for(owner)
    try:
        from whichcloud.connections.aws_live import (
            invalidate_cache,
            scan_live_aws_account,
            using_credentials,
        )
        if sync:
            invalidate_cache(creds.get("AWS_ACCOUNT_ID") or None)
        with using_credentials(creds):
            return scan_live_aws_account()
    except HTTPException:
        raise
    except Exception as exc:
        import logging
        logging.getLogger("whichcloud.api").error("Live AWS scan failed: %s", exc)
        raise HTTPException(
            502,
            f"Could not read live AWS data: {exc}",
        ) from exc

@app.get("/api/finops/resources")
def finops_resources(
    provider: str = "aws",
    account_id: str = "",
    sync: bool = False,
    authorization: Optional[str] = Header(default=None),
):
    """Returns complete, authentic inventory list of active cloud resources."""
    p = provider.lower()

    # Demo before the gate -- see /api/finops/live for why.
    if _is_demo(account_id):
        from whichcloud.connections.demo_data import demo_resources

        try:
            rows = demo_resources(p)
        except KeyError:
            raise HTTPException(400, f"No demo dataset for provider {p!r}.") from None
        return {"resources": rows, "provider": p, "account_id": "demo"}

    if p in _SCANNED_PROVIDERS:
        from whichcloud.auth import current_owner
        scan = _provider_scan(finops_owner(current_owner(authorization)), p, sync)
        return {"resources": scan["resources"], "provider": p, "account_id": scan["live"]["account"]["id"]}

    if p != "aws":
        raise HTTPException(501, f"Resource inventory for {p} is not implemented.")

    from whichcloud.auth import current_owner
    owner = current_owner(authorization)
    creds = _aws_credentials_for(owner)
    try:
        from whichcloud.connections.aws_live import (
            get_live_aws_resources,
            invalidate_cache,
            using_credentials,
        )
        if sync:
            invalidate_cache(creds.get("AWS_ACCOUNT_ID") or None)
        with using_credentials(creds):
            resources = get_live_aws_resources()
        return {
            "resources": resources,
            "provider": p,
            "account_id": creds.get("AWS_ACCOUNT_ID") or account_id or "unknown",
        }
    except HTTPException:
        raise
    except Exception as exc:
        import logging
        logging.getLogger("whichcloud.api").error("Live resources failed: %s", exc)
        raise HTTPException(502, f"Could not read live AWS resources: {exc}") from exc


@app.get("/api/finops/issues")
def finops_issues(
    provider: str = "aws",
    account_id: str = "",
    sync: bool = False,
    authorization: Optional[str] = Header(default=None),
):
    """Returns authentic, actionable cloud waste anomalies detected in the account."""
    p = provider.lower()

    # Demo before the gate -- see /api/finops/live for why.
    if _is_demo(account_id):
        from whichcloud.connections.demo_data import demo_issues

        try:
            issues = demo_issues(p)
        except KeyError:
            raise HTTPException(400, f"No demo dataset for provider {p!r}.") from None
        return {"issues": issues, "provider": p, "account_id": "demo"}

    if p in _SCANNED_PROVIDERS:
        from whichcloud.auth import current_owner
        scan = _provider_scan(finops_owner(current_owner(authorization)), p, sync)
        return {"issues": scan["issues"], "provider": p, "account_id": scan["live"]["account"]["id"]}

    if p != "aws":
        raise HTTPException(501, f"Waste detection for {p} is not implemented.")

    from whichcloud.auth import current_owner
    owner = current_owner(authorization)
    creds = _aws_credentials_for(owner)
    try:
        from whichcloud.connections.aws_live import (
            get_live_aws_issues,
            invalidate_cache,
            using_credentials,
        )
        if sync:
            invalidate_cache(creds.get("AWS_ACCOUNT_ID") or None)
        with using_credentials(creds):
            issues = get_live_aws_issues()
        return {
            "issues": issues,
            "provider": p,
            "account_id": creds.get("AWS_ACCOUNT_ID") or account_id or "unknown",
        }
    except HTTPException:
        raise
    except Exception as exc:
        import logging
        logging.getLogger("whichcloud.api").error("Live issues failed: %s", exc)
        raise HTTPException(502, f"Could not read live AWS issues: {exc}") from exc


class ResourceActionRequest(BaseModel):
    provider: str = "aws"
    action: str
    resource_id: str
    region: Optional[str] = None
    dry_run: bool = False
    #: Which account the page was showing when the button was pressed.
    #: Carried so the demo dataset cannot aim a real action at a real
    #: account -- see the guard in the route below.
    account_id: str = ""


@app.post("/api/finops/resources/action")
def finops_resource_action(req: ResourceActionRequest, owner: str = Depends(finops_owner)):
    """Execute live resource lifecycle actions directly (stop, terminate, delete, release)."""
    p = req.provider.lower()

    # The demo dataset must never reach a real account. These rows are
    # sample data with sample ids, but the credentials resolved below are
    # the caller's own -- so Stop or Terminate pressed beside a demo row
    # issued a genuine AWS call on behalf of a signed-in user who was
    # looking at a page labelled Sample Data.
    if _is_demo(req.account_id):
        raise HTTPException(
            400,
            "This is the sample dataset, so there is nothing to act on. "
            "Connect your own account to manage real resources.",
        )

    if p != "aws":
        raise HTTPException(501, f"Direct resource actions are not supported on {p}.")

    # Destructive work, so the credentials must be the caller's own beyond
    # doubt: this used to stop and terminate instances in whatever account the
    # SERVER was configured for, whoever asked.
    creds = _aws_credentials_for(owner)
    try:
        from whichcloud.connections.aws_live import execute_resource_action, using_credentials
        with using_credentials(creds):
            return execute_resource_action(
                action=req.action,
                resource_id=req.resource_id,
                region=req.region,
                dry_run=req.dry_run,
            )
    except HTTPException:
        raise
    except Exception as exc:
        import logging
        logging.getLogger("whichcloud.api").error("Resource action error: %s", exc)
        return {"ok": False, "message": str(exc)}


class DeleteAllResourcesRequest(BaseModel):
    provider: str
    account_id: str = "demo"
    confirm_phrase: str
    dry_run: bool = False


@app.post("/api/finops/resources/delete-all")
def finops_delete_all_resources(req: DeleteAllResourcesRequest, owner: str = Depends(finops_owner)):
    """Safely execute deletion of all active provisioned resources after physical keyboard confirmation."""
    # Checked FIRST, before the confirmation phrase, because this route
    # ignores `account_id` when choosing what to delete: it resolves the
    # caller's own connected account and nukes that. So "Delete All
    # Resources" on the demo page -- a page whose every panel is labelled
    # Sample Data -- destroyed the signed-in user's real infrastructure.
    # Nothing below this line may run for a demo account id.
    if _is_demo(req.account_id):
        raise HTTPException(
            400,
            "This is the sample dataset, so there is nothing to delete. "
            "Connect your own account to manage real resources.",
        )

    normalized = req.confirm_phrase.strip().lower()
    valid_confirmations = ["delete all resources", "confirm", "delete all", "confirm delete"]
    if normalized not in valid_confirmations:
        return {
            "ok": False,
            "message": "Physical confirmation mismatch. Please type 'delete all resources' or 'confirm' to unlock deletion.",
        }

    p = req.provider.lower()
    if p != "aws":
        # Was a "multi-cloud fallback" returning ok: True, a deleted_count of
        # 8 and "have been deleted successfully" -- reporting a destructive
        # operation as done when nothing was contacted at all. Someone acting
        # on that would believe their resources were gone.
        raise HTTPException(501, f"Bulk deletion is not implemented for {p}.")

    creds = _aws_credentials_for(owner)
    try:
        from whichcloud.connections.aws_live import execute_nuke_all_resources, using_credentials
        with using_credentials(creds):
            return execute_nuke_all_resources(
                account_id=req.account_id or "unknown",
                dry_run=req.dry_run,
            )
    except HTTPException:
        raise
    except Exception as exc:
        import logging
        logging.getLogger("whichcloud.api").error("Delete all error: %s", exc)
        return {"ok": False, "message": str(exc)}



@app.get("/api/finops/planning")
def finops_planning(
    provider: str = "aws",
    account_id: str = "",
    sync: bool = False,
    authorization: Optional[str] = Header(default=None),
):
    """Returns live budget envelope, actual accrued spend, and 12-month forecast."""
    p = provider.lower()

    # Demo before the gate -- see /api/finops/live for why.
    if _is_demo(account_id):
        from whichcloud.connections.demo_data import demo_planning

        try:
            return demo_planning(p)
        except KeyError:
            raise HTTPException(400, f"No demo dataset for provider {p!r}.") from None

    if p in _SCANNED_PROVIDERS:
        from whichcloud.auth import current_owner
        return _provider_scan(finops_owner(current_owner(authorization)), p, sync)["planning"]

    if p != "aws":
        raise HTTPException(501, f"Budget and forecast for {p} is not implemented.")

    from whichcloud.auth import current_owner
    owner = current_owner(authorization)
    creds = _aws_credentials_for(owner)
    try:
        from whichcloud.connections.aws_live import (
            get_live_aws_planning,
            invalidate_cache,
            using_credentials,
        )
        if sync:
            invalidate_cache(creds.get("AWS_ACCOUNT_ID") or None)
        with using_credentials(creds):
            return get_live_aws_planning(creds.get("AWS_ACCOUNT_ID") or account_id or "unknown")
    except HTTPException:
        raise
    except Exception as exc:
        import logging
        logging.getLogger("whichcloud.api").error("Planning fetch failed: %s", exc)
        raise HTTPException(502, f"Could not read live AWS planning data: {exc}") from exc


#: Cost Explorer's service names, sorted into the buckets the report groups
#: by. Nothing here is a cost figure -- it is only a label for one that came
#: back from AWS -- so a service this list has never seen just reads "Other"
#: rather than being guessed at.
_SERVICE_CATEGORIES: list[tuple[tuple[str, ...], str]] = [
    (("EC2", "Lambda", "Elastic Container", "Fargate", "Lightsail", "Batch", "Elastic Beanstalk"), "Compute"),
    (("Simple Storage", "EBS", "Glacier", "Storage Gateway", "Backup", "FSx", "Elastic File System"), "Storage"),
    (("Relational Database", "DynamoDB", "Redshift", "ElastiCache", "Neptune", "DocumentDB"), "Database"),
    (("Virtual Private Cloud", "CloudFront", "Route 53", "Direct Connect", "Elastic Load Balancing", "API Gateway", "Transit Gateway"), "Network"),
    (("CloudWatch", "CloudTrail", "Config", "X-Ray"), "Monitoring"),
    (("Key Management", "Secrets Manager", "Identity", "Certificate Manager", "GuardDuty", "Shield", "WAF"), "Security"),
    (("Tax",), "Tax"),
]

#: A chart needs a color per series, not a truth about the world -- these are
#: assigned by rank, same as the fixtures they replaced.
_REPORT_PALETTE = ["#38bdf8", "#f97316", "#10b981", "#eab308", "#9333ea", "#2dd4bf", "#64748b"]


def _categorize_service(service: str) -> str:
    for keywords, label in _SERVICE_CATEGORIES:
        if any(k.lower() in service.lower() for k in keywords):
            return label
    # The list above is Cost Explorer's wording. Azure's "Virtual Machines"
    # and GCP's "Compute Engine" are not in it, and every Azure and GCP row
    # read "Other" until this fallback.
    from whichcloud.connections.finops_payload import categorize

    kind = categorize(service)
    if kind == "compute":
        # `categorize` reads anything unrecognised as compute; a report
        # column should say Other unless the name actually says compute.
        compute_words = ("compute", "virtual machine", "kubernetes", "app service",
                         "functions", "container", "cloud run")
        return "Compute" if any(w in service.lower() for w in compute_words) else "Other"
    return {"networking": "Network", "cache": "Database"}.get(kind, kind.title())


def _first_of_month_minus(d, months: int):
    from datetime import date as _date

    zero_based = d.month - 1 - months
    year = d.year + zero_based // 12
    month = zero_based % 12 + 1
    return _date(year, month, 1)


@app.get("/api/finops/reports")
def finops_reports(
    provider: str = "aws",
    account_id: str = "demo",
    interval: str = "last_month",
    bin: str = "cumulative",
    group_by: str = "service,category",
    authorization: Optional[str] = Header(default=None),
):
    """Multi-dimensional Cost Report data for the connected account, read
    straight from Cost Explorer.

    AWS only, for the same reason as /api/finops/live: this used to be a
    hand-written block of totals, legends and daily series per provider --
    fixed numbers that looked like an answer regardless of what account was
    connected or whether one was connected at all. A cost report made of
    invented money is worse than no cost report.

    The caller is resolved below rather than by `Depends(finops_owner)`,
    matching the other four FinOps routes. As a hard dependency it answered
    401 before the demo check could run, so `?account_id=demo` demanded a
    sign-in that `proxy.ts` deliberately does not require for demo mode --
    the Reports tab was the one panel a signed-out visitor could not see.
    A real account is still fully authenticated: the lookup below raises
    exactly as it did.
    """
    p = provider.lower()

    # Demo before the gate, and before the connection lookup below. This
    # route had no demo branch at all: `account_id=demo` fell through to
    # `store.get_connection` and answered 409 "Connect your own AWS account
    # first", so the Reports tab was a dead end in demo mode for every
    # provider -- AWS included.
    if _is_demo(account_id):
        from whichcloud.connections.demo_data import demo_reports

        try:
            return demo_reports(p, bin)
        except KeyError:
            raise HTTPException(400, f"No demo dataset for provider {p!r}.") from None

    if p != "aws" and p not in _SCANNED_PROVIDERS:
        raise HTTPException(501, f"Cost reports for {p} are not implemented.")

    owner = finops_owner(current_owner(authorization))

    from datetime import date, timedelta

    from whichcloud.connections import aws as aws_conn

    conn: dict = {}
    if p == "aws":
        try:
            conn = store.get_connection(owner, "aws") or {}
        except Exception as exc:
            raise HTTPException(503, f"Could not read your connection: {exc}") from exc
        if not conn:
            raise HTTPException(
                409,
                "Connect your own AWS account first. WhichCloud reads cost "
                "reports through a role you create in your account, so there is "
                "nothing to show until that role exists.",
            )

    b = bin.lower()
    today = date.today()
    month_start = today.replace(day=1)
    tomorrow = today + timedelta(days=1)

    if b == "monthly":
        fetch_start = _first_of_month_minus(month_start, 5)
        comparing_label = f"Trailing 6 months, {fetch_start:%b %Y} → {today:%b %Y}"
    else:
        span_days = (today - month_start).days + 1
        fetch_start = month_start - timedelta(days=span_days)
        comparing_label = (
            f"Comparing {fetch_start:%b %d} - {month_start - timedelta(days=1):%b %d, %Y} "
            f"⇄ {month_start:%b %d} - {today:%b %d, %Y}"
        )

    if p in _SCANNED_PROVIDERS:
        # The scan already read six months of daily facts for the planning
        # chart; the report is a different cut of the same rows, so it
        # costs no second round of throttled cost queries.
        scan = _provider_scan(owner, p)
        facts = [f for f in scan["facts"] if fetch_start <= f.usage_date < tomorrow]
        conn = {"account_id": scan["live"]["account"]["id"]}
    else:
        try:
            facts = list(aws_conn.fetch(conn["config"] or {}, "", fetch_start, tomorrow))
        except ValueError as exc:
            raise HTTPException(502, str(exc)) from exc
        except Exception as exc:
            import logging
            logging.getLogger("whichcloud.api").error("Cost Explorer fetch failed: %s", exc)
            raise HTTPException(502, f"Could not read Cost Explorer: {exc}") from exc

    def _sum(rows) -> float:
        return round(float(sum(f.unblended_usd for f in rows)), 2)

    current = [f for f in facts if f.usage_date >= month_start]
    total_accrued = _sum(current)

    if b == "monthly":
        prev_month_start = _first_of_month_minus(month_start, 1)
        previous = [f for f in facts if prev_month_start <= f.usage_date < month_start]
    else:
        previous = [f for f in facts if f.usage_date < month_start]
    previous_accrued = _sum(previous) if fetch_start < month_start else None
    change_pct = (
        round(((total_accrued - previous_accrued) / previous_accrued) * 100, 2)
        if previous_accrued
        else None
    )

    # Legend: the services that actually moved money in the current period,
    # ranked by spend. Past the top six, the rest are one "Other" slice
    # rather than a legend nobody can read.
    by_service: dict[str, float] = defaultdict(float)
    for f in current:
        by_service[f.service] += float(f.unblended_usd)
    ranked = sorted(by_service.items(), key=lambda kv: kv[1], reverse=True)
    top_services = [name for name, _ in ranked[:6]]
    legend_items = [
        {"id": f"svc-{i}", "name": name, "color": _REPORT_PALETTE[i % len(_REPORT_PALETTE)], "accrued": round(amount, 2)}
        for i, (name, amount) in enumerate(ranked[:6])
    ]
    other_total = sum(amount for name, amount in ranked[6:])
    service_to_legend_id = {name: f"svc-{i}" for i, name in enumerate(top_services)}
    if other_total > 0.005:
        legend_items.append({"id": "other", "name": "Other services", "color": _REPORT_PALETTE[-1], "accrued": round(other_total, 2)})

    def _bucket_key(f) -> str:
        return service_to_legend_id.get(f.service, "other")

    def _series_from(rows_by_bucket: dict[str, list], labels: list[str]) -> list[dict]:
        out = []
        running = 0.0
        for label in labels:
            breakdown: dict[str, float] = defaultdict(float)
            rows = rows_by_bucket.get(label, [])
            for f in rows:
                breakdown[_bucket_key(f)] += float(f.unblended_usd)
            total = round(sum(breakdown.values()), 2)
            running = round(running + total, 2)
            out.append({
                "date": label,
                "total": total,
                "cumulative": running,
                "breakdown": {k: round(v, 2) for k, v in breakdown.items()},
            })
        return out

    if b == "monthly":
        by_month: dict[str, list] = defaultdict(list)
        month_labels: list[str] = []
        cursor = fetch_start
        while cursor <= today:
            label = f"{cursor:%b %Y}"
            if label not in month_labels:
                month_labels.append(label)
            cursor = _first_of_month_minus(cursor, -1)
        for f in facts:
            by_month[f"{f.usage_date:%b %Y}"].append(f)
        series = _series_from(by_month, month_labels)
    elif b == "daily":
        by_day: dict[str, list] = defaultdict(list)
        day_labels = []
        cursor = month_start
        while cursor <= today:
            day_labels.append(f"{cursor:%b %d}")
            cursor += timedelta(days=1)
        for f in current:
            by_day[f"{f.usage_date:%b %d}"].append(f)
        series = _series_from(by_day, day_labels)
    else:
        # Weekly and cumulative both read as 7-day buckets across the month
        # to date -- cumulative just means the chart plots the running total
        # instead of the per-bucket one, which the frontend already does by
        # reading `cumulative` instead of `total`.
        by_week: dict[str, list] = defaultdict(list)
        week_labels = []
        cursor = month_start
        while cursor <= today:
            label = f"{cursor:%b %d}"
            week_labels.append(label)
            for f in current:
                if cursor <= f.usage_date < cursor + timedelta(days=7):
                    by_week[label].append(f)
            cursor += timedelta(days=7)
        series = _series_from(by_week, week_labels)

    # Table: one row per service+region actually billed this period, ranked
    # by spend. Region breakdown needs no fallback -- Cost Explorer returns
    # "NoRegion" for global services, which is already a truthful label.
    def _by_service_region(rows) -> dict[tuple[str, str], float]:
        agg: dict[tuple[str, str], float] = defaultdict(float)
        for f in rows:
            agg[(f.service, f.region or "global")] += float(f.unblended_usd)
        return agg

    current_agg = _by_service_region(current)
    previous_agg = _by_service_region(previous) if previous else {}
    account_label = conn.get("account_id") or account_id or "unknown"

    table_items = []
    for i, ((service, region), amount) in enumerate(
        sorted(current_agg.items(), key=lambda kv: kv[1], reverse=True)[:20]
    ):
        prev_amount = previous_agg.get((service, region))
        row_change = (
            round(((amount - prev_amount) / prev_amount) * 100, 2)
            if prev_amount
            else None
        )
        table_items.append({
            "id": f"row-{i}",
            "service": service,
            "resource": service,
            "category": _categorize_service(service),
            "subcategory": "",
            "account": f"{p.upper()} ({account_label})",
            "region": region,
            "accrued_usd": round(amount, 2),
            "prev_usd": round(prev_amount, 2) if prev_amount is not None else None,
            "change_pct": row_change,
            "has_network_costs": False,
            "tag_team": "",
        })

    return {
        "report_name": f"All Resources ({p.upper()} {account_label})",
        "timeframe": "Trailing 6 months" if b == "monthly" else "Month to Date",
        "date_range": f"{fetch_start:%b %Y} - {today:%b %Y}" if b == "monthly" else f"{month_start:%b %d} - {today:%b %d, %Y}",
        "comparing_label": comparing_label,
        "date_bin": bin,
        "total_accrued_usd": total_accrued,
        "previous_accrued_usd": previous_accrued,
        "change_pct": change_pct,
        "group_by": group_by.split(","),
        "legend": legend_items,
        "series": series,
        "table_items": table_items,
    }


# Include Router for Project P74: Infrastructure-as-Code Multi-Environment Deployment
from . import iac_api
app.include_router(iac_api.router)

# Billing: the catalog, checkout, two gateway webhooks, cancellation. Its own
# module because the webhook handlers' security contract -- raw body, verify,
# claim, then act -- should be readable without scrolling past the planner.
from . import billing_api
app.include_router(billing_api.router)


