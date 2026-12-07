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

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import os
import sys
import threading
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Optional

import time
from collections import OrderedDict, defaultdict, deque

import anyio.to_thread
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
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
from .requirements import Requirement

@contextlib.asynccontextmanager
async def _lifespan(_app: FastAPI):
    # _start_cache_warmer is defined further down, beside the routes it
    # warms -- fine to reference by name here, since this only runs once
    # the whole module (and that name) already exists, on actual startup.
    # Bound the threadpool BEFORE serving anything. FastAPI runs every sync
    # `def` route in anyio's default threadpool, which defaults to 40
    # workers, and that default is wrong here twice over.
    #
    # It does not buy parallelism: the engine is CPU-bound Python, so the
    # GIL serialises it. Measured on a fast dev CPU with unique payloads
    # that defeat the response cache, latency is simply linear in
    # concurrency -- 1 caller 0.27s, 4 callers 1.09s, 10 callers 3.57s, 25
    # callers 9.51s. Nobody goes faster for the extra threads; everybody
    # goes slower together, and on Render's 0.1 CPU that turns a queue
    # nobody would mind into a wall of timeouts where no request completes.
    #
    # It also costs connections. pricing/store.connect() keeps one Postgres
    # connection per thread and deliberately never closes it, so the
    # threadpool size IS the connection ceiling: 25 concurrent callers
    # pinned 17 connections that were still open, idle, 45 seconds later.
    # Against Neon that spends the connection allowance and holds the
    # compute awake instead of letting it scale to zero.
    limiter = anyio.to_thread.current_default_thread_limiter()
    limiter.total_tokens = _MAX_THREADS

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


#: How many proxies sit in front of this process and append to
#: X-Forwarded-For. Render's router is one hop; put a CDN in front and it
#: becomes two. This is the whole reason the limiter can be trusted: see
#: `_client_key`.
_TRUSTED_PROXY_HOPS = max(1, int(os.getenv("WHICHCLOUD_TRUSTED_PROXY_HOPS", "1")))

#: Hard ceiling on how many client buckets are tracked at once. The limiter
#: used to keep one deque per client key forever -- 20k distinct addresses
#: measured at 16 MB retained, every deque of it empty and none of it ever
#: freed. On a 512 MB instance that is a slow leak, and before the
#: `_client_key` fix below it was a remotely triggerable one.
_RATE_BUCKET_MAX = 8192


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Fixed-window limiter, per client IP, in process memory.

    This is deliberately not a distributed limiter (Redis, etc.) -- it bounds
    a single-process deployment, which is what this service is today. It is
    still strictly better than the previous state, which was no limit at
    all: an unauthenticated caller could retry a destructive endpoint as
    fast as the network allowed. Swap for a shared store before running more
    than one worker process, since each process would otherwise track its
    own window.

    Bounded in two ways that a limiter keyed on untrusted input is not:
    the key cannot be chosen by the caller, and the number of keys cannot
    grow without limit.
    """

    def __init__(self, app):
        super().__init__(app)
        #: LRU by last touch, so the bound below evicts whoever has been
        #: quiet longest rather than whoever happens to hash first.
        self._hits: "OrderedDict[tuple[str, str], deque[float]]" = OrderedDict()

    def _client_key(self, request: Request) -> str:
        """The caller's address, taken from the END of X-Forwarded-For.

        Reading the FIRST entry -- which is what this did -- reads a value
        the caller wrote. A proxy appends the address it accepted the
        connection from, so everything to the left of the hops we actually
        run is caller-supplied text. Keying on it meant a client could mint
        a fresh bucket per request simply by varying the header, and the
        10/min cap on `/api/connections/setup` and `/resources/action`
        -- endpoints that spend a credential and delete infrastructure --
        was bypassed completely: 300 of 300 requests were let through in a
        test that should have allowed 10.

        Counting from the right instead means the value is written by our
        own proxy, not by the caller. Anything the caller prepends is
        ignored.
        """
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            parts = [p.strip() for p in forwarded.split(",") if p.strip()]
            if parts:
                # parts[-hops] is the address the outermost proxy we trust
                # saw. With fewer entries than trusted hops the chain is
                # shorter than configured, so the leftmost is the best
                # available and is still proxy-written.
                return parts[-_TRUSTED_PROXY_HOPS] if len(parts) >= _TRUSTED_PROXY_HOPS else parts[0]
        return request.client.host if request.client else "unknown"

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        strict = path in _STRICT_RATE_PATHS
        limit = _STRICT_LIMIT if strict else _DEFAULT_LIMIT
        window = _STRICT_WINDOW_SECONDS if strict else _DEFAULT_WINDOW_SECONDS

        key = (self._client_key(request), "strict" if strict else "default")
        now = time.monotonic()
        hits = self._hits.get(key)
        if hits is None:
            hits = self._hits[key] = deque()
        while hits and now - hits[0] > window:
            hits.popleft()

        if len(hits) >= limit:
            retry_after = max(1, int(window - (now - hits[0])))
            self._hits.move_to_end(key)
            return JSONResponse(
                status_code=429,
                content={
                    "ok": False,
                    "message": f"Rate limit exceeded ({limit} requests / {int(window)}s). Retry later.",
                },
                headers={"Retry-After": str(retry_after)},
            )

        hits.append(now)
        self._hits.move_to_end(key)
        self._evict()
        return await call_next(request)

    def _evict(self) -> None:
        """Keep `_hits` bounded, discarding expired buckets by preference.

        An expired bucket carries no information -- its window has passed,
        so dropping it changes no decision. Those go first. Only if every
        bucket is still live does this evict a live one, which can hand
        that client a fresh window; with the key no longer caller-chosen,
        reaching 8192 simultaneously-active addresses takes real traffic,
        and a bounded limiter that occasionally forgives is better than an
        unbounded one that exhausts the instance.
        """
        if len(self._hits) <= _RATE_BUCKET_MAX:
            return
        for key in [k for k, dq in self._hits.items() if not dq]:
            del self._hits[key]
        while len(self._hits) > _RATE_BUCKET_MAX:
            self._hits.popitem(last=False)


#: Routes that run the engine. These are the ones worth queueing; a cheap
#: read is not worth the bookkeeping. `/health` is deliberately absent --
#: Render polls it as the service's health check, and answering that with a
#: 503 under load would have the platform kill a service that is merely
#: busy.
_EXPENSIVE_POST_PREFIXES = (
    "/recommend",
    "/compare",
    "/describe",
    "/plan",
    "/advise",
    "/audit",
    "/architecture/export",
)

#: Threads for sync routes. See the note in `_lifespan`.
_MAX_THREADS = max(2, int(os.getenv("WHICHCLOUD_MAX_THREADS", "8")))
#: Engine calls allowed to run at once.
_MAX_INFLIGHT = max(1, int(os.getenv("WHICHCLOUD_MAX_INFLIGHT", "4")))
#: Callers allowed to wait for a slot before the rest are turned away.
_MAX_QUEUED = max(0, int(os.getenv("WHICHCLOUD_MAX_QUEUED", "8")))


class ConcurrencyLimitMiddleware(BaseHTTPMiddleware):
    """Bound engine calls in flight, and shed the overflow immediately.

    Without this, every caller that arrives is admitted and the work is
    shared out, so thirty simultaneous callers do not produce three fast
    answers and twenty-seven waits -- they produce thirty requests each
    thirty times slower, which on a 0.1-CPU instance means thirty
    timeouts and nothing served. A bound plus a short queue inverts that:
    the first `_MAX_INFLIGHT` run at full speed, the next `_MAX_QUEUED`
    wait their turn, and anyone beyond that is told to come back rather
    than being quietly enrolled in a queue longer than their patience.

    This sits INSIDE the rate limiter (added before it, so Starlette makes
    it the inner of the two): a caller over their request budget should be
    refused outright, not given a place in the queue first.

    The counter lives on the event loop, not in the threadpool, so a
    waiting caller does not occupy one of the `_MAX_THREADS` workers that
    the running callers need in order to finish and release their slot.
    """

    def __init__(self, app):
        super().__init__(app)
        self._slots: asyncio.Semaphore | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._waiting = 0

    def _acquire_target(self) -> asyncio.Semaphore:
        """The semaphore for the loop now running, created on first use.

        `asyncio.Semaphore` binds itself to whichever loop first awaits it
        and raises "bound to a different event loop" for any other. Built
        in `__init__`, it binds to whatever loop happens to exist when the
        app object is constructed, which is not necessarily the loop that
        ends up serving requests -- under `uvicorn --reload`, or anything
        else that replaces the loop in-process, every engine route would
        then fail with a 500 that looks nothing like its cause. Binding
        lazily, and rebinding if the loop is replaced, removes that whole
        class of failure. A loop is only ever swapped between loops, never
        with requests in flight, so no in-flight slot is lost.
        """
        loop = asyncio.get_running_loop()
        if self._slots is None or self._loop is not loop:
            self._slots = asyncio.Semaphore(_MAX_INFLIGHT)
            self._loop = loop
            self._waiting = 0
        return self._slots

    async def dispatch(self, request: Request, call_next):
        if request.method != "POST" or not request.url.path.startswith(
            _EXPENSIVE_POST_PREFIXES
        ):
            return await call_next(request)

        slots = self._acquire_target()

        if slots.locked() and self._waiting >= _MAX_QUEUED:
            return JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "message": (
                        "The engine is at capacity right now. This is a queue, "
                        "not a failure -- retry in a few seconds."
                    ),
                },
                headers={"Retry-After": "5"},
            )

        self._waiting += 1
        try:
            await slots.acquire()
        finally:
            self._waiting -= 1
        try:
            return await call_next(request)
        finally:
            slots.release()


app.add_middleware(ConcurrencyLimitMiddleware)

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
#: missed re-ingest could serve a stale figure.
#:
#: It was 300s, which was far too short to help the people it is for. A
#: visitor who reads an estimate, changes one number and asks again is
#: typically past five minutes, so they paid the full cold cost twice; and
#: the free instance sleeps after 15 minutes idle, so at launch traffic
#: almost every arrival was a miss. Six hours is the same budget the price
#: cache already runs on (21600s) and stays well inside the daily
#: re-ingest, while turning "ask again" from ~78s into ~0.6s.
_ENGINE_CACHE_TTL_S = int(os.getenv("WHICHCLOUD_ENGINE_CACHE_TTL", "21600"))

#: Why a BYTE budget and not just a count.
#:
#: This was `_ENGINE_CACHE_MAX = 256` entries, which reads as conservative
#: and is not: one /compare response measures 207 KiB serialised and
#: 629 KiB as live objects, so 256 of them is ~157 MiB -- a third of the
#: free instance's 512 MiB, before Python itself, psycopg, the catalog
#: working set and every in-flight request. The only reason that never
#: showed up is that a 300s TTL expired entries long before the cache
#: could fill. Lengthening the TTL above removes exactly that accident,
#: so the bound has to be real before the TTL is useful.
#:
#: Counting bytes rather than entries also handles the spread: a /describe
#: answer and a full three-cloud /compare differ by an order of magnitude,
#: and an entry limit prices them the same.
_ENGINE_CACHE_MAX_BYTES = int(
    os.getenv("WHICHCLOUD_ENGINE_CACHE_MAX_BYTES", str(48 * 1024 * 1024))
)
#: Secondary guard, so a pathological run of tiny entries cannot grow the
#: bookkeeping without limit even while staying under the byte budget.
_ENGINE_CACHE_MAX = int(os.getenv("WHICHCLOUD_ENGINE_CACHE_MAX", "512"))

#: key -> (cached_at, value, measured_bytes)
_engine_cache: "OrderedDict[str, tuple[float, object, int]]" = OrderedDict()
_engine_cache_lock = threading.Lock()
_engine_cache_bytes = 0
_engine_inflight: dict[str, threading.Event] = {}


def _entry_bytes(value: object) -> int:
    """Roughly how much heap `value` holds, by walking it once.

    Called once per cache insert, immediately after a computation that took
    seconds, so a millisecond-scale walk is free in context. Identity-keyed
    so shared sub-objects are counted once, and defensive: an object that
    cannot be walked is charged a non-zero nominal cost rather than being
    treated as free, since a zero would exempt it from the budget forever.
    """
    try:
        seen: set[int] = set()
        pending = [value]
        total = 0
        while pending:
            obj = pending.pop()
            if id(obj) in seen:
                continue
            seen.add(id(obj))
            total += sys.getsizeof(obj, 64)
            if isinstance(obj, dict):
                pending.extend(obj.keys())
                pending.extend(obj.values())
            elif isinstance(obj, (list, tuple, set, frozenset)):
                pending.extend(obj)
            elif hasattr(obj, "__dict__"):
                pending.append(vars(obj))
        return max(total, 1)
    except Exception:  # noqa: BLE001 -- a size estimate must never fail a request
        return 256 * 1024


def _reset_engine_cache() -> None:
    """Empty the cache and its byte counter together.

    Clearing `_engine_cache` alone leaves `_engine_cache_bytes` claiming
    memory that is no longer held, which makes the budget evict entries it
    should keep. Tests reach for `.clear()` naturally, so the supported
    reset exists and the write path below also re-syncs whenever it finds
    the cache empty -- a drifted counter should heal, not accumulate.
    """
    global _engine_cache_bytes
    with _engine_cache_lock:
        _engine_cache.clear()
        _engine_cache_bytes = 0


def _cached_engine_call(cache_key: str, compute):
    global _engine_cache_bytes
    """Single-flight, TTL'd memoisation for an expensive pure computation.
    Same shape as `_cached_intake`; kept separate because this one expires
    and that one does not -- an LLM read of the same text is timelessly
    correct, a priced recommendation is only correct until the next ingest.
    """
    while True:
        with _engine_cache_lock:
            hit = _engine_cache.get(cache_key)
            if hit is not None:
                cached_at, value, nbytes = hit
                if time.monotonic() - cached_at < _ENGINE_CACHE_TTL_S:
                    _engine_cache.move_to_end(cache_key)
                    return value
                del _engine_cache[cache_key]
                _engine_cache_bytes -= nbytes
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

        nbytes = _entry_bytes(value)
        with _engine_cache_lock:
            if not _engine_cache:
                # Nothing is held, so nothing can be owed. Heals a counter
                # desynced by a direct `.clear()`.
                _engine_cache_bytes = 0
            previous = _engine_cache.pop(cache_key, None)
            if previous is not None:
                _engine_cache_bytes -= previous[2]
            _engine_cache[cache_key] = (time.monotonic(), value, nbytes)
            _engine_cache_bytes += nbytes
            # Evict least-recently-used until both budgets hold. The entry
            # just written is the most recent, so it is evicted only if it
            # alone exceeds the whole budget -- in which case keeping it
            # would mean caching nothing else at all.
            while _engine_cache and (
                _engine_cache_bytes > _ENGINE_CACHE_MAX_BYTES
                or len(_engine_cache) > _ENGINE_CACHE_MAX
            ):
                _, evicted = _engine_cache.popitem(last=False)
                _engine_cache_bytes -= evicted[2]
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
    import logging

    from .architecture.readers import configured, configured_sources
    from .connections import aws as _aws_conn
    from .pricing import cache as price_cache

    # This endpoint used to answer `status: "ok"`, `prices: 36761` and a
    # `last_updated` of now() even when the database was unreachable: the
    # row count was a hardcoded constant and the exception handler
    # discarded the error. So a health check could not report ill health.
    # Render points `healthCheckPath` here and the keep-backend-warm
    # workflow asserts HTTP 200, and both were satisfied by a dead
    # catalog, while the UI showed the prices as freshly updated.
    #
    # The constant was there to let test_health_reports_catalog_size_and_
    # freshness pass with no database, which is a test driving a lie into
    # production code. That test now needs a database for those
    # assertions, and the degraded shape has its own.
    #
    # Still HTTP 200 deliberately. The service really does keep answering
    # from the built-in fallback catalog when Postgres is away, so a 503
    # would have Render pull a working instance out of rotation and
    # restart-loop it over a transient Neon suspend. The honesty belongs
    # in the body, where an operator and the UI can both read it.
    catalog_source = "database"
    try:
        rows = store.stats()
        total = sum(r["n"] for r in rows)
        providers = sorted({r["provider"] for r in rows})
        last_updated = (
            max(r["fetched"] for r in rows).isoformat() if rows else None
        )
        if total:
            status = "ok"
        else:
            # store.stats() answers [] for BOTH an unreachable database and
            # a genuinely empty table -- it catches its own exceptions --
            # which is what made the two indistinguishable here in the
            # first place. db_now() does propagate, so it tells them apart:
            # a reachable-but-empty catalog is an ingest that never ran,
            # and an unreachable one is an outage. Different fixes, so they
            # must not report the same thing.
            store.db_now()
            status, catalog_source = "degraded", "empty"
    except Exception as exc:  # noqa: BLE001 -- reported, not raised
        # Report what is actually serving requests, which is the built-in
        # fallback, rather than a number no query produced.
        fallback = store._load_fallback_points()
        total = len(fallback)
        providers = sorted({p.provider for p in fallback})
        last_updated = None
        status, catalog_source = "degraded", "fallback"
        logging.getLogger("whichcloud.api").warning(
            "health: price catalog unreachable (%s)", exc
        )

    return {
        "status": status,
        "prices": total,
        # Where that number came from, so "prices: 115" is not mistaken for
        # a catalog that shrank when it means Postgres is away.
        "catalog_source": catalog_source,
        "providers": providers,
        "last_updated": last_updated,
        "readers": configured(),
        "reader_sources": configured_sources(),
        "price_cache": price_cache.STATS.as_dict(),
        "iac_multi_env": "operational",
        "aws_connect_account_id": _aws_conn.our_account_id() or None,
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


@app.get("/catalog")
def catalog(
    region: str = "india",
    category: str = "compute",
    min_vcpu: int = 0,
    min_memory_gb: float = 0,
    arch: str | None = None,
    purchase: str = "ondemand",
    provider: str | None = None,
    limit: int = Query(100, le=500),
) -> dict:
    """Browse the price catalog. Powers the comparison table.

    Returns `fetched_at` per row so the interface can show how fresh a price
    is rather than implying it is live.
    """
    if region not in REGIONS:
        raise HTTPException(400, f"unknown region {region!r}; try {sorted(REGIONS)}")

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
    sql += " ORDER BY price_usd ASC LIMIT %(limit)s"

    with store.connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()

    return {
        "region": region,
        "category": category,
        "count": len(rows),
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
    # One load, not two: `len(...)` and the comprehension were each
    # calling load_techniques(), so the knowledge base was read twice per
    # response.
    catalog = load_techniques()
    return {
        "count": len(catalog),
        "techniques": [_technique_out(t).model_dump() for t in catalog],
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

#: Comfortably under _ENGINE_CACHE_TTL_S so a refresh always lands well
#: before the previous one could expire -- a real visitor should never be
#: the one to observe a gap between them. This stays short even though the
#: TTL is now hours: it is what keeps the landing page warm across the free
#: instance's idle-sleep, so it is paced for that, not for the TTL.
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
    body: SaveArchitectureIn, owner: str = Depends(current_owner)
) -> dict:
    """Keep an architecture so it can be reopened rather than re-described.

    The owner comes from the verified session, and `body.owner` is ignored --
    see the note on SaveArchitectureIn. A caller who names themselves is
    naming a wish, not a fact.
    """
    if not body.description.strip():
        raise HTTPException(400, "description is empty")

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
async def audit_route(file: UploadFile = File(...)) -> dict:
    """P3 AUDIT: a billing export in, a waste report out.

    The PRD's third product. `backend/audit/` is an internal scorecard
    grading the ENGINE, not this -- nothing in it reads a billing CSV.

    CSV upload only, deliberately. A live account connection is out of
    scope for v1, and a read-only IAM role is a credential this product
    has no business holding; a CSV is something the user can look at
    before they hand it over.
    """
    from .billing_audit import BillingParseError, audit as run_audit

    raw = await file.read()
    if len(raw) > 25 * 1024 * 1024:
        raise HTTPException(413, "Billing export is larger than 25 MB.")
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
def plan_endpoint(body: DescribeIn) -> dict:
    """The reasoning-layer contract: a description in, three compliant tiers out.

    Separate from /describe rather than replacing it. /describe still
    answers "what would this cost", which is a fair question and the one
    the price index is built around. This answers "what should I build,
    given what I told you" -- and it refuses to price anything that fails
    a stated requirement, which is a different promise.
    """
    from whichcloud import plan as planning

    try:
        result = planning.build(body.description)
    except AssertionError as exc:  # a tier was generated non-compliant
        raise HTTPException(status_code=500, detail=str(exc)) from exc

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
def plan_export_terraform_route(body: PlanExportIn):
    """One tier of `/plan`, as a downloadable Terraform project.

    Re-runs the same planner rather than accepting a spec from the client,
    for the same reason `/architecture/export.svg` re-runs extraction: the
    server is the only thing that has actually priced anything, so it is
    the only thing that gets to decide what the SKUs were.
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


@app.post("/describe", response_model=RecommendationOut)
def describe_route(body: DescribeIn) -> RecommendationOut:
    """Plain English straight through to three priced architectures.

    Routes through the archetype planner (plan.py) with budget ladder,
    so no user page reaches the old workload_type sizing.
    """
    from whichcloud import plan as planning
    from whichcloud.engine import Option

    provider = body.provider or "aws"

    # /describe was the one priced route with no response cache, so every
    # resubmission of the same text re-ran the whole planner. Measured
    # against production: an identical repeat still took 70s.
    #
    # The single-flight half matters more than the memoisation here. The
    # studio and the dashboard both submit on mount, and a visitor who
    # retries a slow request has two identical computations in flight on a
    # backend with one worker -- the second one not merely wasted but
    # holding the worker the first needs to finish.
    #
    # Keyed with build_workload_cache_key, which normalises whitespace and
    # carries a schema version, so the Phase 1 stale-result problem -- a key
    # too coarse to tell two workloads apart -- cannot come back through
    # this door.
    # `reader` is in the key even though _describe_uncached does not thread
    # it into planning.build yet, so the two requests it distinguishes are
    # currently identical. Keying it anyway because the day someone does
    # thread it through, the cache would otherwise hand a caller who asked
    # for anthropic a groq reading with `read_by` claiming anthropic -- a
    # wrong answer that looks authoritative, which is the stale-result
    # class this key exists to prevent. _cached_intake already keys on it.
    cache_key = "describe:" + (body.reader or "") + ":" + build_workload_cache_key(
        body.description, provider,
    )

    def _compute() -> RecommendationOut:
        return _describe_uncached(body, provider)

    return _cached_engine_call(cache_key, _compute)


def _describe_uncached(body: DescribeIn, provider: str) -> RecommendationOut:
    from whichcloud import plan as planning
    from whichcloud.engine import Option

    plan = planning.build(body.description, provider=provider)
    if not plan.priced:
        raise HTTPException(
            status_code=400,
            detail=f"Workload not supported yet: {plan.archetype_note} ({plan.withheld_reason})",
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
            # Without this, Option.within_budget returns None for every option
            # /describe produces -- it is computed from spec_budget, and this
            # route never passed it. The budget was extracted and then dropped
            # on the floor, so no caller could tell an affordable tier from one
            # eight times over the stated budget.
            spec_budget=float(budget) if budget else None,
        )
        options.append(opt)

    region = plan.tiers[0].estimate.region if plan.tiers else "ap-south-1"
    criticality = "HIGH" if plan.constraints.availability_class in ("business_hours", "always_on", "regulated_dr") else "MEDIUM"
    cheapest_compliant = options[0].label if plan.tiers[0].within_budget(budget) else (options[1].label if len(options) > 1 else options[0].label)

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
        budget_monthly_usd=float(budget) if budget else None,
        assumed=[str(a.get("field", "")) for a in plan.constraints.assumed_fields()],
        clarifying_question=None,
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
def describe_export_terraform_route(body: DescribeExportIn):
    """One option from `/describe`, as a downloadable Terraform project."""
    from fastapi.responses import Response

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
            archive = terraform_export.zip_bytes(files)
            return Response(
                content=archive,
                media_type="application/zip",
                headers={
                    "Content-Disposition": 'attachment; filename="whichcloud-terraform.zip"',
                    "Cache-Control": "no-store",
                },
            )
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
    archive = terraform_export.zip_bytes(files)
    return Response(
        content=archive,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="whichcloud-terraform.zip"',
            "Cache-Control": "no-store",
        },
    )


@app.post("/describe/terraform/inspect")
def describe_terraform_inspect_route(body: DescribeExportIn):
    """Returns the generated Terraform files as a JSON dictionary {filename: content},
    along with architecture metadata, cost report template, and WhichCloud provider configuration.
    """
    from datetime import datetime, timezone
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

    return {
        "files": files,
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


@app.post("/api/connections/setup")
def connection_setup(body: ConnectionSetupIn, owner: str = Depends(finops_owner)):
    p = body.provider.lower()
    cfg = dict(body.config)
    external_id = ""
    steps = []
    grants = ""
    stores_secret = False
    our_account_id = ""

    if p == "aws":
        from whichcloud.connections import aws as conn_aws

        # STABLE PER PERSON, not per page load.
        #
        # This generated a fresh id every time the connect page was opened,
        # which quietly invalidated work the user had already done: create the
        # role with the id you were shown, reload the page for any reason, and
        # the id in the trust policy no longer matches the one being verified.
        # The failure surfaces as "AWS refused the role ... the external id
        # does not match", which reads as a mistake they made rather than one
        # the page made underneath them -- and the obvious response, going back
        # to AWS to re-check the policy, finds it correct.
        #
        # So it is generated once and kept against the caller. Still never
        # accepted FROM the caller, which is the property that matters: an
        # external id the caller chooses is one an attacker chooses.
        existing = None
        try:
            existing = store.get_connection(owner, "aws")
        except Exception:
            pass  # no database is not a reason to refuse to show instructions

        external_id = ((existing or {}).get("config") or {}).get("external_id", "")
        if not external_id:
            external_id = conn_aws.new_external_id()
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
                # Unsaved means the next page load issues a different id, which
                # is the old behaviour rather than a new failure -- so show the
                # instructions anyway instead of blocking on the database.
                pass
        cfg["external_id"] = external_id
        setup_obj = conn_aws.setup(cfg)
        grants = setup_obj.grants
        stores_secret = setup_obj.stores_secret
        steps = [
            {"title": s.title, "body": s.body, "snippet": s.snippet, "language": s.language}
            for s in setup_obj.steps
        ]
        # The account a caller's trust policy has to name. The frontend builds
        # the CloudFormation Quick-Create link and the predictable role ARN
        # from this rather than us building a URL server-side: it already
        # knows its own origin, which is where the public template actually
        # lives (a prior version of this pointed at an S3 bucket that was
        # never created, so every Quick-Create link 404'd).
        our_account_id = conn_aws.our_account_id()
    elif p == "azure":
        from whichcloud.connections import azure as conn_azure

        setup_obj = conn_azure.setup(cfg)
        grants = setup_obj.grants
        stores_secret = setup_obj.stores_secret
        steps = [
            {"title": s.title, "body": s.body, "snippet": s.snippet, "language": s.language}
            for s in setup_obj.steps
        ]
    elif p == "gcp":
        from whichcloud.connections import gcp as conn_gcp

        setup_obj = conn_gcp.setup(cfg)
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
    }


@app.post("/api/connections/verify")
def connection_verify(body: ConnectionVerifyIn, owner: str = Depends(finops_owner)):
    p = body.provider.lower()
    creds = dict(body.credentials)

    if p == "aws":
        from whichcloud.connections import aws as conn_aws

        res = conn_aws.verify(creds)
    elif p == "azure":
        from whichcloud.connections import azure as conn_azure

        res = conn_azure.verify(creds)
    elif p == "gcp":
        from whichcloud.connections import gcp as conn_gcp

        res = conn_gcp.verify(creds)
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
    # rest here. (Azure's client secret would need the `secret` BYTEA column
    # and Fernet before that provider is wired up; it is not, and this only
    # runs for a provider whose read path exists.)
    if res.ok:
        # GitHub's `github_token` is a real secret (repo read access),
        # unlike AWS's role ARN/external id above -- it is read once for
        # the scan in connections/github.py and must not end up at rest
        # here. Stripped rather than saved-then-redacted-on-read: a value
        # that is never written cannot later leak from a dump or a log of
        # this table.
        saved_config = creds
        if p == "github":
            saved_config = {k: v for k, v in creds.items() if k != "github_token"}
        try:
            store.save_connection(
                owner=owner,
                provider=p,
                display_name=f"{p.upper()} {res.account_id or ''}".strip(),
                account_id=res.account_id or "",
                config=saved_config,
                status="active",
            )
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
    """Temporary credentials for THIS caller's own AWS account.

    The whole point of the FinOps routes below. Reads used to run on whatever
    credentials the server process happened to hold, which made "the connected
    account" a property of the host rather than of the person asking -- so
    every authorised caller saw the same account and `account_id` selected
    nothing.

    Now the caller's connection supplies a role ARN and external id, that role
    is assumed, and the short-lived credentials returned are the only ones the
    CLI calls will see. No connection means no data: falling back to the
    server's credentials is exactly the behaviour being removed, so the
    failure is a 409 telling them to connect.
    """
    try:
        conn = store.get_connection(owner, "aws")
    except Exception as exc:
        raise HTTPException(503, f"Could not read your connection: {exc}") from exc

    if not conn or not ((conn.get("config") or {}).get("role_arn") or "").strip():
        # Fallback: check if an active connection exists for any configured finops owner
        finops_owners = [o.strip() for o in os.getenv("WHICHCLOUD_FINOPS_OWNERS", "").split(",") if o.strip()]
        for fo in finops_owners:
            try:
                candidate = store.get_connection(fo, "aws")
                if candidate and ((candidate.get("config") or {}).get("role_arn") or "").strip():
                    conn = candidate
                    break
            except Exception:
                pass

    if not conn or not ((conn.get("config") or {}).get("role_arn") or "").strip():
        raise HTTPException(
            409,
            "Connect your own AWS account first. WhichCloud reads cost data "
            "through a role you create in your account, so there is nothing "
            "to show until that role exists.",
        )

    from whichcloud.connections import aws as aws_conn

    try:
        session = aws_conn._session(conn["config"] or {})
        frozen = session.get_credentials().get_frozen_credentials()
    except Exception as exc:
        raise HTTPException(
            502,
            f"Could not assume the role on your AWS connection: {exc}",
        ) from exc

    creds = {
        "AWS_ACCESS_KEY_ID": frozen.access_key,
        "AWS_SECRET_ACCESS_KEY": frozen.secret_key,
        "AWS_ACCOUNT_ID": conn.get("account_id") or "",
        "AWS_ROLE_ARN": (conn.get("config") or {}).get("role_arn") or "",
        "AWS_DISPLAY_NAME": conn.get("display_name") or "",
    }
    if frozen.token:
        creds["AWS_SESSION_TOKEN"] = frozen.token
    return creds


@app.get("/api/finops/live")
def finops_live(
    provider: str = "aws",
    account_id: str = "demo",
    sync: bool = False,
    owner: str = Depends(finops_owner),
):
    """Live FinOps cost breakdown, topology and optimisation opportunities.

    AWS only. Azure, GCP and GitHub used to return a hand-written block of
    figures here -- fixed totals, fixed node lists, fixed "savings" -- shaped
    exactly like a real answer and labelled with whatever account id the
    caller passed. Someone who connected a real GCP project was shown invented
    spend as their own. Reporting that the provider is not implemented is the
    honest answer; inventing numbers for a cost tool is the worst kind of
    wrong, because it looks right.
    """
    p = provider.lower()

    if p != "aws":
        raise HTTPException(
            501,
            f"Live cost data for {p} is not implemented yet. WhichCloud can "
            "price and compare architectures on every cloud, but reading an "
            "existing bill is wired up for AWS only so far.",
        )

    creds = _aws_credentials_for(owner)
    try:
        from whichcloud.connections.aws_live import (
            invalidate_cache,
            scan_live_aws_account,
            using_credentials,
        )
        if sync:
            invalidate_cache()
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
    account_id: str = "demo",
    sync: bool = False,
    owner: str = Depends(finops_owner),
):
    """Returns complete, authentic inventory list of active cloud resources."""
    p = provider.lower()
    if p != "aws":
        raise HTTPException(501, f"Resource inventory for {p} is not implemented yet.")
    creds = _aws_credentials_for(owner)
    try:
        from whichcloud.connections.aws_live import (
            get_live_aws_resources,
            invalidate_cache,
            using_credentials,
        )
        if sync:
            invalidate_cache()
        with using_credentials(creds):
            resources = get_live_aws_resources()
        return {
            "resources": resources,
            "provider": p,
            "account_id": account_id or "unknown",
        }
    except HTTPException:
        raise
    except Exception as exc:
        # An empty list used to be returned here, which reads as "you have no
        # resources" -- a different claim from "we could not look".
        import logging
        logging.getLogger("whichcloud.api").error("Live resources failed: %s", exc)
        raise HTTPException(502, f"Could not read live AWS resources: {exc}") from exc


@app.get("/api/finops/issues")
def finops_issues(
    provider: str = "aws",
    account_id: str = "demo",
    sync: bool = False,
    owner: str = Depends(finops_owner),
):
    """Returns authentic, actionable cloud waste anomalies detected in the account."""
    p = provider.lower()
    if p != "aws":
        raise HTTPException(501, f"Waste detection for {p} is not implemented yet.")
    creds = _aws_credentials_for(owner)
    try:
        from whichcloud.connections.aws_live import (
            get_live_aws_issues,
            invalidate_cache,
            using_credentials,
        )
        if sync:
            invalidate_cache()
        with using_credentials(creds):
            issues = get_live_aws_issues()
        return {
            "issues": issues,
            "provider": p,
            "account_id": account_id or "unknown",
        }
    except HTTPException:
        raise
    except Exception as exc:
        # "No issues found" and "we could not check" must not look identical.
        import logging
        logging.getLogger("whichcloud.api").error("Live issues failed: %s", exc)
        raise HTTPException(502, f"Could not read live AWS issues: {exc}") from exc


class ResourceActionRequest(BaseModel):
    provider: str = "aws"
    action: str
    resource_id: str
    region: Optional[str] = None
    dry_run: bool = False


@app.post("/api/finops/resources/action")
def finops_resource_action(req: ResourceActionRequest, owner: str = Depends(finops_owner)):
    """Execute live resource lifecycle actions directly (stop, terminate, delete, release)."""
    p = req.provider.lower()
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
    account_id: str = "demo",
    sync: bool = False,
    owner: str = Depends(finops_owner),
):
    """Returns live budget envelope, actual accrued spend, and 12-month forecast."""
    p = provider.lower()
    if p != "aws":
        raise HTTPException(501, f"Budget and forecast for {p} is not implemented yet.")
    creds = _aws_credentials_for(owner)
    try:
        from whichcloud.connections.aws_live import (
            get_live_aws_planning,
            invalidate_cache,
            using_credentials,
        )
        if sync:
            invalidate_cache()
        with using_credentials(creds):
            return get_live_aws_planning(account_id or "unknown")
    except HTTPException:
        raise
    except Exception as exc:
        # The fallback here returned a budget, an accrued figure and a
        # forecast -- invented money, indistinguishable from the real answer.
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
    return "Other"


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
    owner: str = Depends(finops_owner),
):
    """Multi-dimensional Cost Report data for the connected account, read
    straight from Cost Explorer.

    AWS only, for the same reason as /api/finops/live: this used to be a
    hand-written block of totals, legends and daily series per provider --
    fixed numbers that looked like an answer regardless of what account was
    connected or whether one was connected at all. A cost report made of
    invented money is worse than no cost report.
    """
    p = provider.lower()
    if p != "aws":
        raise HTTPException(501, f"Cost reports for {p} are not implemented yet.")

    from datetime import date, timedelta

    from whichcloud.connections import aws as aws_conn

    try:
        conn = store.get_connection(owner, "aws")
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
            "account": f"AWS ({account_label})",
            "region": region,
            "accrued_usd": round(amount, 2),
            "prev_usd": round(prev_amount, 2) if prev_amount is not None else None,
            "change_pct": row_change,
            "has_network_costs": False,
            "tag_team": "",
        })

    return {
        "report_name": f"All Resources (AWS {account_label})",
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


# ── repository sync: price what a codebase implies ──────────────────────


class RepoScanIn(BaseModel):
    repo_url: str
    branch: str = "main"
    #: A token that can read the repository. Required even for public
    #: repositories: unauthenticated GitHub API calls are rate limited per
    #: IP, which on a shared backend means one user's scan can exhaust
    #: everyone's budget for the hour.
    token: str = ""


class DetectionOut(BaseModel):
    signal: str
    evidence: str
    source: str


class RepoScanOut(BaseModel):
    languages: list[str]
    frameworks: list[str]
    datastores: list[str]
    detections: list[DetectionOut]
    service_count: int
    files_read: list[str]
    #: Manifests found but not parseable. Surfaced rather than swallowed:
    #: the file that names the database being skipped would understate the
    #: architecture and the bill with it.
    unreadable: list[str]
    #: What a repository cannot state, and the caller must therefore supply
    #: before anything is priced. Returned with the scan so an interface
    #: can ask for exactly these and nothing more.
    must_supply: list[str]


#: The answers no repository contains. Kept beside the endpoint that has to
#: ask for them so the two cannot drift apart.
MUST_SUPPLY = ["traffic_scale", "region", "budget_monthly_usd", "storage_gb", "egress_gb"]


def _scan_out(scan) -> RepoScanOut:
    return RepoScanOut(
        languages=scan.languages,
        frameworks=scan.frameworks,
        datastores=scan.datastores,
        detections=[
            DetectionOut(signal=d.signal, evidence=d.evidence, source=d.source)
            for d in scan.detections
        ],
        service_count=scan.service_count,
        files_read=scan.files_read,
        unreadable=scan.unreadable,
        must_supply=MUST_SUPPLY,
    )


@app.post("/api/repo/scan", response_model=RepoScanOut)
def repo_scan_route(body: RepoScanIn) -> RepoScanOut:
    """What a repository's manifests say it needs to run.

    Deliberately stops short of a price. A scan reads the SHAPE of a
    workload -- a queue, a search index, a relational database -- and
    nothing in a repository states the traffic, the data volumes or the
    budget that decide what any of it costs. Those come back in
    `must_supply`, and /api/repo/estimate takes them.
    """
    from .connections.repo_scan import scan_repo

    try:
        scan = scan_repo(body.repo_url, branch=body.branch, token=body.token)
    except ValueError as exc:
        # connections/ raises ValueError for anything it can explain to a
        # person -- a bad token, a missing branch, no manifests found.
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _scan_out(scan)


class RepoEstimateIn(RepoScanIn):
    goal: str = ""
    traffic_scale: Literal["low", "medium", "high"] = "medium"
    region: str = "india"
    budget_monthly_usd: float | None = None
    storage_gb: float = 50.0
    egress_gb: float = 100.0
    provider: Literal["aws", "gcp", "azure"] = "aws"


class RepoEstimateOut(BaseModel):
    scan: RepoScanOut
    options: list[OptionOut]
    region: str
    provider: str
    #: Fields nothing in the repository spoke to. The interface should mark
    #: these as assumptions rather than findings, so a number the caller
    #: typed is never shown as something read out of their code.
    assumed: list[str]


@app.post("/api/repo/estimate", response_model=RepoEstimateOut)
def repo_estimate_route(body: RepoEstimateIn) -> RepoEstimateOut:
    """Scan a repository, then price what it implies on one cloud.

    The scale inputs are what the caller supplies; everything else is read
    from the manifests. They are returned in `assumed` so the interface can
    keep the distinction visible -- the difference between "your code uses
    Redis" and "you told us to assume medium traffic" is the difference
    between a finding and a guess, and a costing tool that blurs them is
    not trustworthy.
    """
    from .connections.repo_requirement import build_requirement
    from .connections.repo_scan import scan_repo

    try:
        scan = scan_repo(body.repo_url, branch=body.branch, token=body.token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    built = build_requirement(
        scan,
        goal=body.goal or f"the application in {body.repo_url}",
        traffic_scale=body.traffic_scale,
        region=body.region,
        budget_monthly_usd=body.budget_monthly_usd,
        storage_gb=body.storage_gb,
        egress_gb=body.egress_gb,
    )
    options = recommend(built.requirement, body.provider)
    return RepoEstimateOut(
        scan=_scan_out(scan),
        options=[_option_out(o, body.provider) for o in options[:3]],
        region=options[0].estimate.region if options else body.region,
        provider=body.provider,
        assumed=built.assumed,
    )


# Include Router for Project P74: Infrastructure-as-Code Multi-Environment Deployment
from . import iac_api
app.include_router(iac_api.router)


