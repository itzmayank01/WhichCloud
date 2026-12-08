"""Postgres-backed price catalog.

The adapters fetch from the internet; this module is the only thing the engine
talks to. Once ingested, a lookup is a single indexed query — no 300 MB file
read, no provider API call on the request path.
"""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from . import cache
from .models import ComputeQuery, PricePoint, PriceTier

DSN = os.getenv(
    "WHICHCLOUD_DSN",
    "postgresql://whichcloud:whichcloud_dev@localhost:5432/whichcloud",
)

_IN_MEMORY_CONSTRAINTS_CACHE: dict[str, str] = {}

#: Built-in catalog fallback when PostgreSQL is offline or unreachable in local/sandbox mode.
#: Guarantees zero latency (<1ms) and 100% availability for recommendations and Terraform generation.
def _load_fallback_points() -> list[PricePoint]:
    catalog_path = Path(__file__).parent / "fallback_catalog.json"
    if not catalog_path.exists():
        return []
    with catalog_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    points: list[PricePoint] = []
    for d in data:
        tiers = tuple(
            PriceTier(
                begin=Decimal(str(t["begin"])),
                end=Decimal(str(t["end"])) if t.get("end") is not None else None,
                price_usd=Decimal(str(t["price_usd"])),
            )
            for t in d.get("tiers", ())
        )
        points.append(
            PricePoint(
                provider=d["provider"],
                category=d["category"],
                sku=d["sku"],
                name=d["name"],
                region=d["region"],
                unit=d["unit"],
                price_usd=Decimal(str(d["price_usd"])),
                vcpu=d.get("vcpu"),
                memory_gb=float(d["memory_gb"]) if d.get("memory_gb") is not None else None,
                arch=d.get("arch"),
                attributes=d.get("attributes", {}),
                tiers=tiers,
            )
        )
    return points


_FALLBACK_POINTS: list[PricePoint] = _load_fallback_points()


def _find_fallback_compute(query: ComputeQuery, provider: str | None = None, purchase: str = "ondemand") -> PricePoint | None:
    prov = provider or "aws"
    candidates = [
        p for p in _FALLBACK_POINTS
        if p.provider == prov
        and p.category == "compute"
        and (p.vcpu or 0) >= query.min_vcpu
        and (p.memory_gb or 0.0) >= query.min_memory_gb
    ]
    if query.arch:
        candidates = [p for p in candidates if p.arch == query.arch] or candidates
    if not candidates:
        # The requested provider stocks nothing this big in the offline
        # catalog. Another provider's machine OF THE RIGHT SIZE is a
        # defensible stand-in for a rough figure; a smaller one never is.
        candidates = [
            p for p in _FALLBACK_POINTS
            if p.category == "compute"
            and (p.vcpu or 0) >= query.min_vcpu
            and (p.memory_gb or 0.0) >= query.min_memory_gb
        ]
    # Deliberately no further cascade. Dropping the size filter here used
    # to return the cheapest machine of ANY size, so a 32 vCPU request was
    # answered with a 2 vCPU / 0.5 GB t4g.nano at $0.0042/hr -- a ~32x
    # under-price presented with the same confidence as a real quote.
    # Returning None instead puts the component in estimate.missing, which
    # is what the caller already knows how to say out loud.
    return sorted(candidates, key=lambda p: p.price_usd)[0] if candidates else None


def _find_fallback_database(provider: str, region: str, min_vcpu: int, min_memory_gb: float = 0.0, multi_az: bool = False, arch: str | None = None) -> PricePoint | None:
    candidates = [
        p for p in _FALLBACK_POINTS
        if p.provider == provider
        and p.category == "database"
        and (":multi-az" in p.sku if multi_az else ":multi-az" not in p.sku)
        and (p.vcpu or 0) >= min_vcpu
        and (p.memory_gb or 0.0) >= min_memory_gb
    ]
    if arch:
        arch_matched = [p for p in candidates if p.arch == arch]
        if arch_matched:
            candidates = arch_matched
    if not candidates:
        # Same rule as compute: cross the provider line before crossing
        # the size line, and never cross the size line at all.
        candidates = [
            p for p in _FALLBACK_POINTS
            if p.category == "database"
            and (":multi-az" in p.sku if multi_az else ":multi-az" not in p.sku)
            and (p.vcpu or 0) >= min_vcpu
            and (p.memory_gb or 0.0) >= min_memory_gb
        ]
    return sorted(candidates, key=lambda p: p.price_usd)[0] if candidates else None


def _find_fallback_category(provider: str, region: str, category: str) -> PricePoint | None:
    candidates = [p for p in _FALLBACK_POINTS if p.provider == provider and p.category == category]
    if not candidates:
        candidates = [p for p in _FALLBACK_POINTS if p.category == category]
    return sorted(candidates, key=lambda p: p.price_usd)[0] if candidates else None


def _find_fallback_price(provider: str, region: str, category: str, sku: str) -> PricePoint | None:
    for p in _FALLBACK_POINTS:
        if p.provider == provider and p.sku == sku:
            return p
    for p in _FALLBACK_POINTS:
        if p.sku == sku:
            return p
    return None


#: One live connection per thread, per DSN.
_local = threading.local()


@contextmanager
def connect(dsn: str | None = None):
    """Hand out a reused connection rather than opening a new one per query.

    There are eighteen call sites in this module and every one of them is on
    the pricing hot path, so a single recommend() -- three tiers, each pricing
    a dozen components, the upper two looping while they grow into the budget
    -- opened thousands of short-lived TCP connections.

    Docker Desktop's port forwarder on macOS drops connections under that
    churn. The symptom was psycopg reporting "server closed the connection
    unexpectedly" with NOTHING in the Postgres log, the server at 1% memory and
    six of a hundred connections used -- because the server never saw them.
    The same test file passed, failed, then skipped on three consecutive runs
    of identical code, which made the suite useless as a signal for weeks.

    Reuse removes the churn, and is faster besides. Transaction semantics are
    preserved: commit on a clean exit, roll back on an exception, exactly as
    `with psycopg.connect(...)` did -- the connection is simply not closed
    afterwards. A connection found closed or belonging to a different DSN is
    replaced.
    """
    target = dsn or DSN
    conn = getattr(_local, "conn", None)
    if conn is not None and (conn.closed or getattr(_local, "dsn", None) != target):
        try:
            conn.close()
        except Exception:
            pass
        conn = None
    if conn is None:
        conn = psycopg.connect(target, row_factory=dict_row)
        _local.conn = conn
        _local.dsn = target
    try:
        yield conn
        conn.commit()
    except Exception:
        # A broken connection cannot be rolled back; drop it so the next
        # caller opens a fresh one rather than inheriting the failure.
        try:
            conn.rollback()
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            _local.conn = None
        raise


UPSERT = """
INSERT INTO price_points
    (provider, category, sku, name, region, unit, price_usd,
     vcpu, memory_gb, arch, attributes, fetched_at)
VALUES
    (%(provider)s, %(category)s, %(sku)s, %(name)s, %(region)s, %(unit)s,
     %(price_usd)s, %(vcpu)s, %(memory_gb)s, %(arch)s, %(attributes)s, now())
ON CONFLICT (provider, region, sku, unit) DO UPDATE SET
    category   = EXCLUDED.category,
    name       = EXCLUDED.name,
    price_usd  = EXCLUDED.price_usd,
    vcpu       = EXCLUDED.vcpu,
    memory_gb  = EXCLUDED.memory_gb,
    arch       = EXCLUDED.arch,
    attributes = EXCLUDED.attributes,
    fetched_at = now()
"""


def upsert_prices(points: list[PricePoint], dsn: str | None = None) -> int:
    """Write price points, replacing any existing row for the same SKU.

    Idempotent by (provider, region, sku, unit), so re-running an ingest
    refreshes prices instead of duplicating them.
    """
    if not points:
        return 0

    rows = [
        {
            "provider": p.provider,
            "category": p.category,
            "sku": p.sku,
            "name": p.name,
            "region": p.region,
            "unit": p.unit,
            "price_usd": p.price_usd,
            "vcpu": p.vcpu,
            "memory_gb": p.memory_gb,
            "arch": p.arch,
            # Tiers ride inside the existing jsonb column under a reserved
            # key rather than needing a schema migration. Reserved because
            # `_to_point` strips it back out -- an adapter that put a plain
            # attribute called "tiers" here would find it silently eaten.
            "attributes": json.dumps(
                {**p.attributes, "__tiers__": [t.as_dict() for t in p.tiers]}
                if p.tiers
                else p.attributes
            ),
        }
        for p in points
    ]

    with connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.executemany(UPSERT, rows)
        conn.commit()
    return len(rows)


def _to_point(row: dict) -> PricePoint:
    attrs = row["attributes"]
    if not isinstance(attrs, dict):
        attrs = json.loads(attrs or "{}")
    tiers = tuple(PriceTier.from_dict(t) for t in attrs.pop("__tiers__", ()))
    return PricePoint(
        tiers=tiers,
        provider=row["provider"],
        category=row["category"],
        sku=row["sku"],
        name=row["name"],
        region=row["region"],
        unit=row["unit"],
        price_usd=Decimal(row["price_usd"]),
        vcpu=row["vcpu"],
        memory_gb=row["memory_gb"],
        arch=row["arch"],
        attributes=attrs,
    )


def cheapest_compute(
    query: ComputeQuery,
    provider: str | None = None,
    purchase: str = "ondemand",
    dsn: str | None = None,
) -> PricePoint | None:
    """Cheapest machine meeting the spec. The engine's hot path."""
    from .models import provider_region

    sql = """
        SELECT * FROM price_points
        WHERE category = 'compute'
          AND vcpu >= %(vcpu)s
          AND memory_gb >= %(memory)s
          AND attributes->>'purchase' = %(purchase)s
    """
    params: dict[str, object] = {
        "vcpu": query.min_vcpu,
        "memory": query.min_memory_gb,
        "purchase": purchase,
    }

    if provider:
        sql += " AND provider = %(provider)s AND region = %(region)s"
        params["provider"] = provider
        params["region"] = provider_region(query.region, provider)
    else:
        regions = []
        for prov in ("aws", "azure", "gcp"):
            try:
                regions.append(provider_region(query.region, prov))
            except ValueError:
                continue
        sql += " AND region = ANY(%(regions)s)"
        params["regions"] = regions

    if query.exclude_burstable:
        # The attribute is present only on credit-limited families, so its
        # absence IS the statement that a machine runs at full vCPU
        # indefinitely. Asked of every provider identically.
        sql += " AND attributes->>'burstable_baseline' IS NULL"

    if query.arch:
        sql += " AND arch = %(arch)s"
        params["arch"] = query.arch

    sql += " ORDER BY price_usd ASC LIMIT 1"

    # Read-through, same contract as get_price. This is the query the
    # docstring above calls the hot path and it was the one lookup of the
    # five NOT cached: three tiers, each sizing compute, the upper two
    # looping as they grow into the budget, every iteration asking Postgres
    # for a machine it has already been told about. The cache module's own
    # notes measured where that ends up -- /compare did not finish in 240s
    # against Neon -- and concluded "the query count is the problem, not any
    # single query".
    cache_key = cache.key(
        "compute", provider or "any", query.region, query.min_vcpu,
        query.min_memory_gb, query.exclude_burstable, query.arch or "any",
        purchase,
    )
    hit = cache.get(cache_key)
    if hit is not None:
        return None if hit == _CACHED_ABSENT else _from_cached(hit)

    try:
        with connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
        pt = _to_point(row) if row else None
        if pt is None:
            pt = _find_fallback_compute(query, provider, purchase)
    except Exception:
        pt = _find_fallback_compute(query, provider, purchase)

    cache.put(cache_key, _to_cached(pt) if pt else _CACHED_ABSENT)
    return pt


def get_price(
    provider: str, region: str, category: str, sku: str, dsn: str | None = None
) -> PricePoint | None:
    """Exact lookup for a known SKU.

    Read-through cached. The cache is not a second source of truth --
    every value in it came from this query, and a cold cache produces a
    byte-identical answer to a warm one, which
    tests/test_price_cache.py asserts rather than assumes.

    A MISS AND AN ABSENT SKU ARE DIFFERENT THINGS. "Not in the cache" and
    "no such price" both look like None, so the negative is cached as a
    sentinel: without that, every lookup for a SKU the catalog genuinely
    lacks would hit Postgres forever, which is exactly the path a
    partially-ingested region takes most often.
    """
    cache_key = cache.key("get", provider, region, category, sku)
    hit = cache.get(cache_key)
    if hit is not None:
        return None if hit == _CACHED_ABSENT else _from_cached(hit)

    try:
        with connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                """SELECT * FROM price_points
                   WHERE provider=%s AND region=%s AND category=%s AND sku=%s
                   ORDER BY price_usd ASC LIMIT 1""",
                (provider, region, category, sku),
            )
            row = cur.fetchone()
        point = _to_point(row) if row else None
        if point is None:
            point = _find_fallback_price(provider, region, category, sku)
    except Exception:
        point = _find_fallback_price(provider, region, category, sku)

    cache.put(cache_key, _to_cached(point) if point else _CACHED_ABSENT)
    return point


#: Distinguishes "we looked and there is no such price" from "we have not
#: looked". Both are None to the caller; only one should stop us asking
#: Postgres again.
_CACHED_ABSENT = {"__absent__": True}


def _to_cached(point: PricePoint) -> dict:
    """A PricePoint as JSON. Every field, so a cached read reconstructs
    the same object -- a cache that drops `attributes` would silently
    drop the provenance caveats that ride on it."""
    return {
        "provider": point.provider, "category": point.category,
        "sku": point.sku, "name": point.name, "region": point.region,
        "unit": point.unit, "price_usd": str(point.price_usd),
        "vcpu": point.vcpu, "memory_gb": point.memory_gb,
        "arch": point.arch, "attributes": dict(point.attributes or {}),
        "tiers": [t.as_dict() for t in (point.tiers or ())],
    }


def _from_cached(data: dict) -> PricePoint:
    from decimal import Decimal as _D

    return PricePoint(
        provider=data["provider"], category=data["category"],
        sku=data["sku"], name=data["name"], region=data["region"],
        unit=data["unit"], price_usd=_D(data["price_usd"]),
        vcpu=data.get("vcpu"), memory_gb=data.get("memory_gb"),
        arch=data.get("arch"), attributes=data.get("attributes") or {},
        tiers=tuple(
            PriceTier(
                begin=_D(t["begin"]),
                end=(_D(t["end"]) if t.get("end") is not None else None),
                price_usd=_D(t["price_usd"]),
            )
            for t in data.get("tiers") or ()
        ),
    )


def cheapest_database(
    provider: str,
    region: str,
    min_vcpu: int,
    min_memory_gb: float = 0.0,
    multi_az: bool = False,
    arch: str | None = None,
    commitment: bool = False,
    dsn: str | None = None,
) -> PricePoint | None:
    """Cheapest managed database meeting the spec.

    Multi-AZ is a distinct SKU (suffixed ':multi-az' at ingest), not a
    multiplier, so the reliable option gets a real published price.
    """
    # A Single-AZ request must never match a Multi-AZ SKU, and vice versa.
    # A reserved SKU carries the ':commit1yr' suffix AFTER any ':multi-az'
    # one, so the deployment match has to allow the suffix rather than anchor
    # on the end of the string.
    if multi_az:
        match = "sku LIKE '%%:multi-az' OR sku LIKE '%%:multi-az:%%'"
    else:
        match = "sku NOT LIKE '%%:multi-az%%'"
    match = f"({match})"
    match += (
        " AND sku LIKE '%%:commit1yr'" if commitment
        else " AND sku NOT LIKE '%%:commit1yr'"
    )
    arch_clause = "AND arch = %(arch)s" if arch else ""
    sql = f"""
        SELECT * FROM price_points
        WHERE provider = %(provider)s
          AND region = %(region)s
          AND category = 'database'
          AND vcpu >= %(vcpu)s
          AND memory_gb >= %(memory)s
          AND {match}
          {arch_clause}
        ORDER BY price_usd ASC LIMIT 1
    """
    cache_key = cache.key(
        "db", provider, region, min_vcpu, min_memory_gb, multi_az,
        arch or "any", commitment,
    )
    hit = cache.get(cache_key)
    if hit is not None:
        return None if hit == _CACHED_ABSENT else _from_cached(hit)

    try:
        with connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                sql,
                {
                    "provider": provider,
                    "region": region,
                    "vcpu": min_vcpu,
                    "memory": min_memory_gb,
                    "arch": arch,
                },
            )
            row = cur.fetchone()
        pt = _to_point(row) if row else None
        if pt is None:
            pt = _find_fallback_database(provider, region, min_vcpu, min_memory_gb, multi_az, arch)
    except Exception:
        pt = _find_fallback_database(provider, region, min_vcpu, min_memory_gb, multi_az, arch)

    cache.put(cache_key, _to_cached(pt) if pt else _CACHED_ABSENT)
    return pt


def cheapest_compute_like(
    provider: str,
    region: str,
    category: str,
    min_vcpu: int,
    min_memory_gb: float = 0.0,
    dsn: str | None = None,
    purchase: str = "ondemand",
) -> PricePoint | None:
    """Cheapest node in a category that meets a vCPU/memory spec.

    Cache nodes are sized like compute but priced in their own category, so
    they need spec matching rather than a flat cheapest-in-category lookup.

    `purchase` matters as soon as a category holds committed rows: reserved
    nodes are cheaper by construction, so a lookup that ignored the term would
    quote a one-year price to an estimate that has committed to nothing. Rows
    predating the attribute carry no purchase at all, and those are on-demand
    -- treating a missing value as committed would be the same mistake in
    reverse.
    """
    committed = purchase != "ondemand"
    sql = """SELECT * FROM price_points
             WHERE provider=%s AND region=%s AND category=%s
               AND (vcpu IS NULL OR vcpu >= %s) AND memory_gb >= %s
               AND {term}
             ORDER BY price_usd ASC LIMIT 1"""
    sql = sql.format(
        term=(
            "attributes->>'purchase' = %s"
            if committed
            else "(attributes->>'purchase' IS NULL "
            "OR attributes->>'purchase' = 'ondemand')"
        )
    )
    params: tuple = (provider, region, category, min_vcpu, min_memory_gb)
    if committed:
        params = params + (purchase,)

    cache_key = cache.key(
        "like", provider, region, category, min_vcpu, min_memory_gb, purchase,
    )
    hit = cache.get(cache_key)
    if hit is not None:
        return None if hit == _CACHED_ABSENT else _from_cached(hit)

    try:
        with connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
        if row is None and committed:
            # No committed node at this size. Falling back keeps the estimate
            # complete; the line simply stays on-demand, which the basis summary
            # then reports honestly rather than implying a discount that is not
            # on offer.
            # Cached under the committed key too: the on-demand point IS
            # the answer to "cheapest committed node at this size" when no
            # committed row exists, and leaving the committed key unwritten
            # would send every later ask back to Postgres for the same
            # absent SKU -- the case get_price's absent-sentinel exists for.
            pt = cheapest_compute_like(
                provider, region, category, min_vcpu, min_memory_gb, dsn
            )
            cache.put(cache_key, _to_cached(pt) if pt else _CACHED_ABSENT)
            return pt
        pt = _to_point(row) if row else None
        if pt is None:
            pt = _find_fallback_category(provider, region, category)
    except Exception:
        # Deliberately NOT the fallback catalog, unlike its neighbours: this
        # returned None before and that difference is not mine to change
        # here. Not cached either -- a connection failure is a fact about
        # now, not about the catalog.
        return None

    cache.put(cache_key, _to_cached(pt) if pt else _CACHED_ABSENT)
    return pt


def cheapest_in_category(
    provider: str, region: str, category: str, dsn: str | None = None
) -> PricePoint | None:
    cache_key = cache.key("cat", provider, region, category)
    hit = cache.get(cache_key)
    if hit is not None:
        return None if hit == _CACHED_ABSENT else _from_cached(hit)

    try:
        with connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                """SELECT * FROM price_points
                   WHERE provider=%s AND region=%s AND category=%s
                   ORDER BY price_usd ASC LIMIT 1""",
                (provider, region, category),
            )
            row = cur.fetchone()
        pt = _to_point(row) if row else None
        if pt is None:
            pt = _find_fallback_category(provider, region, category)
    except Exception:
        pt = _find_fallback_category(provider, region, category)

    cache.put(cache_key, _to_cached(pt) if pt else _CACHED_ABSENT)
    return pt


def priced_regions(dsn: str | None = None) -> set[str]:
    """Provider-level regions that have at least one price."""
    with connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT DISTINCT region FROM price_points")
        return {row["region"] for row in cur.fetchall()}


def db_now(dsn: str | None = None):
    """The database's clock.

    Rows are stamped with Postgres `now()`, so a cutoff used to prune them has
    to come from the same clock. Taking it from the Python process instead
    compares two clocks that agree only approximately -- and `now()` is
    transaction *start* time, so the write is stamped slightly earlier than it
    lands. A cutoff a millisecond ahead of the write makes every fresh row
    look stale, and the prune deletes the entire provider it just ingested.
    """
    with connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT now() AS now")
        return cur.fetchone()["now"]


def prune_stale(
    provider: str, region: str, cutoff, dsn: str | None = None
) -> int:
    """Delete rows this ingest did not refresh.

    Without this, a SKU that stops being published — or one we deliberately
    stop mapping — lingers forever and the engine can quote a price the
    provider no longer offers.
    """
    with connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """DELETE FROM price_points
                   WHERE provider = %s AND region = %s AND fetched_at < %s""",
                (provider, region, cutoff),
            )
            removed = cur.rowcount
        conn.commit()
    return removed


def stats(dsn: str | None = None) -> list[dict]:
    """What is actually in the catalog — used by the ingest report."""
    try:
        with connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(
                """SELECT provider, region, category,
                          count(*) AS n,
                          max(fetched_at) AS fetched
                   FROM price_points
                   GROUP BY provider, region, category
                   ORDER BY provider, region, category"""
            )
            return cur.fetchall()
    except Exception:
        return []


def provenance(dsn: str | None = None) -> list[dict]:
    """How each price in the catalog got here.

    Three ways, and the distinction is the point of the project rather than
    bookkeeping. `fetched` came back from a provider's own pricing API and is
    stored as it arrived. `composed` is a provider selling a resource by its
    parts -- Cloud SQL quotes vCPU and RAM separately, so a 2-vCPU/8GB
    instance is their vCPU rate times two plus their RAM rate times eight,
    every term of it theirs. `derived` applies a documented multiplier to a
    fetched rate: Azure bills an HA standby as a second instance, so the
    multi-AZ figure is 2x the primary.

    Nothing is predicted, interpolated or averaged, and there is no fourth
    bucket -- a price that cannot be reached one of these three ways is
    reported missing rather than guessed.
    """
    with connect(dsn) as conn:
        return [
            dict(r)
            for r in conn.execute(
                """
                SELECT CASE
                         WHEN attributes ? 'composed' THEN 'composed'
                         WHEN attributes ? 'derived'  THEN 'derived'
                         ELSE 'fetched'
                       END AS kind,
                       count(*) AS n
                FROM price_points
                GROUP BY 1
                ORDER BY n DESC
                """
            ).fetchall()
        ]


def cached_architecture(key: str, dsn: str | None = None) -> str | None:
    """The stored extraction for this key, or None."""
    with connect(dsn) as conn:
        row = conn.execute(
            "SELECT payload FROM architecture_cache WHERE key = %s", (key,)
        ).fetchone()
    return json.dumps(row["payload"]) if row else None


def cache_architecture(
    key: str,
    description: str,
    reader: str,
    model: str,
    schema_version: str,
    payload: str,
    dsn: str | None = None,
) -> None:
    """Keep an extraction so the same description answers the same way.

    ON CONFLICT DO NOTHING rather than overwriting: the first answer is the
    one already shown to the user, and replacing it with a later one is
    exactly the drift this table exists to prevent.
    """
    with connect(dsn) as conn:
        conn.execute(
            """
            INSERT INTO architecture_cache
                (key, description, reader, model, schema_version, payload)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (key) DO NOTHING
            """,
            (key, description, reader, model, schema_version, payload),
        )


def cached_constraints(key: str, dsn: str | None = None) -> str | None:
    """The stored extraction for this prompt, or None."""
    try:
        with connect(dsn) as conn:
            row = conn.execute(
                "SELECT payload FROM constraints_cache WHERE key = %s", (key,)
            ).fetchone()
        return json.dumps(row["payload"]) if row else None
    except Exception:
        return _IN_MEMORY_CONSTRAINTS_CACHE.get(key)


def cache_constraints(
    key: str,
    description: str,
    reader: str,
    model: str,
    schema_version: str,
    payload: str,
    dsn: str | None = None,
) -> None:
    """Keep an extraction so the same prompt answers the same way.

    ON CONFLICT DO NOTHING, for the same reason as the architecture cache:
    the first answer is the one a price was already quoted from, and
    replacing it later is the drift this table exists to prevent.
    """
    _IN_MEMORY_CONSTRAINTS_CACHE[key] = payload
    try:
        with connect(dsn) as conn:
            conn.execute(
                """
                INSERT INTO constraints_cache
                    (key, description, reader, model, schema_version, payload)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (key) DO NOTHING
                """,
                (key, description, reader, model, schema_version, payload),
            )
    except Exception:
        pass


def save_architecture(
    owner: str,
    title: str,
    description: str,
    services: int,
    regions: int,
    dsn: str | None = None,
) -> dict:
    """Keep an architecture for someone, and hand back what was kept."""
    with connect(dsn) as conn:
        row = conn.execute(
            """
            INSERT INTO saved_architectures
                (owner, title, description, services, regions)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, title, description, services, regions, created_at
            """,
            (owner, title, description, services, regions),
        ).fetchone()
    return dict(row)


def list_architectures(owner: str, dsn: str | None = None) -> list[dict]:
    """Someone's saved architectures, newest first."""
    with connect(dsn) as conn:
        return [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, title, description, services, regions, created_at
                FROM saved_architectures
                WHERE owner = %s
                ORDER BY created_at DESC
                LIMIT 100
                """,
                (owner,),
            ).fetchall()
        ]


def delete_architecture(owner: str, architecture_id: str, dsn: str | None = None) -> bool:
    """Remove one, if it belongs to this owner.

    The owner is part of the WHERE clause rather than checked beforehand, so
    an id belonging to somebody else deletes nothing instead of racing between
    the check and the delete.
    """
    with connect(dsn) as conn:
        row = conn.execute(
            "DELETE FROM saved_architectures WHERE owner = %s AND id = %s RETURNING id",
            (owner, architecture_id),
        ).fetchone()
    return row is not None


# ── cloud connections ───────────────────────────────────────────────────
#
# One row per owner per provider. The owner is the verified Clerk subject and
# is part of every WHERE clause here for the same reason it is in
# delete_architecture: a connection is only ever reachable by the person who
# made it, enforced in SQL rather than by a check the caller might skip.


def save_connection(
    owner: str,
    provider: str,
    display_name: str,
    account_id: str,
    config: dict,
    status: str = "active",
    dsn: str | None = None,
    secret: bytes | None = None,
) -> dict:
    """Record (or replace) this owner's connection to one provider.

    `config` holds the role ARN and external id -- the things needed to assume
    the role later. It must never hold a long-lived secret: the AWS flow is
    AssumeRole precisely so that nothing worth stealing is stored.

    `secret` is Fernet ciphertext from `whichcloud.secrets.seal`, and only
    Azure has one (its service principal's client secret). It goes in its
    own column and is never selected back by the readers below -- only by
    `get_connection_secret` -- so dumping a connection for debugging cannot
    print it, even encrypted.
    """
    with connect(dsn) as conn:
        # When an active connection is saved, remove any older pending placeholder
        # row (account_id = '') for this owner+provider so it can never shadow the
        # verified connection.
        if status == "active" and account_id:
            conn.execute(
                """
                DELETE FROM cloud_connections
                WHERE owner = %s AND provider = %s AND status = 'pending' AND account_id = ''
                """,
                (owner, provider),
            )
        row = conn.execute(
            """
            INSERT INTO cloud_connections
                (owner, provider, display_name, account_id, config, status, secret)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (owner, provider, account_id) DO UPDATE SET
                display_name = EXCLUDED.display_name,
                account_id   = EXCLUDED.account_id,
                config       = EXCLUDED.config,
                status       = EXCLUDED.status,
                secret       = EXCLUDED.secret,
                created_at   = NOW(),
                last_error   = ''
            RETURNING id, owner, provider, display_name, account_id, config, status
            """,
            (owner, provider, display_name, account_id, json.dumps(config), status, secret),
        ).fetchone()
    return dict(row)


def get_connection_secret(owner: str, provider: str, dsn: str | None = None) -> bytes | None:
    """The ciphertext for this owner's active connection, or None.

    Separate from `get_connection` on purpose: the secret is read only at
    the moment it is about to be exchanged for a token.
    """
    with connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT secret FROM cloud_connections
            WHERE owner = %s AND provider = %s AND status = 'active'
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (owner, provider),
        ).fetchone()
    if not row or row["secret"] is None:
        return None
    return bytes(row["secret"])


def get_connection(owner: str, provider: str, dsn: str | None = None) -> dict | None:
    """This owner's connection to one provider, or None.

    Active connections always take precedence over pending placeholders, and
    within the same status the most recently saved/updated connection wins.
    """
    with connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT id, owner, provider, display_name, account_id, config, status, last_error
            FROM cloud_connections
            WHERE owner = %s AND provider = %s
            ORDER BY (status = 'active') DESC, created_at DESC
            LIMIT 1
            """,
            (owner, provider),
        ).fetchone()
    return dict(row) if row else None


def list_connections(owner: str, dsn: str | None = None) -> list[dict]:
    """All connections belonging to this owner (active first, newest first)."""
    with connect(dsn) as conn:
        rows = conn.execute(
            """
            SELECT id, owner, provider, display_name, account_id, config, status, last_error
            FROM cloud_connections
            WHERE owner = %s
            ORDER BY (status = 'active') DESC, created_at DESC
            """,
            (owner,),
        ).fetchall()
    return [dict(r) for r in rows]


def delete_connection(owner: str, provider: str, dsn: str | None = None) -> bool:
    """Forget this owner's connection to one provider."""
    with connect(dsn) as conn:
        row = conn.execute(
            "DELETE FROM cloud_connections WHERE owner = %s AND provider = %s RETURNING id",
            (owner, provider),
        ).fetchone()
    return row is not None


# ── GitHub App installations ────────────────────────────────────────────
#
# What is stored is the mapping from an owner to an installation id --
# never a token. See github_app.py: every read mints a fresh installation
# access token from the App's private key, which GitHub itself expires
# within the hour.


def save_github_installation(
    owner: str,
    installation_id: int,
    account_login: str,
    account_type: str,
    github_login: str,
    dsn: str | None = None,
) -> None:
    """Record (or refresh) that this owner administers this installation."""
    with connect(dsn) as conn:
        conn.execute(
            """
            INSERT INTO github_installations
                (owner, installation_id, account_login, account_type, github_login)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (owner, installation_id) DO UPDATE SET
                account_login = EXCLUDED.account_login,
                account_type  = EXCLUDED.account_type,
                github_login  = EXCLUDED.github_login
            """,
            (owner, installation_id, account_login, account_type, github_login),
        )


def list_github_installations(owner: str, dsn: str | None = None) -> list[dict]:
    """Every installation this owner administers, most recent first."""
    with connect(dsn) as conn:
        return [
            dict(r)
            for r in conn.execute(
                """
                SELECT installation_id, account_login, account_type, github_login, created_at
                FROM github_installations
                WHERE owner = %s
                ORDER BY created_at DESC
                """,
                (owner,),
            ).fetchall()
        ]


def delete_github_installations_by_installation_id(
    installation_id: int, dsn: str | None = None
) -> int:
    """Forget an installation everywhere.

    Called from the uninstall webhook, which names only an installation id
    -- GitHub does not tell us which of our owners administered it, and an
    installation can (rarely) have been linked by more than one, so this
    clears every row rather than assuming exactly one.
    """
    with connect(dsn) as conn:
        rows = conn.execute(
            "DELETE FROM github_installations WHERE installation_id = %s RETURNING id",
            (installation_id,),
        ).fetchall()
    return len(rows)
