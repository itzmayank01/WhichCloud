"""Anonymous allowance, per browser rather than per address.

Keyed by address alone, everyone behind one carrier NAT -- most phones in
India -- shared five estimates, and a first-time visitor could be refused
before trying anything.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from whichcloud import billing_store, entitlements


@pytest.fixture
def usage(monkeypatch):
    counts: dict[tuple[str, str], int] = {}
    monkeypatch.setattr(billing_store, "get_usage", lambda uid, f: counts.get((uid, f), 0))

    def consume(uid, f):
        counts[(uid, f)] = counts.get((uid, f), 0) + 1
        return counts[(uid, f)]

    monkeypatch.setattr(billing_store, "consume", consume)
    monkeypatch.setattr(billing_store, "release", lambda uid, f: counts.__setitem__((uid, f), counts[(uid, f)] - 1))
    return counts


def _ctx(headers: dict) -> entitlements.PlanContext:
    app = FastAPI()
    seen = {}

    @app.get("/x")
    def x(request: Request):
        seen["ctx"] = entitlements.optional_plan_context(request, None)
        return {}

    TestClient(app).get("/x", headers={"x-forwarded-for": "49.36.1.1", **headers})
    return seen["ctx"]


def _spend(ctx, n):
    for _ in range(n):
        with entitlements.consume_quota(ctx, entitlements.ESTIMATES, "estimates_per_month", "estimates") as g:
            g.keep()


def test_two_people_behind_one_address_each_get_their_own(usage):
    alice = _ctx({entitlements.VISITOR_HEADER: "a" * 32})
    bob = _ctx({entitlements.VISITOR_HEADER: "b" * 32})
    _spend(alice, entitlements.ANON_ESTIMATES_PER_MONTH)
    with pytest.raises(Exception):
        _spend(alice, 1)
    _spend(bob, 1)  # not refused because Alice used hers


def test_one_address_cannot_mint_unlimited_browsers(usage, monkeypatch):
    monkeypatch.setattr(entitlements, "ANON_IP_CEILING_PER_MONTH", 3)
    for i in range(3):
        _spend(_ctx({entitlements.VISITOR_HEADER: f"{i}" * 20}), 1)
    with pytest.raises(Exception) as exc:
        _spend(_ctx({entitlements.VISITOR_HEADER: "z" * 20}), 1)
    assert "network" in str(getattr(exc.value, "detail", exc.value))


def test_a_released_unit_is_returned_to_both_buckets(usage):
    ctx = _ctx({entitlements.VISITOR_HEADER: "c" * 32})
    with entitlements.consume_quota(ctx, entitlements.ESTIMATES, "estimates_per_month", "estimates"):
        pass  # no keep(): the work failed
    assert all(v == 0 for v in usage.values())


def test_without_the_header_it_is_keyed_by_address_as_before(usage):
    ctx = _ctx({})
    assert ctx.user_id == "anon:49.36.1.1" and ctx.shared_key == ""
    assert _ctx({entitlements.VISITOR_HEADER: "bad id!"}).user_id == "anon:49.36.1.1"
