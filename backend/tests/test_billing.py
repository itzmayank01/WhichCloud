"""Billing: signatures, replay, quotas, and the direction failures fall in.

The properties worth testing here are not "does checkout work" -- that
needs a real gateway -- but the ones where being wrong costs money or
gives away a paid plan:

  * an unsigned or tampered webhook never grants anything
  * the same webhook applied twice grants once
  * a storage failure downgrades, never upgrades
  * a missing cancellation webhook expires the plan anyway
  * the price charged comes from the server, not the request
"""

from __future__ import annotations

import dataclasses
import json
import os
import time

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from whichcloud import billing_store, entitlements, payments, plans
from whichcloud.payments import signed_digest

STRIPE_SECRET = "whsec_test_abc123"
RAZORPAY_SECRET = "rzpsec_test_xyz789"
USER = "user_2abcDEF"


@pytest.fixture(autouse=True)
def clean_store(monkeypatch, tmp_path):
    """A fresh SQLite store per test, and no Postgres.

    `WHICHCLOUD_DSN` is blanked so these tests never depend on a local
    database being up -- the rest of the suite already has five failures
    that only mean "Postgres is down", and billing should not add more.
    """
    monkeypatch.setattr(billing_store, "DSN", "")
    monkeypatch.setattr(
        billing_store, "_SQLITE_FILE", str(tmp_path / "billing_test.db")
    )
    billing_store._backend = None
    yield
    billing_store._backend = None


@pytest.fixture
def stripe_gw(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", STRIPE_SECRET)
    from whichcloud.payments.stripe_gateway import StripeGateway

    return StripeGateway()


@pytest.fixture
def razorpay_gw(monkeypatch):
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_123")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "secret")
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", RAZORPAY_SECRET)
    from whichcloud.payments.razorpay_gateway import RazorpayGateway

    return RazorpayGateway()


def stripe_event(
    event_type="checkout.session.completed",
    *,
    user_id=USER,
    plan_id="pro",
    period_end=None,
    status="active",
    event_id="evt_1",
):
    return {
        "id": event_id,
        "type": event_type,
        "data": {
            "object": {
                "id": "sub_123",
                "customer": "cus_123",
                "subscription": "sub_123",
                "status": status,
                "current_period_end": period_end or int(time.time()) + 30 * 86400,
                "client_reference_id": user_id,
                "metadata": {"user_id": user_id, "plan_id": plan_id},
            }
        },
    }


def stripe_headers(body: bytes, secret=STRIPE_SECRET, timestamp=None):
    ts = str(timestamp or int(time.time()))
    sig = signed_digest(secret, ts.encode() + b"." + body)
    return {"stripe-signature": f"t={ts},v1={sig}"}


# ------------------------------------------------------- signature checking


def test_a_valid_stripe_signature_is_accepted(stripe_gw):
    body = json.dumps(stripe_event()).encode()
    event = stripe_gw.parse_webhook(body, stripe_headers(body))
    assert event.type == "subscription_active"
    assert event.user_id == USER
    assert event.plan_id == "pro"


def test_a_tampered_body_is_rejected(stripe_gw):
    """The attack this check exists for: keep the signature, change the plan."""
    body = json.dumps(stripe_event(plan_id="pro")).encode()
    headers = stripe_headers(body)
    forged = body.replace(b'"plan_id": "pro"', b'"plan_id": "enterprise"')
    assert forged != body
    with pytest.raises(payments.SignatureInvalid):
        stripe_gw.parse_webhook(forged, headers)


def test_a_signature_from_the_wrong_secret_is_rejected(stripe_gw):
    body = json.dumps(stripe_event()).encode()
    with pytest.raises(payments.SignatureInvalid):
        stripe_gw.parse_webhook(body, stripe_headers(body, secret="whsec_attacker"))


def test_a_missing_signature_header_is_rejected(stripe_gw):
    body = json.dumps(stripe_event()).encode()
    with pytest.raises(payments.SignatureInvalid):
        stripe_gw.parse_webhook(body, {})


def test_an_old_signature_is_rejected_even_though_it_verifies(stripe_gw):
    """A signature stays valid forever; the timestamp bounds replay."""
    body = json.dumps(stripe_event()).encode()
    stale = stripe_headers(body, timestamp=int(time.time()) - 3600)
    with pytest.raises(payments.SignatureInvalid):
        stripe_gw.parse_webhook(body, stale)


def test_a_malformed_signature_header_is_rejected(stripe_gw):
    body = json.dumps(stripe_event()).encode()
    for header in ("", "garbage", "t=abc,v1=def", "v1=onlysig", "t=123"):
        with pytest.raises(payments.SignatureInvalid):
            stripe_gw.parse_webhook(body, {"stripe-signature": header})


def test_razorpay_signature_is_checked(razorpay_gw):
    payload = {
        "event": "subscription.activated",
        "payload": {
            "subscription": {
                "entity": {
                    "id": "sub_rzp_1",
                    "customer_id": "cust_1",
                    "status": "active",
                    "current_end": int(time.time()) + 30 * 86400,
                    "notes": {"user_id": USER, "plan_id": "team"},
                }
            }
        },
    }
    body = json.dumps(payload).encode()
    good = {"x-razorpay-signature": signed_digest(RAZORPAY_SECRET, body)}
    event = razorpay_gw.parse_webhook(body, good)
    assert event.type == "subscription_active"
    assert event.user_id == USER and event.plan_id == "team"

    with pytest.raises(payments.SignatureInvalid):
        razorpay_gw.parse_webhook(
            body, {"x-razorpay-signature": signed_digest("wrong", body)}
        )


def test_an_unconfigured_gateway_refuses_rather_than_accepts():
    """No secret must mean "cannot verify", never "skip verification"."""
    for var in (
        "STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET",
        "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET",
    ):
        os.environ.pop(var, None)
    from whichcloud.payments.razorpay_gateway import RazorpayGateway
    from whichcloud.payments.stripe_gateway import StripeGateway

    for gw in (StripeGateway(), RazorpayGateway()):
        assert gw.available() is False
        with pytest.raises(payments.GatewayUnavailable):
            gw.parse_webhook(b"{}", {"stripe-signature": "t=1,v1=x",
                                     "x-razorpay-signature": "x"})


def test_a_key_without_a_webhook_secret_refuses_to_take_money(monkeypatch):
    """The worst half-configuration: can charge, can never grant."""
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    from whichcloud.payments.stripe_gateway import StripeGateway

    gw = StripeGateway()
    assert gw.available() is False
    with pytest.raises(payments.GatewayUnavailable):
        gw.create_checkout(
            payments.CheckoutRequest(
                user_id=USER, plan_id="pro", currency="usd",
                amount_minor=2900, plan_name="Pro",
            )
        )


# -------------------------------------------------------------- idempotency


def test_the_same_event_id_is_claimed_once():
    assert billing_store.claim_event("evt_x", "stripe") is True
    assert billing_store.claim_event("evt_x", "stripe") is False
    assert billing_store.claim_event("evt_y", "stripe") is True


def test_an_event_with_no_id_is_never_claimed():
    """No id means no replay protection, so it must not be processed."""
    assert billing_store.claim_event("", "stripe") is False


def test_a_replayed_razorpay_renewal_is_a_noop(razorpay_gw):
    """Razorpay carries no timestamp, so the ledger is the only defence."""
    payload = {
        "event": "subscription.charged",
        "payload": {"subscription": {"entity": {
            "id": "sub_1", "status": "active", "current_end": 1800000000,
            "notes": {"user_id": USER, "plan_id": "pro"},
        }}},
    }
    body = json.dumps(payload).encode()
    headers = {"x-razorpay-signature": signed_digest(RAZORPAY_SECRET, body)}
    first = razorpay_gw.parse_webhook(body, headers)
    second = razorpay_gw.parse_webhook(body, headers)
    assert first.event_id == second.event_id
    assert billing_store.claim_event(first.event_id, "razorpay") is True
    assert billing_store.claim_event(second.event_id, "razorpay") is False


def test_a_genuine_renewal_is_not_mistaken_for_a_replay(razorpay_gw):
    """Same event type and subscription, later period -- must be distinct."""
    def event_for(period_end):
        payload = {
            "event": "subscription.charged",
            "payload": {"subscription": {"entity": {
                "id": "sub_1", "status": "active", "current_end": period_end,
                "notes": {"user_id": USER, "plan_id": "pro"},
            }}},
        }
        body = json.dumps(payload).encode()
        return razorpay_gw.parse_webhook(
            body, {"x-razorpay-signature": signed_digest(RAZORPAY_SECRET, body)}
        )

    assert event_for(1800000000).event_id != event_for(1802592000).event_id


# ------------------------------------------------------- plans and the clock


def test_no_subscription_means_free():
    assert entitlements.plan_id_for("nobody") == "free"
    assert entitlements.context_for("nobody").entitlements.terraform_zip is False


def test_an_unknown_plan_id_degrades_to_free_rather_than_granting_all():
    billing_store.upsert_subscription(
        user_id=USER, plan_id="platinum_deluxe", gateway="stripe",
        period_end=int(time.time()) + 86400,
    )
    # The row resolves to whatever it says, but `get_plan` floors it.
    assert plans.get_plan("platinum_deluxe").id == "free"
    assert plans.entitlements_for("platinum_deluxe").cloud_accounts == 0


def test_a_live_subscription_grants_its_plan():
    billing_store.upsert_subscription(
        user_id=USER, plan_id="team", gateway="razorpay",
        period_end=int(time.time()) + 15 * 86400,
    )
    ctx = entitlements.context_for(USER)
    assert ctx.plan_id == "team"
    assert ctx.entitlements.iac_environments is True
    assert ctx.entitlements.cloud_accounts == 5


def test_an_expired_period_drops_the_plan_even_while_status_says_active():
    """The missing-webhook backstop, and the reason it is a clock not a flag."""
    billing_store.upsert_subscription(
        user_id=USER, plan_id="enterprise", gateway="stripe", status="active",
        period_end=int(time.time()) - entitlements.GRACE_SECONDS - 60,
    )
    assert entitlements.plan_id_for(USER) == "free"


def test_the_grace_period_keeps_a_just_lapsed_plan_working():
    billing_store.upsert_subscription(
        user_id=USER, plan_id="pro", gateway="stripe", status="active",
        period_end=int(time.time()) - 3600,
    )
    assert entitlements.plan_id_for(USER) == "pro"


@pytest.mark.parametrize("status", sorted(entitlements.DEAD_STATUSES))
def test_a_dead_status_drops_the_plan_whatever_the_period_says(status):
    billing_store.upsert_subscription(
        user_id=USER, plan_id="team", gateway="stripe", status=status,
        period_end=int(time.time()) + 365 * 86400,
    )
    assert entitlements.plan_id_for(USER) == "free"


def test_a_failed_payment_does_not_immediately_downgrade():
    """Gateways retry for days; dropping on the first failure is wrong."""
    billing_store.upsert_subscription(
        user_id=USER, plan_id="pro", gateway="stripe", status="active",
        period_end=int(time.time()) + 10 * 86400,
    )
    billing_store.set_status(USER, "past_due")
    assert entitlements.plan_id_for(USER) == "pro"


def test_a_storage_failure_downgrades_rather_than_upgrades(monkeypatch):
    """The single most important direction in this module."""
    billing_store.upsert_subscription(
        user_id=USER, plan_id="enterprise", gateway="stripe",
        period_end=int(time.time()) + 86400,
    )
    assert entitlements.plan_id_for(USER) == "enterprise"
    monkeypatch.setattr(billing_store, "get_subscription", lambda _uid: None)
    assert entitlements.plan_id_for(USER) == "free"


# -------------------------------------------------------------------- quotas


def test_a_free_caller_is_cut_off_at_the_free_limit():
    """Reads the limit rather than repeating it. The number is a pricing
    call that has already changed once (3 -> 10, because signing up was a
    downgrade from the anonymous allowance of 5); what must not change is
    that the gate closes when the limit is reached."""
    ctx = entitlements.context_for(USER)
    limit = ctx.entitlements.estimates_per_month
    assert limit > 0, "a free plan that prices nothing is a dead end"
    for _ in range(limit):
        with entitlements.consume_quota(
            ctx, entitlements.ESTIMATES, "estimates_per_month", "estimates"
        ) as guard:
            guard.keep()
    with pytest.raises(Exception) as caught:
        with entitlements.consume_quota(
            ctx, entitlements.ESTIMATES, "estimates_per_month", "estimates"
        ):
            pass
    assert getattr(caught.value, "status_code", None) == 402


def test_a_failed_request_gives_the_quota_unit_back():
    """Without this, a 500 costs somebody one of their monthly estimates."""
    ctx = entitlements.context_for(USER)
    assert billing_store.get_usage(USER, entitlements.ESTIMATES) == 0
    with pytest.raises(RuntimeError):
        with entitlements.consume_quota(
            ctx, entitlements.ESTIMATES, "estimates_per_month", "estimates"
        ):
            raise RuntimeError("planner blew up")
    assert billing_store.get_usage(USER, entitlements.ESTIMATES) == 0


def test_not_calling_keep_also_gives_it_back():
    """A withheld price is not a product, so it is not billable."""
    ctx = entitlements.context_for(USER)
    with entitlements.consume_quota(
        ctx, entitlements.ESTIMATES, "estimates_per_month", "estimates"
    ):
        pass  # no keep()
    assert billing_store.get_usage(USER, entitlements.ESTIMATES) == 0


def test_a_paid_plan_has_no_estimate_ceiling():
    billing_store.upsert_subscription(
        user_id=USER, plan_id="pro", gateway="stripe",
        period_end=int(time.time()) + 86400,
    )
    ctx = entitlements.context_for(USER)
    for _ in range(25):
        with entitlements.consume_quota(
            ctx, entitlements.ESTIMATES, "estimates_per_month", "estimates"
        ) as guard:
            guard.keep()
    assert ctx.entitlements.estimates_per_month == plans.UNLIMITED


def test_the_counter_is_per_month():
    billing_store.consume(USER, entitlements.ESTIMATES, "2026-01")
    billing_store.consume(USER, entitlements.ESTIMATES, "2026-01")
    assert billing_store.get_usage(USER, entitlements.ESTIMATES, "2026-01") == 2
    assert billing_store.get_usage(USER, entitlements.ESTIMATES, "2026-02") == 0


def test_release_floors_at_zero():
    billing_store.release(USER, entitlements.ESTIMATES)
    assert billing_store.get_usage(USER, entitlements.ESTIMATES) == 0


# ------------------------------------------------------- archetype and counts


def test_free_is_limited_to_web_apps_and_paid_is_not():
    assert plans.allows_archetype("free", "web_app") is True
    assert plans.allows_archetype("free", "ml_training") is False
    assert plans.allows_archetype("pro", "ml_training") is True


def test_an_over_limit_count_names_the_plan_that_would_fit():
    ctx = entitlements.context_for(USER)  # free: 0 cloud accounts
    with pytest.raises(Exception) as caught:
        entitlements.check_count(ctx, "cloud_accounts", 1, "cloud accounts")
    detail = caught.value.detail
    assert caught.value.status_code == 402
    assert detail["upgrade_to"] == "pro"  # cheapest with >0 accounts


def test_the_upgrade_prompt_is_computed_not_hardcoded():
    """So it cannot tell people to buy Team for something Pro now has."""
    assert entitlements._cheapest_plan_with("terraform_zip") == "pro"
    assert entitlements._cheapest_plan_with("iac_environments") == "team"


# --------------------------------------------------------------- the catalog


def test_the_price_is_never_taken_from_the_request():
    """CheckoutRequest has an amount, but the route reads it from plans.py."""
    assert plans.get_plan("pro").price_minor("usd") == 2_900
    assert plans.get_plan("team").price_minor("usd") == 9_900
    assert plans.get_plan("pro").price_minor("usd", annual=True) == 2_400 * 12


def test_inr_prices_are_not_an_fx_conversion():
    """This repo has already shipped one invented exchange rate.

    A subscription price is a product decision, so the INR figures are
    round list prices. If someone ever "fixes" them by multiplying the
    USD price by a rate, the ratios stop matching and this fails.
    """
    ratios = []
    for plan in plans.all_plans():
        if plan.price_usd_cents == 0:
            continue
        ratios.append(plan.price_inr_paise / plan.price_usd_cents)
        # A real list price ends in round rupees, not 14 paise.
        assert plan.price_inr_paise % 1000 == 0, (
            f"{plan.id} at ₹{plan.price_inr_paise / 100} looks converted, not chosen"
        )
    assert len(set(round(r, 2) for r in ratios)) > 1, (
        "every INR price is the same multiple of its USD price, "
        "which means a single exchange rate was applied"
    )


def test_enterprise_and_free_are_not_self_serve():
    assert plans.get_plan("free").checkout_allowed is False
    assert plans.get_plan("enterprise").checkout_allowed is False
    assert plans.get_plan("pro").checkout_allowed is True
    assert plans.get_plan("team").checkout_allowed is True


def test_plans_rank_cheapest_first():
    ranks = [plans.get_plan(pid).rank for pid in plans.PLAN_IDS]
    assert ranks == sorted(ranks)
    assert plans.is_at_least("team", "pro") is True
    assert plans.is_at_least("pro", "team") is False


def test_currency_picks_the_gateway_not_the_other_way_round():
    assert payments.CURRENCY_GATEWAY["usd"] == "stripe"
    assert payments.CURRENCY_GATEWAY["inr"] == "razorpay"
    with pytest.raises(payments.GatewayUnavailable):
        payments.for_currency("eur")


def _entitlements_read_in_code() -> set[str]:
    """Entitlement names that real code reads, found by parsing not grepping.

    A text search was the obvious implementation and it was wrong: it
    matched the names inside comments, so writing a comment ABOUT an
    unenforced entitlement made it look enforced. (That is not
    hypothetical -- it happened, and the companion test below caught it.)

    So walk the AST instead and count only two things as a read:
      * attribute access, `ctx.entitlements.terraform_zip`
      * a string literal passed to one of the enforcement helpers,
        `require_feature("terraform_zip", ...)`

    `plans.py` defines the fields and `billing_api.py` only renders them
    for the pricing page, so neither counts as a place that can refuse a
    request.
    """
    import ast
    import pathlib

    helpers = {"require_feature", "check_count", "consume_quota", "check_archetype"}
    found: set[str] = set()
    root = pathlib.Path(__file__).resolve().parent.parent / "whichcloud"

    for path in root.rglob("*.py"):
        if path.name in {"plans.py", "billing_api.py"}:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                found.add(node.attr)
            elif isinstance(node, ast.Call):
                name = getattr(node.func, "id", None) or getattr(
                    node.func, "attr", None
                )
                if name in helpers:
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            found.add(arg.value)
    return found


def test_every_entitlement_field_is_enforced_somewhere():
    """A field here with no check reading it is a marketing claim."""
    read = _entitlements_read_in_code()
    skip = set(plans.Entitlements.DISPLAY_ONLY) | set(
        plans.Entitlements.NOT_YET_BUILT
    )
    fields = [f for f in vars(plans.Entitlements()).keys() if f not in skip]
    unenforced = [f for f in fields if f not in read]
    assert not unenforced, (
        f"sold on /pricing but nothing refuses a request over it: {unenforced}. "
        f"Either enforce it or add it to Entitlements.NOT_YET_BUILT."
    )


def test_the_unbuilt_features_are_not_quietly_enforced():
    """The other direction: if one of these grew a real check, say so.

    Keeps NOT_YET_BUILT from becoming a stale excuse list that hides
    working enforcement and makes the suite claim less than it does.
    """
    read = _entitlements_read_in_code()
    now_enforced = [f for f in plans.Entitlements.NOT_YET_BUILT if f in read]
    assert not now_enforced, (
        f"{now_enforced} is enforced now -- remove it from NOT_YET_BUILT"
    )


def test_the_enforcement_check_does_not_count_comments():
    """Guards the test above, which was wrong in exactly this way once."""
    read = _entitlements_read_in_code()
    # `iac_environments` appears in an iac_api.py comment explaining why it
    # is NOT gated there. Parsing must not mistake that for enforcement.
    assert "iac_environments" not in read


def test_the_limits_sold_on_the_pricing_page_are_the_ones_enforced():
    """The specific numbers `/pricing` advertises, pinned to entitlements.

    These are the claims the page makes in prose. Each was unenforced
    before this module existed, and a drift between copy and code here is
    either a billing bug or a false advertisement.
    """
    free = plans.entitlements_for("free")
    pro = plans.entitlements_for("pro")
    team = plans.entitlements_for("team")

    assert free.estimates_per_month == 10         # "10 / month"
    assert free.archetypes == ("web_app",)        # "Web apps only"
    assert free.cloud_accounts == 0
    assert free.terraform_zip is False            # preview only
    assert pro.estimates_per_month == plans.UNLIMITED
    assert pro.cloud_accounts == 1                # "Connect 1 live AWS account"
    assert pro.saved_projects == 25               # "up to 25"
    assert pro.bill_audit_mb == 50                # "up to 50MB"
    assert pro.iac_environments is False
    assert team.cloud_accounts == 5               # "up to 5 cloud accounts"
    assert team.saved_projects == plans.UNLIMITED
    assert team.iac_environments is True


# ---------------------------------------------------------------- the routes


def test_the_catalog_route_is_public_and_matches_plans_py():
    from whichcloud.api import app

    body = TestClient(app).get("/billing/plans").json()
    assert [p["id"] for p in body["plans"]] == list(plans.PLAN_IDS)
    by_id = {p["id"]: p for p in body["plans"]}
    assert by_id["pro"]["price"]["usd"]["monthly_cents"] == 2_900
    assert by_id["pro"]["price"]["inr"]["monthly_paise"] == 249_000


def test_the_catalog_names_which_features_are_not_built_yet():
    """`/pricing` shows a check mark beside everything a plan grants, and
    three of those grants have no implementation behind them. The page
    cannot tell which from `features` alone -- `team_workspaces: true`
    looks identical whether the workspace exists or not -- so the catalog
    publishes the registry and the page labels those bullets instead.

    Asserted against `Entitlements.NOT_YET_BUILT` rather than a literal
    list, because the failure worth catching is the two drifting: a
    feature that ships and keeps its "coming soon" badge, or one that is
    quietly removed from the registry while still unbuilt.
    """
    from whichcloud.api import app

    body = TestClient(app).get("/billing/plans").json()
    assert body["not_yet_built"] == list(plans.Entitlements.NOT_YET_BUILT)

    # Every name must be a real entitlement field, or the page is labelling
    # a bullet that no plan actually grants -- and a typo here would be
    # invisible: an unknown key simply never matches anything.
    fields = {f.name for f in dataclasses.fields(plans.Entitlements)}
    assert set(body["not_yet_built"]) <= fields

    # And each one must still be GRANTED somewhere, otherwise it belongs in
    # `notIncluded`, not behind a "coming soon" label on a tier being sold.
    for feature in body["not_yet_built"]:
        assert any(
            p["features"].get(feature) for p in body["plans"]
        ), f"{feature} is sold by no plan; it is not 'coming soon', it is absent"


def test_billing_routes_need_a_token():
    from whichcloud.api import app

    client = TestClient(app)
    assert client.get("/billing/me").status_code == 401
    assert client.post(
        "/billing/checkout", json={"plan_id": "pro", "currency": "usd"}
    ).status_code == 401
    assert client.post("/billing/cancel").status_code == 401


def test_an_unsigned_webhook_never_reaches_the_store():
    from whichcloud.api import app

    before = billing_store.event_count()
    resp = TestClient(app).post(
        "/billing/webhook/stripe", json=stripe_event()
    )
    assert resp.status_code in (400, 503)
    assert billing_store.event_count() == before


# ------------------------------------------------- checkout failure paths
#
# None of these touch the network. The point is that a gateway saying no, or
# not answering at all, produces a typed error with a readable message --
# not an unhandled exception that becomes a 500 and tells the person
# nothing. A checkout that fails obscurely is a checkout nobody completes.


def _checkout_request(**over):
    base = dict(
        user_id=USER, plan_id="pro", currency="usd",
        amount_minor=2900, plan_name="Pro Engineer",
        success_url="https://app.example/ok", cancel_url="https://app.example/no",
    )
    base.update(over)
    return payments.CheckoutRequest(**base)


def test_stripe_declining_a_checkout_is_a_typed_error(stripe_gw, monkeypatch):
    def refuse(*_a, **_k):
        return httpx.Response(
            status_code=400,
            json={"error": {"message": "Invalid API Key provided: sk_test_***"}},
            request=httpx.Request("POST", "https://api.stripe.com"),
        )

    monkeypatch.setattr(httpx, "post", refuse)
    with pytest.raises(payments.GatewayError) as caught:
        stripe_gw.create_checkout(_checkout_request())
    assert "Invalid API Key" in str(caught.value)


def test_an_unreachable_stripe_is_a_typed_error(stripe_gw, monkeypatch):
    def boom(*_a, **_k):
        raise httpx.ConnectError("no route to host")

    monkeypatch.setattr(httpx, "post", boom)
    with pytest.raises(payments.GatewayError, match="could not reach Stripe"):
        stripe_gw.create_checkout(_checkout_request())


def test_a_stripe_session_without_a_url_is_refused(stripe_gw, monkeypatch):
    """A 200 with no `url` would otherwise redirect the browser to ""."""
    monkeypatch.setattr(
        httpx, "post",
        lambda *_a, **_k: httpx.Response(
            200, json={"id": "cs_1"},
            request=httpx.Request("POST", "https://api.stripe.com"),
        ),
    )
    with pytest.raises(payments.GatewayError, match="no checkout URL"):
        stripe_gw.create_checkout(_checkout_request())


def test_stripe_is_told_the_price_from_plans_not_from_the_request(
    stripe_gw, monkeypatch
):
    """The amount on the wire must be the one this module computed."""
    seen: dict = {}

    def capture(url, **kwargs):
        seen.update(dict(kwargs.get("data") or []))
        return httpx.Response(
            200, json={"id": "cs_1", "url": "https://checkout.stripe.com/x"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", capture)
    plan = plans.get_plan("team")
    stripe_gw.create_checkout(
        _checkout_request(
            plan_id="team", amount_minor=plan.price_minor("usd"), plan_name=plan.name
        )
    )
    assert seen["line_items[0][price_data][unit_amount]"] == "9900"
    # The Clerk user id has to survive to the webhook, on BOTH objects: a
    # renewal carries the subscription's metadata, not the session's.
    assert seen["client_reference_id"] == USER
    assert seen["subscription_data[metadata][user_id]"] == USER
    assert seen["subscription_data[metadata][plan_id]"] == "team"


def test_a_repeated_checkout_click_reuses_one_session(stripe_gw, monkeypatch):
    """Double-clicking Upgrade must not create two subscriptions."""
    keys: list[str] = []

    def capture(url, **kwargs):
        keys.append((kwargs.get("headers") or {}).get("Idempotency-Key", ""))
        return httpx.Response(
            200, json={"id": "cs_1", "url": "https://checkout.stripe.com/x"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", capture)
    stripe_gw.create_checkout(_checkout_request())
    stripe_gw.create_checkout(_checkout_request())
    assert keys[0] == keys[1] != ""


def test_an_annual_checkout_asks_for_a_yearly_interval(stripe_gw, monkeypatch):
    seen: dict = {}

    def capture(url, **kwargs):
        seen.update(dict(kwargs.get("data") or []))
        return httpx.Response(
            200, json={"id": "cs_1", "url": "https://checkout.stripe.com/x"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", capture)
    stripe_gw.create_checkout(_checkout_request(annual=True))
    assert seen["line_items[0][price_data][recurring][interval]"] == "year"


def test_razorpay_reuses_a_plan_it_already_created(razorpay_gw, monkeypatch):
    """Razorpay needs a Plan object before a Subscription; creating a new
    one per checkout would litter the account and lose the price history."""
    posts: list[str] = []

    def fake(url, **kwargs):
        posts.append(url)
        payload = (
            {"id": "plan_rzp_1"} if url.endswith("/plans")
            else {"id": "sub_rzp_1", "short_url": "https://rzp.io/i/abc"}
        )
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake)
    req = _checkout_request(currency="inr", amount_minor=249_000)
    first = razorpay_gw.create_checkout(req)
    second = razorpay_gw.create_checkout(req)
    assert first.url == second.url == "https://rzp.io/i/abc"
    assert sum(1 for u in posts if u.endswith("/plans")) == 1, "created a second plan"


def test_changing_a_price_creates_a_new_razorpay_plan(razorpay_gw, monkeypatch):
    """The amount is in the cache key on purpose: otherwise a price change
    in plans.py would keep charging the old one forever."""
    created: list[int] = []

    def fake(url, **kwargs):
        if url.endswith("/plans"):
            created.append((kwargs["json"]["item"])["amount"])
            return httpx.Response(
                200, json={"id": f"plan_{len(created)}"},
                request=httpx.Request("POST", url),
            )
        return httpx.Response(
            200, json={"id": "sub_1", "short_url": "https://rzp.io/i/abc"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx, "post", fake)
    razorpay_gw.create_checkout(_checkout_request(currency="inr", amount_minor=249_000))
    razorpay_gw.create_checkout(_checkout_request(currency="inr", amount_minor=299_000))
    assert created == [249_000, 299_000]


def test_razorpay_declining_is_a_typed_error(razorpay_gw, monkeypatch):
    monkeypatch.setattr(
        httpx, "post",
        lambda url, **_k: httpx.Response(
            401, json={"error": {"description": "Authentication failed"}},
            request=httpx.Request("POST", url),
        ),
    )
    with pytest.raises(payments.GatewayError, match="Authentication failed"):
        razorpay_gw.create_checkout(_checkout_request(currency="inr"))


def test_an_anonymous_quota_message_does_not_quote_the_free_plans_limit():
    """The anonymous bucket gets ANON_ESTIMATES_PER_MONTH (5), and the Free
    plan grants 3. The refusal read "The Starter / Free plan includes 5
    architecture estimates per month" -- so someone who hit the limit was
    told, by the product, that signing up would give them five. It gives
    them three."""
    from whichcloud import entitlements

    anon = entitlements.PlanContext(
        user_id="anon:203.0.113.9",
        plan_id="free",
        entitlements=dataclasses.replace(
            plans.entitlements_for("free"),
            estimates_per_month=entitlements.ANON_ESTIMATES_PER_MONTH,
        ),
        status="anonymous",
    )
    assert anon.is_anonymous

    for _ in range(entitlements.ANON_ESTIMATES_PER_MONTH):
        with entitlements.consume_quota(
            anon, entitlements.ESTIMATES, "estimates_per_month", "estimates"
        ) as guard:
            guard.keep()

    with pytest.raises(HTTPException) as caught:
        entitlements.consume_quota(
            anon, entitlements.ESTIMATES, "estimates_per_month", "estimates"
        )

    said = caught.value.detail["detail"]
    free_grant = plans.entitlements_for("free").estimates_per_month
    assert plans.get_plan("free").name not in said, (
        "an anonymous limit must not be attributed to a plan whose real "
        f"allowance is {free_grant}, not {entitlements.ANON_ESTIMATES_PER_MONTH}"
    )
    assert "without an account" in said


def test_a_signed_in_quota_message_still_names_the_plan():
    """The branch above must not swallow the normal case: a paying or free
    signed-in caller should be told which plan's limit they met."""
    from whichcloud import entitlements

    user = entitlements.PlanContext(
        user_id="user_quota_named",
        plan_id="free",
        entitlements=plans.entitlements_for("free"),
        status="active",
    )
    assert not user.is_anonymous

    for _ in range(plans.entitlements_for("free").estimates_per_month):
        with entitlements.consume_quota(
            user, entitlements.ESTIMATES, "estimates_per_month", "estimates"
        ) as guard:
            guard.keep()

    with pytest.raises(HTTPException) as caught:
        entitlements.consume_quota(
            user, entitlements.ESTIMATES, "estimates_per_month", "estimates"
        )
    assert plans.get_plan("free").name in caught.value.detail["detail"]
