"""Who has paid for what, and which webhooks we have already applied.

Postgres when `WHICHCLOUD_DSN` is reachable, SQLite otherwise -- the same
dual arrangement `iac_store` uses, for the same reason: the app has to
stay usable offline and on a free tier.

TWO PROPERTIES THIS MODULE EXISTS TO GUARANTEE.

1. **Losing data downgrades, never upgrades.** There is no "assume paid"
   path anywhere. `get_subscription` returns None when the row is missing,
   when the table is missing, and when the database is unreachable, and
   every caller turns None into the free plan. So the worst a storage
   failure can do is stop charging people correctly -- not hand out
   Enterprise. The reverse arrangement would be a billing bypass.

2. **A webhook applies exactly once.** Both gateways retry on any
   non-2xx, Razorpay re-sends `subscription.charged` every cycle, and a
   captured Razorpay webhook can be replayed forever because it carries no
   timestamp. `claim_event` is an atomic insert that returns False the
   second time an id is seen, so the handler's work is guarded by the
   database rather than by a check-then-act race.

The SQLite fallback is NOT durable on Render's free tier -- the
filesystem is ephemeral, so a restart loses subscriptions and the paid
plan silently reverts to free. `durable()` reports which store is in use
so `/health` can say so out loud instead of letting that be discovered by
a customer.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

_SQLITE_FILE = os.path.join(os.path.dirname(__file__), "..", "whichcloud_billing.db")
_lock = threading.RLock()

#: The same database the price catalog uses, and deliberately the same
#: constant rather than a second `os.getenv` call.
#:
#: This started as `os.getenv("WHICHCLOUD_DSN", "")` -- no default, on the
#: reasoning that production must set it explicitly. The effect locally was
#: the opposite of careful: with Postgres running and fully populated,
#: billing silently used the SQLite fallback anyway, because only this
#: module had decided there was no database. `/health` then reported
#: `storage_durable: false` on a machine whose database was up.
#:
#: Importing it keeps one answer to "which database is this". A deployment
#: that forgets WHICHCLOUD_DSN still fails over to SQLite -- it just fails
#: over after trying, the way every other store here does, instead of
#: never looking.
from .pricing.store import DSN

#: Resolved once, on first use. None means "SQLite". Cached because the
#: alternative is a failed TCP connect on every entitlement check, which
#: would put a multi-second stall in front of every request when Postgres
#: is down -- exactly when the app most needs to stay responsive.
_backend: str | None = None

_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS billing_subscriptions (
    user_id                 TEXT PRIMARY KEY,
    plan_id                 TEXT NOT NULL,
    gateway                 TEXT NOT NULL,
    gateway_customer_id     TEXT NOT NULL DEFAULT '',
    gateway_subscription_id TEXT NOT NULL DEFAULT '',
    status                  TEXT NOT NULL DEFAULT 'active',
    period_end              BIGINT NOT NULL DEFAULT 0,
    updated_at              TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS billing_events (
    event_id    TEXT PRIMARY KEY,
    gateway     TEXT NOT NULL,
    event_type  TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS billing_usage (
    user_id    TEXT NOT NULL,
    feature    TEXT NOT NULL,
    window_key TEXT NOT NULL,
    used       BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, feature, window_key)
);
CREATE TABLE IF NOT EXISTS billing_gateway_refs (
    ref_key   TEXT PRIMARY KEY,
    ref_value TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

_SQLITE_SCHEMA = _PG_SCHEMA.replace("BIGINT", "INTEGER")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ----------------------------------------------------------------- plumbing


def _sqlite() -> sqlite3.Connection:
    conn = sqlite3.connect(_SQLITE_FILE, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _resolve_backend() -> str:
    global _backend
    if _backend is not None:
        return _backend
    with _lock:
        if _backend is not None:
            return _backend
        chosen = "sqlite"
        if DSN:
            try:
                import psycopg

                with psycopg.connect(DSN, connect_timeout=5) as conn:
                    with conn.cursor() as cur:
                        for statement in filter(None, _PG_SCHEMA.split(";")):
                            if statement.strip():
                                cur.execute(statement)
                    conn.commit()
                chosen = "postgres"
            except Exception:
                # Deliberately broad: a missing driver, a refused
                # connection and a permissions error all mean the same
                # thing here -- use SQLite and keep serving.
                chosen = "sqlite"
        if chosen == "sqlite":
            with _sqlite() as conn:
                conn.executescript(_SQLITE_SCHEMA)
                conn.commit()
        _backend = chosen
        return chosen


def durable() -> bool:
    """True when subscriptions survive a restart.

    False on the SQLite fallback, which on Render's free tier means an
    ephemeral disk. Surfaced by `/health` so a deployment that would
    silently lose paid plans is visible before a customer finds it.
    """
    return _resolve_backend() == "postgres"


def backend_name() -> str:
    return _resolve_backend()


def reset_for_tests() -> None:
    """Forget the resolved backend and the SQLite file."""
    global _backend
    with _lock:
        _backend = None
        try:
            os.remove(_SQLITE_FILE)
        except FileNotFoundError:
            pass


def _execute(sql: str, params: tuple = (), *, fetch: str = "none") -> Any:
    """Run one statement against whichever backend is in use.

    `?` placeholders throughout, rewritten to `%s` for Postgres, so call
    sites read the same either way.
    """
    backend = _resolve_backend()
    if backend == "postgres":
        import psycopg
        from psycopg.rows import dict_row

        try:
            with psycopg.connect(DSN, connect_timeout=5, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    cur.execute(sql.replace("?", "%s"), params)
                    if fetch == "one":
                        return cur.fetchone()
                    if fetch == "all":
                        return cur.fetchall()
                    rows = cur.rowcount
                    conn.commit()
                    return rows
        except Exception:
            # Fail closed. The caller reads None/0 as "not subscribed",
            # which is the safe direction. Raising instead would turn a
            # database blip into a 500 on every page of the app.
            return None if fetch == "one" else ([] if fetch == "all" else 0)

    with _lock, _sqlite() as conn:
        cur = conn.execute(sql, params)
        if fetch == "one":
            row = cur.fetchone()
            return dict(row) if row else None
        if fetch == "all":
            return [dict(r) for r in cur.fetchall()]
        conn.commit()
        return cur.rowcount


# ------------------------------------------------------------ subscriptions


def get_subscription(user_id: str) -> dict | None:
    """The person's subscription row, or None.

    None means free. It means free when they never paid, when the row was
    deleted, and when the database is unreachable -- see the module
    docstring on why that direction is the only safe one.
    """
    if not user_id:
        return None
    return _execute(
        "SELECT * FROM billing_subscriptions WHERE user_id = ?",
        (user_id,),
        fetch="one",
    )


def upsert_subscription(
    *,
    user_id: str,
    plan_id: str,
    gateway: str,
    gateway_customer_id: str = "",
    gateway_subscription_id: str = "",
    status: str = "active",
    period_end: int = 0,
) -> None:
    if not user_id or not plan_id:
        raise ValueError("a subscription needs both a user id and a plan id")
    _execute(
        """
        INSERT INTO billing_subscriptions (
            user_id, plan_id, gateway, gateway_customer_id,
            gateway_subscription_id, status, period_end, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (user_id) DO UPDATE SET
            plan_id = excluded.plan_id,
            gateway = excluded.gateway,
            gateway_customer_id = excluded.gateway_customer_id,
            gateway_subscription_id = excluded.gateway_subscription_id,
            status = excluded.status,
            period_end = excluded.period_end,
            updated_at = excluded.updated_at
        """,
        (
            user_id, plan_id, gateway, gateway_customer_id,
            gateway_subscription_id, status, int(period_end), _now(),
        ),
    )


def set_status(user_id: str, status: str) -> None:
    _execute(
        "UPDATE billing_subscriptions SET status = ?, updated_at = ? WHERE user_id = ?",
        (status, _now(), user_id),
    )


def downgrade_to_free(user_id: str) -> None:
    """Drop the paid plan but keep the row, for its gateway ids.

    Keeping it means a later renewal webhook can find the customer again,
    and support can see what happened. The entitlement is gone either way
    because `plan_id` is now 'free'.
    """
    _execute(
        """
        UPDATE billing_subscriptions
           SET plan_id = 'free', status = 'canceled', updated_at = ?
         WHERE user_id = ?
        """,
        (_now(), user_id),
    )


# -------------------------------------------------------- webhook idempotency


def claim_event(event_id: str, gateway: str, event_type: str = "") -> bool:
    """Claim a webhook id. True the first time, False on every replay.

    The whole point is that this is one atomic statement. A
    `SELECT then INSERT` would let two concurrent deliveries of the same
    event both see "not seen" and both grant the plan -- and both
    gateways do deliver concurrently when the first attempt is slow.
    """
    if not event_id:
        # No id means no replay protection is possible. Treat it as
        # unclaimable rather than silently processing it repeatedly.
        return False
    inserted = _execute(
        """
        INSERT INTO billing_events (event_id, gateway, event_type, received_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (event_id) DO NOTHING
        """,
        (event_id, gateway, event_type, _now()),
    )
    return bool(inserted)


def event_count() -> int:
    row = _execute("SELECT COUNT(*) AS n FROM billing_events", fetch="one")
    return int((row or {}).get("n", 0))


# -------------------------------------------------------------------- usage


def window_key(when: datetime | None = None) -> str:
    """The current quota window. Month granularity, UTC."""
    moment = when or datetime.now(timezone.utc)
    return moment.strftime("%Y-%m")


def get_usage(user_id: str, feature: str, window: str | None = None) -> int:
    row = _execute(
        "SELECT used FROM billing_usage WHERE user_id = ? AND feature = ? AND window_key = ?",
        (user_id, feature, window or window_key()),
        fetch="one",
    )
    return int((row or {}).get("used", 0))


def consume(user_id: str, feature: str, window: str | None = None) -> int:
    """Count one use and return the new total.

    Increments in the database rather than read-modify-write in Python,
    so two concurrent requests cannot both read 2 and both write 3.
    """
    key = window or window_key()
    _execute(
        """
        INSERT INTO billing_usage (user_id, feature, window_key, used)
        VALUES (?, ?, ?, 1)
        ON CONFLICT (user_id, feature, window_key) DO UPDATE SET
            used = billing_usage.used + 1
        """,
        (user_id, feature, key),
    )
    return get_usage(user_id, feature, key)


def release(user_id: str, feature: str, window: str | None = None) -> None:
    """Give a consumed unit back, floored at zero.

    Called when the work a quota was spent on failed. Without it, a
    planner crash costs the person one of three monthly estimates and
    they have nothing to show for it.
    """
    _execute(
        """
        UPDATE billing_usage SET used = CASE WHEN used > 0 THEN used - 1 ELSE 0 END
         WHERE user_id = ? AND feature = ? AND window_key = ?
        """,
        (user_id, feature, window or window_key()),
    )


# ------------------------------------------------------------ gateway refs


def get_gateway_ref(key: str) -> str:
    row = _execute(
        "SELECT ref_value FROM billing_gateway_refs WHERE ref_key = ?",
        (key,),
        fetch="one",
    )
    return str((row or {}).get("ref_value", "") or "")


def put_gateway_ref(key: str, value: str) -> None:
    _execute(
        """
        INSERT INTO billing_gateway_refs (ref_key, ref_value, created_at)
        VALUES (?, ?, ?)
        ON CONFLICT (ref_key) DO UPDATE SET ref_value = excluded.ref_value
        """,
        (key, value, _now()),
    )
