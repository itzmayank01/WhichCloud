"""The UPI rail: what a payer's word is worth, and who can grant a plan.

This rail has no signature. A gateway webhook proves money moved; a
person typing "I sent it" proves nothing, and the whole point of the
module under test is that the second thing is treated as the second
thing. So these tests are about exactly one property and its edges:

    nothing but an operator's approval writes a subscription.

Everything else here guards a way that property could be lost quietly --
a payer approving their own payment, an approval applied twice, a price
taken from the request, a payee read from a literal instead of the
environment, a reference belonging to somebody else.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from whichcloud import billing_store, entitlements, plans
from whichcloud.payments import upi_manual

PAYER = "user_payer_001"
OTHER = "user_payer_002"
OPERATOR = "user_operator_999"

VPA = "operator@okhdfcbank"
PAYEE = "A Operator"


@pytest.fixture(autouse=True)
def clean_store(monkeypatch, tmp_path):
    """SQLite in a temp file, and never a real Postgres."""
    monkeypatch.setattr(billing_store, "DSN", "")
    monkeypatch.setattr(
        billing_store, "_SQLITE_FILE", str(tmp_path / "upi_test.db")
    )
    billing_store._backend = None
    yield
    billing_store._backend = None


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv(upi_manual.VPA_ENV, VPA)
    monkeypatch.setenv(upi_manual.PAYEE_ENV, PAYEE)
    monkeypatch.setenv(upi_manual.REVIEW_HOURS_ENV, "12")


@pytest.fixture
def off(monkeypatch):
    monkeypatch.delenv(upi_manual.VPA_ENV, raising=False)
    monkeypatch.delenv(upi_manual.PAYEE_ENV, raising=False)


def client_as(user_id: str) -> TestClient:
    """A TestClient whose caller is `user_id`, with their real plan."""
    from whichcloud.api import app
    from whichcloud.auth import current_owner

    app.dependency_overrides[current_owner] = lambda: user_id
    app.dependency_overrides[entitlements.plan_context] = (
        lambda: entitlements.context_for(user_id)
    )
    return TestClient(app)


def release() -> None:
    from whichcloud.api import app
    from whichcloud.auth import current_owner

    app.dependency_overrides.pop(current_owner, None)
    app.dependency_overrides.pop(entitlements.plan_context, None)


@pytest.fixture(autouse=True)
def _release_overrides():
    yield
    release()


@pytest.fixture
def operators(monkeypatch):
    monkeypatch.setenv(entitlements.UNLIMITED_OWNERS_ENV, OPERATOR)


# ------------------------------------------------------------ configuration


def test_no_vpa_means_the_rail_is_absent_not_permissive(off):
    assert upi_manual.available() is False
    with pytest.raises(upi_manual.UpiUnavailable):
        upi_manual.payee()


def test_an_order_without_a_payee_is_503_not_a_blank_qr(off):
    body = client_as(PAYER).post(
        "/billing/upi/order", json={"plan_id": "pro", "annual": False}
    )
    assert body.status_code == 503
    assert upi_manual.VPA_ENV in body.json()["detail"]


def test_a_malformed_vpa_is_refused_rather_than_shown_to_a_payer(monkeypatch):
    """A typo'd VPA sends real money somewhere unrecoverable."""
    monkeypatch.setenv(upi_manual.PAYEE_ENV, PAYEE)
    for bad in ("operator okhdfcbank", "operator@", "@okhdfcbank",
                "upi://pay?pa=x@y", "operator@@okhdfcbank", ""):
        monkeypatch.setenv(upi_manual.VPA_ENV, bad)
        assert upi_manual.available() is False, bad


def test_a_vpa_pasted_with_whitespace_still_works(monkeypatch):
    """Copied from a bank dashboard, it arrives with a trailing space.

    Stripped rather than refused: the operator's intent is unambiguous,
    and the alternative is a rail that is silently off because of an
    invisible character.
    """
    monkeypatch.setenv(upi_manual.PAYEE_ENV, PAYEE)
    monkeypatch.setenv(upi_manual.VPA_ENV, f"  {VPA} ")
    assert upi_manual.payee().vpa == VPA


def test_a_vpa_without_a_payee_name_refuses_to_ask_for_money(monkeypatch):
    monkeypatch.setenv(upi_manual.VPA_ENV, VPA)
    monkeypatch.delenv(upi_manual.PAYEE_ENV, raising=False)
    assert upi_manual.available() is False
    assert upi_manual.PAYEE_ENV in upi_manual.unavailable_reason()


def test_the_payee_is_never_a_literal_in_the_source():
    """The one configuration error that costs a customer their money.

    A default, an example, or a placeholder VPA in this module would all
    be indistinguishable from a real one to a payer's UPI app.
    """
    source = (upi_manual.__file__ or "")
    text = open(source, encoding="utf-8").read()
    # No `name@psp` anywhere outside a regex character class. The grammar
    # itself contains '@', so look for the shape of an actual address.
    import re
    for match in re.finditer(r"[A-Za-z0-9._-]{3,}@[A-Za-z][A-Za-z0-9.-]{2,}", text):
        found = match.group(0)
        assert found.startswith("name@"), f"looks like a real VPA: {found}"


def test_review_hours_are_clamped_not_trusted(monkeypatch):
    monkeypatch.setenv(upi_manual.REVIEW_HOURS_ENV, "0")
    assert upi_manual.review_hours() == 1
    monkeypatch.setenv(upi_manual.REVIEW_HOURS_ENV, "100000")
    assert upi_manual.review_hours() == 14 * 24
    monkeypatch.setenv(upi_manual.REVIEW_HOURS_ENV, "not a number")
    assert upi_manual.review_hours() == upi_manual.DEFAULT_REVIEW_HOURS


# ------------------------------------------------------------- the URI


def test_the_amount_in_the_uri_is_exact_rupees(configured):
    assert upi_manual.amount_major(249_000) == "2490.00"
    assert upi_manual.amount_major(1) == "0.01"
    assert upi_manual.amount_major(2_490_050) == "24900.50"


def test_the_uri_carries_the_payee_amount_and_reference(configured):
    uri = upi_manual.payment_uri(
        249_000, "WC-23456789", payee_info=upi_manual.payee()
    )
    assert uri.startswith("upi://pay?")
    assert "pa=operator%40okhdfcbank" in uri
    assert "am=2490.00" in uri
    assert "cu=INR" in uri
    assert "WC-23456789" in uri


def test_references_are_unambiguous_on_a_phone_screen():
    """Read off a screen, typed into a bank app. No O/0, I/1 or U."""
    for _ in range(200):
        ref = upi_manual.new_reference()
        assert upi_manual.valid_reference(ref)
        body = ref[len(upi_manual.REFERENCE_PREFIX):]
        assert not set(body) & set("OIU01"), ref


def test_a_payer_reference_is_normalized_or_refused():
    assert upi_manual.clean_payer_ref(" 1234 5678 9012 ") == "123456789012"
    assert upi_manual.clean_payer_ref("abc123def") == "ABC123DEF"
    for bad in ("", "123", "x" * 50, "12345;DROP", "12 34"):
        with pytest.raises(ValueError):
            upi_manual.clean_payer_ref(bad)


# --------------------------------------------------- ordering and claiming


def test_the_amount_comes_from_plans_not_the_request(configured):
    """There is no amount field to tamper with -- as with card checkout."""
    order = client_as(PAYER).post(
        "/billing/upi/order",
        json={"plan_id": "pro", "annual": False, "amount_minor": 100},
    ).json()
    assert order["amount_minor"] == plans.get_plan("pro").price_minor("inr")
    assert order["amount_minor"] != 100


def test_an_annual_order_is_twelve_months_of_the_annual_rate(configured):
    order = client_as(PAYER).post(
        "/billing/upi/order", json={"plan_id": "pro", "annual": True}
    ).json()
    pro = plans.get_plan("pro")
    assert order["amount_minor"] == pro.annual_inr_paise_per_month * 12
    assert order["period_days"] == upi_manual.ANNUAL_DAYS


def test_free_and_enterprise_cannot_be_bought_this_way(configured):
    client = client_as(PAYER)
    for plan_id in ("free", "enterprise"):
        resp = client.post("/billing/upi/order", json={"plan_id": plan_id})
        assert resp.status_code == 400, plan_id


def test_pressing_upgrade_twice_reuses_one_reference(configured):
    client = client_as(PAYER)
    first = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    second = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    assert first["reference"] == second["reference"]
    assert len(billing_store.list_manual_payments(
        (upi_manual.AWAITING_PAYMENT,)
    )) == 1


def test_a_price_change_does_not_reuse_the_old_request(configured, monkeypatch):
    client = client_as(PAYER)
    first = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()

    import dataclasses
    dearer = dataclasses.replace(
        plans.get_plan("pro"), price_inr_paise=299_000
    )
    monkeypatch.setattr(plans, "get_plan", lambda pid: (
        dearer if pid == "pro" else plans._CATALOG[pid]
    ))
    second = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    assert second["reference"] != first["reference"]
    assert second["amount_minor"] == 299_000


def test_submitting_a_reference_grants_nothing(configured):
    """The property this whole rail is built around."""
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    resp = client.post(
        f"/billing/upi/order/{order['reference']}/submitted",
        json={"payer_ref": "123456789012"},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == upi_manual.AWAITING_REVIEW
    assert resp.json()["granted"] is False
    assert entitlements.plan_id_for(PAYER) == "free"
    assert billing_store.get_subscription(PAYER) is None


def test_a_double_tap_on_submit_is_a_no_op(configured):
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    ref = order["reference"]
    first = client.post(
        f"/billing/upi/order/{ref}/submitted", json={"payer_ref": "123456789012"}
    ).json()
    second = client.post(
        f"/billing/upi/order/{ref}/submitted", json={"payer_ref": "999999999999"}
    ).json()
    assert first["status"] == second["status"] == upi_manual.AWAITING_REVIEW
    # The first reference stands; a second submission cannot overwrite it.
    assert billing_store.get_manual_payment(ref)["payer_ref"] == "123456789012"


def test_a_nonsense_payer_reference_is_rejected(configured):
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    resp = client.post(
        f"/billing/upi/order/{order['reference']}/submitted",
        json={"payer_ref": "no"},
    )
    assert resp.status_code == 400
    assert billing_store.get_manual_payment(
        order["reference"]
    )["status"] == upi_manual.AWAITING_PAYMENT


def test_somebody_elses_reference_is_a_404(configured):
    order = client_as(PAYER).post(
        "/billing/upi/order", json={"plan_id": "pro"}
    ).json()
    release()
    resp = client_as(OTHER).get(f"/billing/upi/order/{order['reference']}")
    assert resp.status_code == 404


def test_the_vpa_is_not_served_once_the_request_is_submitted(configured):
    """Where to send money is only shown while money is still to be sent."""
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    assert order["vpa"] == VPA and order["upi_uri"].startswith("upi://")
    client.post(
        f"/billing/upi/order/{order['reference']}/submitted",
        json={"payer_ref": "123456789012"},
    )
    after = client.get(f"/billing/upi/order/{order['reference']}").json()
    assert "vpa" not in after
    assert "upi_uri" not in after


# ---------------------------------------------------------------- approval


def test_a_payer_cannot_approve_their_own_payment(configured, operators):
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    client.post(
        f"/billing/upi/order/{order['reference']}/submitted",
        json={"payer_ref": "123456789012"},
    )
    resp = client.post(
        f"/billing/upi/review/{order['reference']}", json={"decision": "approve"}
    )
    assert resp.status_code == 403
    assert entitlements.plan_id_for(PAYER) == "free"


def test_the_review_queue_is_operator_only(configured, operators):
    assert client_as(PAYER).get("/billing/upi/review").status_code == 403
    release()
    assert client_as(OPERATOR).get("/billing/upi/review").status_code == 200


def test_with_no_operators_configured_nobody_can_approve(configured, monkeypatch):
    """Fails closed: an unset list entitles nobody to grant plans."""
    monkeypatch.delenv(entitlements.UNLIMITED_OWNERS_ENV, raising=False)
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    release()
    resp = client_as(OPERATOR).post(
        f"/billing/upi/review/{order['reference']}", json={"decision": "approve"}
    )
    assert resp.status_code == 403


def test_an_operator_approval_is_what_grants_the_plan(configured, operators):
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    client.post(
        f"/billing/upi/order/{order['reference']}/submitted",
        json={"payer_ref": "123456789012"},
    )
    assert entitlements.plan_id_for(PAYER) == "free"
    release()

    resp = client_as(OPERATOR).post(
        f"/billing/upi/review/{order['reference']}", json={"decision": "approve"}
    )
    assert resp.status_code == 200
    assert resp.json()["granted"] is True
    assert entitlements.plan_id_for(PAYER) == "pro"

    row = billing_store.get_subscription(PAYER)
    assert row["gateway"] == "upi"
    # Nothing to cancel at a gateway: a manual period ends, it does not renew.
    assert not row["gateway_subscription_id"]
    assert row["period_end"] > time.time()


def test_approving_twice_does_not_give_away_a_second_month(configured, operators):
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    release()
    operator = client_as(OPERATOR)
    first = operator.post(
        f"/billing/upi/review/{order['reference']}", json={"decision": "approve"}
    )
    assert first.status_code == 200
    end = billing_store.get_subscription(PAYER)["period_end"]

    again = operator.post(
        f"/billing/upi/review/{order['reference']}", json={"decision": "approve"}
    )
    assert again.status_code == 409
    assert billing_store.get_subscription(PAYER)["period_end"] == end


def test_a_renewal_extends_rather_than_truncates_the_paid_period(
    configured, operators
):
    """Approving a second month must not throw away days already paid for."""
    client = client_as(PAYER)
    first = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    release()
    client_as(OPERATOR).post(
        f"/billing/upi/review/{first['reference']}", json={"decision": "approve"}
    )
    after_first = billing_store.get_subscription(PAYER)["period_end"]
    release()

    second = client_as(PAYER).post(
        "/billing/upi/order", json={"plan_id": "pro"}
    ).json()
    assert second["reference"] != first["reference"]
    release()
    client_as(OPERATOR).post(
        f"/billing/upi/review/{second['reference']}", json={"decision": "approve"}
    )
    after_second = billing_store.get_subscription(PAYER)["period_end"]
    assert after_second == after_first + upi_manual.MONTHLY_DAYS * 86_400


def test_a_rejection_grants_nothing_and_says_why(configured, operators):
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    client.post(
        f"/billing/upi/order/{order['reference']}/submitted",
        json={"payer_ref": "123456789012"},
    )
    release()
    resp = client_as(OPERATOR).post(
        f"/billing/upi/review/{order['reference']}",
        json={"decision": "reject", "note": "No credit found for this UTR."},
    )
    assert resp.status_code == 200
    assert resp.json()["granted"] is False
    assert entitlements.plan_id_for(PAYER) == "free"
    release()

    me = client_as(PAYER).get("/billing/me").json()
    assert me["pending_payment"]["status"] == upi_manual.REJECTED
    assert "No credit found" in me["pending_payment"]["decided_note"]


def test_a_rejected_request_cannot_be_resubmitted(configured, operators):
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    release()
    client_as(OPERATOR).post(
        f"/billing/upi/review/{order['reference']}", json={"decision": "reject"}
    )
    release()
    resp = client_as(PAYER).post(
        f"/billing/upi/order/{order['reference']}/submitted",
        json={"payer_ref": "123456789012"},
    )
    assert resp.json()["status"] == upi_manual.REJECTED


def test_a_bad_decision_word_changes_nothing(configured, operators):
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    release()
    resp = client_as(OPERATOR).post(
        f"/billing/upi/review/{order['reference']}", json={"decision": "yes please"}
    )
    assert resp.status_code == 400
    assert billing_store.get_manual_payment(
        order["reference"]
    )["status"] == upi_manual.AWAITING_PAYMENT


# ---------------------------------------------------------- what pages read


def test_the_catalog_publishes_the_rail_separately_from_gateways(configured):
    from whichcloud.api import app

    body = TestClient(app).get("/billing/plans").json()
    assert body["manual_upi"]["available"] is True
    assert body["manual_upi"]["renews"] is False
    assert body["manual_upi"]["review_hours"] == 12
    # It is NOT a gateway, and must never be counted as one.
    assert "upi" not in body["gateways"]


def test_an_approved_payment_stops_showing_as_pending(configured, operators):
    client = client_as(PAYER)
    order = client.post("/billing/upi/order", json={"plan_id": "pro"}).json()
    assert client.get("/billing/me").json()["pending_payment"]["status"] == (
        upi_manual.AWAITING_PAYMENT
    )
    release()
    client_as(OPERATOR).post(
        f"/billing/upi/review/{order['reference']}", json={"decision": "approve"}
    )
    release()
    me = client_as(PAYER).get("/billing/me").json()
    assert me["pending_payment"] is None
    assert me["plan_id"] == "pro"
    assert me["cancellable"] is False
