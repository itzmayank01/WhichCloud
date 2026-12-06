"""Test-suite defaults.

The unit suite must not call a language model. Two reasons, and the
second is the one that matters:

  1. Speed. A model call per `build()` turns a two-minute suite into a
     twenty-minute one.
  2. Honesty about what is being tested. A test that asserts on
     components while silently depending on an extraction is really
     testing two things and reporting one, and it fails for whichever
     reason is least visible. The decision layer is deterministic and is
     tested as such; extraction is measured separately, on purpose, in
     tests/probes/.

So the LLM is off by default here and the phrase-table fallback answers
instead. Tests that specifically exercise extraction opt back in with
the `llm` fixture.
"""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _no_model_calls(monkeypatch):
    monkeypatch.setenv("WHICHCLOUD_DISABLE_LLM", "1")


@pytest.fixture(autouse=True)
def _fresh_rate_limit_window():
    """Give every test its own rate-limit window.

    `RateLimitMiddleware` keeps hit counts in process memory, keyed by
    client IP -- and every `TestClient` request in the suite arrives from
    the same one. The strict budget is 10 requests / 60s and it covers
    `/api/connections/verify` and `/api/connections/setup`, so the suite
    shares a ten-request allowance across every test that touches either
    route. Add a test that posts to one and some *other* test, hundreds of
    files away, starts failing with 429 -- a fake regression that points at
    innocent code and moves when the shuffle seed changes.

    Production behaviour is untouched: this only resets the counter
    between tests. The limiter's own behaviour is asserted directly in
    tests/test_rate_limit_cors.py.
    """
    from whichcloud.api import RateLimitMiddleware, app

    # The instance lives in the built middleware stack, not on `app`.
    node = getattr(app, "middleware_stack", None)
    while node is not None:
        if isinstance(node, RateLimitMiddleware):
            node._hits.clear()
            break
        node = getattr(node, "app", None)
    yield


#: Failures that are facts about the day rather than about this code.
#: A free-tier budget resetting is not a regression, and a suite that
#: goes red on it teaches people to ignore the suite.
_CAPACITY_SIGNS = (
    "429", "quota", "rate limit", "rate_limit", "resource_exhausted",
    "too many requests", "insufficient_quota", "credit balance", "billing",
    "payment", "overloaded", "out of capacity", "high demand", "503",
    "timeout", "timed out", "connection", "unavailable", "not allowed by policy",
    "network unreachable",
)


def _is_capacity_failure(exc: Exception) -> bool:
    return any(sign in str(exc).lower() for sign in _CAPACITY_SIGNS)


@pytest.fixture
def llm(monkeypatch):
    """Opt back in, for a test that is actually about extraction.

    SKIPS on capacity (quota, rate limit, no credit, timeout) and FAILS
    on anything else. The distinction matters: a blanket skip would hide
    a schema-validation failure, a malformed response, or a parser that
    can no longer map the model's answer to Constraints -- exactly the
    regressions these tests exist to catch -- behind a message that reads
    like "we ran out of tokens again".
    """
    monkeypatch.delenv("WHICHCLOUD_DISABLE_LLM", raising=False)
    monkeypatch.delenv("WHICHCLOUD_OFFLINE", raising=False)

    from whichcloud import llm_extract

    try:
        llm_extract._call_with_failover("A booking system for 200 staff.")
    except Exception as exc:  # noqa: BLE001
        if _is_capacity_failure(exc):
            pytest.skip(f"no capacity: {str(exc)[:110]}")
        raise AssertionError(
            f"extractor is reachable but failed on a probe call, which is a "
            f"regression rather than a capacity problem: {type(exc).__name__}: {exc}"
        ) from exc


@pytest.fixture(autouse=True)
def _billing_store_in_tmp(monkeypatch, tmp_path):
    """Keep billing state out of the repo and out of other tests.

    `billing_store` writes a SQLite file next to the package when no
    Postgres is configured. Without this, running the suite would leave a
    `whichcloud_billing.db` in the working tree and -- worse -- let one
    test's quota consumption decide another test's outcome.
    """
    from whichcloud import billing_store

    monkeypatch.setattr(billing_store, "DSN", "")
    monkeypatch.setattr(
        billing_store, "_SQLITE_FILE", str(tmp_path / "billing.db")
    )
    monkeypatch.setattr(billing_store, "_backend", None)
    yield
    monkeypatch.setattr(billing_store, "_backend", None)


@pytest.fixture
def paid_caller():
    """Act as a signed-in caller whose plan allows everything.

    Most of this suite tests the ENGINE through HTTP routes, and those
    routes are now plan-gated: the full Terraform export needs Pro, and
    costing a non-web_app shape needs a paid plan. A test about planner
    output should not also be a test about billing, so it borrows an
    entitled identity and asserts the thing it came to assert.

    Deliberately NOT autouse. A route's gate is only proven by a test
    that does not have this fixture, so turning it on globally would
    quietly delete the evidence that any gate works -- which is why
    `test_billing.py` never uses it.
    """
    from whichcloud import entitlements, plans
    from whichcloud.api import app
    from whichcloud.auth import current_owner, finops_owner

    ctx = entitlements.PlanContext(
        user_id="test_paid_user",
        plan_id="enterprise",
        entitlements=plans.entitlements_for("enterprise"),
        status="active",
    )
    app.dependency_overrides[current_owner] = lambda: ctx.user_id
    app.dependency_overrides[finops_owner] = lambda: ctx.user_id
    # `require_feature(...)` builds a fresh function per call, but each one
    # resolves its context through `plan_context`, so overriding that one
    # dependency covers every gate derived from it.
    app.dependency_overrides[entitlements.plan_context] = lambda: ctx
    app.dependency_overrides[entitlements.optional_plan_context] = lambda: ctx
    yield ctx
    for dep in (
        current_owner, finops_owner,
        entitlements.plan_context, entitlements.optional_plan_context,
    ):
        app.dependency_overrides.pop(dep, None)


@pytest.fixture
def everyone_on_a_paid_plan(monkeypatch):
    """Give every caller a paid plan WITHOUT changing who they are.

    `paid_caller` overrides the identity dependencies, which is wrong for a
    multi-tenant test: those exist precisely to prove that Alice's request
    does not see Bob's data, and pinning both to one user id would delete
    the thing under test.

    So this patches only the subscription lookup. Identity still comes from
    the token, `entitlements` still runs its real resolution over the row,
    and each caller independently resolves to a plan whose limits do not
    get in the way of what the test came to check.
    """
    import time

    from whichcloud import billing_store

    def paid(user_id: str):
        return {
            "user_id": user_id,
            "plan_id": "team",
            "gateway": "stripe",
            "gateway_customer_id": "",
            "gateway_subscription_id": "",
            "status": "active",
            "period_end": int(time.time()) + 30 * 86400,
        }

    monkeypatch.setattr(billing_store, "get_subscription", paid)
    return paid
