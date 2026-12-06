"""The `/audit` HTTP route, which had no tests at all.

tests/test_billing_audit.py is thorough about `billing_audit.audit()` --
the parser, the findings, the trade-offs -- and calls it directly. Nothing
exercised the ROUTE, so nothing noticed that the browser client never sent
a session token: `api.audit()` in lib/api.ts took no token argument and
set no Authorization header, so "Audit bill" (a top-level nav item)
answered 401 for every visitor, signed in or not, and rendered the raw
string "Send the Clerk session token as `Authorization: Bearer <token>`"
in a red box.

These tests pin the contract that client now depends on: who may call it,
what a refusal looks like, and that the size ceiling is the plan's.
"""

from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient

from whichcloud import plans

CSV = (
    "lineItem/UsageStartDate,lineItem/ProductCode,product/region,"
    "lineItem/UnblendedCost,lineItem/UsageType\n"
    "2026-11-01,AmazonEC2,ap-south-1,120.50,BoxUsage:t3.large\n"
    "2026-11-02,AmazonRDS,ap-south-1,88.20,InstanceUsage:db.t3.large\n"
    "2026-11-03,AmazonS3,ap-south-1,12.00,TimedStorage-ByteHrs\n"
)


def _upload(client: TestClient, token: str | None = None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post(
        "/audit",
        files={"file": ("bill.csv", io.BytesIO(CSV.encode()), "text/csv")},
        headers=headers,
    )


@pytest.fixture
def client():
    from whichcloud.api import app

    return TestClient(app)


def test_an_anonymous_upload_is_refused():
    """401, not 402. The distinction matters to the client: one is fixed
    by signing in and the other by paying, and the page shows a different
    thing for each."""
    from whichcloud.api import app

    app.dependency_overrides.clear()
    assert _upload(TestClient(app)).status_code == 401


def test_the_free_plan_is_refused_with_an_upgrade_offer(client, monkeypatch):
    """Free has `bill_audit_mb=0`, so the audit is not merely limited for
    it -- it is not included. The refusal must carry the structured body
    the UI renders as an upgrade card, because a 402 whose detail is a
    bare string used to reach the browser as the literal text
    "[object Object]"."""
    from whichcloud.api import app
    from whichcloud.auth import current_owner

    app.dependency_overrides[current_owner] = lambda: "free_user"
    try:
        resp = _upload(client)
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 402
    detail = resp.json()["detail"]
    assert isinstance(detail, dict), "the UI reads fields off this object"
    assert detail["upgrade_to"] == "pro"
    assert detail["upgrade_url"] == "/pricing"
    assert "detail" in detail and detail["detail"]


def test_a_paid_plan_reads_the_bill(client, everyone_on_a_paid_plan):
    """The path that was unreachable: a signed-in caller on a plan that
    includes the audit gets a report."""
    from whichcloud.api import app
    from whichcloud.auth import current_owner

    app.dependency_overrides[current_owner] = lambda: "paying_user"
    try:
        resp = _upload(client)
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["lines_read"] == 3
    assert body["total_monthly_usd"] == pytest.approx(220.70, abs=0.01)


def test_the_size_ceiling_comes_from_the_plan_not_a_constant():
    """The upload label said a flat "Up to 25 MB" and the route enforced
    50 on Pro and 200 on Team, so the paid tiers were capped BELOW what
    they were sold and Free was promised an upload it cannot make. 25 is
    not any plan's allowance; assert that, so nobody reintroduces it."""
    allowances = {p.id: p.entitlements.bill_audit_mb for p in plans.all_plans()}
    assert allowances["free"] == 0
    assert allowances["pro"] == 50
    assert allowances["team"] == 200
    assert 25 not in allowances.values()
