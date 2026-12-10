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
CREATE TABLE IF NOT EXISTS billing_manual_payments (
    reference    TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL,
    plan_id      TEXT NOT NULL,
    currency     TEXT NOT NULL DEFAULT 'inr',
    amount_minor BIGINT NOT NULL,
    annual       INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'awaiting_payment',
    payer_ref    TEXT NOT NULL DEFAULT '',
    decided_by   TEXT NOT NULL DEFAULT '',
    decided_note TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS billing_manual_by_status
    ON billing_manual_payments (status, created_at);
CREATE TABLE IF NOT EXISTS billing_settings (
    setting_key TEXT PRIMARY KEY,
    setting_val TEXT NOT NULL,
    set_by      TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL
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


# ---------------------------------------------------------------- settings
#
# Operator-set configuration that does not belong in a deploy. The one
# thing stored here today is the UPI payout address, and it is here for a
# specific reason: it is the operator's own banking detail, it changes
# without a code change, and keeping it in an environment variable meant
# the payment rail stayed switched off until somebody redeployed.
#
# `set_by` is recorded because this is where money goes. A payout address
# that changed with no trace of who changed it is the one audit question
# that matters here.


def get_setting(key: str) -> str:
    row = _execute(
        "SELECT setting_val FROM billing_settings WHERE setting_key = ?",
        (key,),
        fetch="one",
    )
    return str((row or {}).get("setting_val", "") or "")


def put_setting(key: str, value: str, *, set_by: str = "") -> None:
    _execute(
        """
        INSERT INTO billing_settings (setting_key, setting_val, set_by, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (setting_key) DO UPDATE SET
            setting_val = excluded.setting_val,
            set_by      = excluded.set_by,
            updated_at  = excluded.updated_at
        """,
        (key, value, set_by, _now()),
    )


def setting_meta(key: str) -> dict:
    """Who last set this, and when. Empty dict when never set."""
    row = _execute(
        "SELECT set_by, updated_at FROM billing_settings WHERE setting_key = ?",
        (key,),
        fetch="one",
    )
    return dict(row) if row else {}


def delete_setting(key: str) -> None:
    _execute("DELETE FROM billing_settings WHERE setting_key = ?", (key,))


# -------------------------------------------------------- manual payments
#
# A UPI transfer the operator confirms by eye. See
# `payments/upi_manual.py` for the trust model; the single property this
# half must preserve is that NOTHING here grants a plan. These functions
# only record what a payer says and what an operator decided --
# `upsert_subscription` above is still the one and only way an
# entitlement is written, and the approve route calls it explicitly.


def create_manual_payment(
    *,
    reference: str,
    user_id: str,
    plan_id: str,
    amount_minor: int,
    annual: bool,
    currency: str = "inr",
    status: str = "awaiting_payment",
) -> dict | None:
    """Record a payment request. Returns the row, or None if it collided.

    The amount is passed in by the route, which read it from `plans.py`.
    There is no path by which a client-supplied number reaches this
    column, which is what makes the operator's review a comparison
    against a figure this service chose.
    """
    now = _now()
    _execute(
        """
        INSERT INTO billing_manual_payments
            (reference, user_id, plan_id, currency, amount_minor, annual,
             status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            reference, user_id, plan_id, currency, int(amount_minor),
            1 if annual else 0, status, now, now,
        ),
    )
    return get_manual_payment(reference)


def get_manual_payment(reference: str) -> dict | None:
    return _execute(
        "SELECT * FROM billing_manual_payments WHERE reference = ?",
        (reference,),
        fetch="one",
    )


def find_open_manual_payment(
    user_id: str, plan_id: str, annual: bool, amount_minor: int
) -> dict | None:
    """An existing unresolved request for exactly this purchase.

    Returned instead of minting a new reference, so that reloading the
    checkout page -- or pressing Upgrade twice -- does not leave the
    operator with a review queue of duplicates for one customer. The
    amount is part of the match on purpose: once a price in `plans.py`
    changes, the old request is no longer the same purchase and must not
    be reused.
    """
    rows = _execute(
        """
        SELECT * FROM billing_manual_payments
         WHERE user_id = ? AND plan_id = ? AND annual = ?
           AND amount_minor = ? AND status IN ('awaiting_payment', 'awaiting_review')
         ORDER BY created_at DESC
        """,
        (user_id, plan_id, 1 if annual else 0, int(amount_minor)),
        fetch="all",
    )
    return (rows or [None])[0]


def latest_manual_payment(user_id: str) -> dict | None:
    """The person's most recent request, whatever became of it.

    Drives the banner on the account page: somebody who has paid and is
    waiting needs to see that the service knows, and somebody who was
    rejected needs to see why rather than wondering.
    """
    rows = _execute(
        """
        SELECT * FROM billing_manual_payments
         WHERE user_id = ? ORDER BY created_at DESC
        """,
        (user_id,),
        fetch="all",
    )
    return (rows or [None])[0]


def list_manual_payments(statuses: tuple[str, ...], limit: int = 100) -> list[dict]:
    """The operator's review queue, oldest first.

    Oldest first because the queue is worked through, and the person who
    has been waiting longest is the one whose plan is most overdue.
    """
    if not statuses:
        return []
    marks = ", ".join("?" for _ in statuses)
    rows = _execute(
        f"""
        SELECT * FROM billing_manual_payments
         WHERE status IN ({marks})
         ORDER BY created_at ASC
         LIMIT {int(limit)}
        """,
        tuple(statuses),
        fetch="all",
    )
    return rows or []


def claim_manual_payment(reference: str, payer_ref: str) -> bool:
    """Payer says they have sent it. True if this moved the request.

    Conditional on the current status so two submissions race to one
    winner and an already-approved request cannot be re-opened by
    submitting another reference against it. Grants nothing.
    """
    changed = _execute(
        """
        UPDATE billing_manual_payments
           SET status = 'awaiting_review', payer_ref = ?, updated_at = ?
         WHERE reference = ? AND status = 'awaiting_payment'
        """,
        (payer_ref, _now(), reference),
    )
    return bool(changed)


def decide_manual_payment(
    reference: str, *, status: str, decided_by: str, note: str = ""
) -> bool:
    """Record an operator's decision. True if this request was still open.

    Also conditional, for the same reason: an approval must not be
    applied twice, because the approve route extends a paid period and
    doing that twice gives away a month.
    """
    changed = _execute(
        """
        UPDATE billing_manual_payments
           SET status = ?, decided_by = ?, decided_note = ?, updated_at = ?
         WHERE reference = ? AND status IN ('awaiting_payment', 'awaiting_review')
        """,
        (status, decided_by, note, _now(), reference),
    )
    return bool(changed)
