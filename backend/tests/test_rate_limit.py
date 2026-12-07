"""The rate limiter's key was chosen by the caller, and its memory was unbounded.

`_client_key` read the FIRST entry of X-Forwarded-For. A proxy appends the
address it accepted a connection from, so every entry left of our own hops is
text the caller wrote. Keying a limiter on it let any client mint a fresh
bucket per request by varying the header -- which made the 10/min cap on the
endpoints that spend a credential and delete infrastructure
(`/api/connections/setup`, `/api/finops/resources/action`,
`/api/finops/resources/delete-all`) no cap at all.

Separately, the bucket map was a `defaultdict` that never dropped a key, so
each distinct address cost memory permanently -- and before the key fix, an
attacker chose how many distinct addresses existed.

These tests drive the real middleware over a stub app, so they test the
limiter and not a copy of it.
"""

from __future__ import annotations

from collections import deque

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from whichcloud import api as api_mod
from whichcloud.api import RateLimitMiddleware

STRICT_PATH = "/api/connections/setup"
OPEN_PATH = "/health"


def _app() -> tuple[TestClient, RateLimitMiddleware]:
    """A stub app wrapped in the real limiter, plus a handle on the instance."""
    holder: dict[str, RateLimitMiddleware] = {}

    class _Capture(RateLimitMiddleware):
        def __init__(self, app):
            super().__init__(app)
            holder["mw"] = self

    app = Starlette(
        routes=[
            Route(STRICT_PATH, lambda r: PlainTextResponse("ok"), methods=["GET"]),
            Route(OPEN_PATH, lambda r: PlainTextResponse("ok"), methods=["GET"]),
        ]
    )
    app.add_middleware(_Capture)
    client = TestClient(app)
    client.get(OPEN_PATH, headers={"x-forwarded-for": "198.51.100.1"})
    return client, holder["mw"]


def _codes(client, path, headers_seq):
    return [client.get(path, headers=h).status_code for h in headers_seq]


# ── the bypass ──────────────────────────────────────────────────────────


def test_varying_x_forwarded_for_no_longer_mints_fresh_buckets():
    """The regression. A caller prepending junk must not escape the cap."""
    client, _ = _app()
    # One real client behind one trusted proxy. The proxy-appended address is
    # constant; only the caller-supplied prefix changes.
    codes = _codes(
        client,
        STRICT_PATH,
        [{"x-forwarded-for": f"10.{i}.{i}.{i}, 203.0.113.7"} for i in range(40)],
    )
    assert codes.count(200) == api_mod._STRICT_LIMIT, (
        f"expected exactly {api_mod._STRICT_LIMIT} to pass, got {codes.count(200)}"
    )
    assert codes.count(429) == 40 - api_mod._STRICT_LIMIT


def test_a_single_spoofed_entry_is_ignored_in_favour_of_the_proxy_entry():
    """XFF with one caller value and one proxy value: trust the proxy's."""
    client, mw = _app()
    client.get(STRICT_PATH, headers={"x-forwarded-for": "1.2.3.4, 203.0.113.9"})
    assert any(k[0] == "203.0.113.9" for k in mw._hits), (
        f"keyed on the wrong end of the chain: {list(mw._hits)}"
    )
    assert not any(k[0] == "1.2.3.4" for k in mw._hits)


def test_distinct_real_clients_still_get_their_own_budget():
    """Closing the bypass must not merge genuinely different callers."""
    client, _ = _app()
    a = _codes(client, STRICT_PATH, [{"x-forwarded-for": "203.0.113.1"}] * 10)
    b = _codes(client, STRICT_PATH, [{"x-forwarded-for": "203.0.113.2"}] * 10)
    assert a.count(200) == 10 and b.count(200) == 10


def test_the_honest_single_client_cap_still_applies():
    client, _ = _app()
    codes = _codes(client, STRICT_PATH, [{"x-forwarded-for": "203.0.113.5"}] * 14)
    assert codes[: api_mod._STRICT_LIMIT] == [200] * api_mod._STRICT_LIMIT
    assert codes[api_mod._STRICT_LIMIT :] == [429] * (14 - api_mod._STRICT_LIMIT)


def test_retry_after_is_present_and_positive_on_a_429():
    client, _ = _app()
    last = None
    for _ in range(api_mod._STRICT_LIMIT + 1):
        last = client.get(STRICT_PATH, headers={"x-forwarded-for": "203.0.113.6"})
    assert last.status_code == 429
    assert int(last.headers["Retry-After"]) >= 1


def test_more_trusted_hops_reads_further_left(monkeypatch):
    """Two proxies in front: the client is the second entry from the right."""
    monkeypatch.setattr(api_mod, "_TRUSTED_PROXY_HOPS", 2)
    client, mw = _app()
    client.get(
        STRICT_PATH,
        headers={"x-forwarded-for": "9.9.9.9, 203.0.113.44, 10.0.0.1"},
    )
    assert any(k[0] == "203.0.113.44" for k in mw._hits), list(mw._hits)


def test_a_chain_shorter_than_the_configured_hops_does_not_crash(monkeypatch):
    monkeypatch.setattr(api_mod, "_TRUSTED_PROXY_HOPS", 3)
    client, mw = _app()
    r = client.get(STRICT_PATH, headers={"x-forwarded-for": "203.0.113.70"})
    assert r.status_code == 200
    assert any(k[0] == "203.0.113.70" for k in mw._hits)


def test_no_forwarded_header_falls_back_to_the_socket_address():
    client, mw = _app()
    client.get(STRICT_PATH)
    assert mw._hits, "no bucket recorded without XFF"
    assert all(k[0] != "unknown" for k in mw._hits)


# ── the memory bound ────────────────────────────────────────────────────


def test_the_bucket_map_stays_bounded(monkeypatch):
    """Previously every distinct key was retained for the process's life."""
    monkeypatch.setattr(api_mod, "_RATE_BUCKET_MAX", 64)
    client, mw = _app()
    for i in range(600):
        client.get(OPEN_PATH, headers={"x-forwarded-for": f"203.0.113.{i // 256}.{i % 256}"})
    assert len(mw._hits) <= 64 + 1, f"bucket map grew to {len(mw._hits)}"


def test_expired_buckets_are_dropped_before_live_ones(monkeypatch):
    """An expired window carries no information, so it is the cheapest to lose."""
    monkeypatch.setattr(api_mod, "_RATE_BUCKET_MAX", 4)
    _, mw = _app()
    live = ("203.0.113.200", "default")
    mw._hits.clear()
    for i in range(10):
        mw._hits[(f"198.51.100.{i}", "default")] = deque()  # expired/empty
    mw._hits[live] = deque([9_999_999.0])  # a live window
    mw._evict()
    assert live in mw._hits, "evicted a live bucket while empty ones remained"
    assert len(mw._hits) <= 4


def test_eviction_is_a_no_op_below_the_ceiling():
    _, mw = _app()
    before = dict(mw._hits)
    mw._evict()
    assert dict(mw._hits) == before
