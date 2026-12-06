"""`/describe/terraform/inspect` was the whole paid export, free.

`/describe/export.tf` refuses an anonymous caller with a 401 and needs
`terraform_zip` -- Pro and up -- because /pricing sells Free a "Single-file
starter Terraform preview" and the production multi-module ZIP from Pro.

Its neighbour `/describe/terraform/inspect` returns the same generated
project as `{filename: content}` and had no dependency at all: no identity,
no entitlement, no quota. Anonymously it answered 200 with all fifteen
files -- main.tf, the four modules, variables.tf, outputs.tf,
terraform.tfvars and environments/*.tfvars, the last of which /pricing marks
`free: false` by name -- and because it never touched the estimate
allowance, it answered that way without limit. /terraform calls it on every
page load.
"""

import pytest
from fastapi.testclient import TestClient

from whichcloud import billing_store, entitlements, plans
from whichcloud.api import app

from .test_api import needs_db

WORKLOAD = {
    "description": "a billing system for 40 retail stores in India",
    "option": "Most optimized",
    "provider": "aws",
    "environment": "prod",
}

#: Named in /pricing's comparison table as Pro-and-up, so a Free or
#: anonymous caller must never receive one of these.
PAID_FILES = {
    "variables.tf",
    "terraform.tfvars",
    "environments/dev.tfvars",
    "environments/prod.tfvars",
    "modules/vpc.tf",
    "modules/compute.tf",
    "modules/database.tf",
    "modules/storage.tf",
}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def with_allowance(monkeypatch):
    """An anonymous caller who has NOT spent their trial estimates.

    Without this the quota check refuses first and the entitlement trim --
    the other half of the fix -- never runs, so the test would pass for the
    wrong reason.
    """
    monkeypatch.setattr(billing_store, "get_usage", lambda user_id, feature: 0)


def _as(plan_id: str):
    """Act as a signed-in caller on `plan_id`.

    BOTH context dependencies. `optional_plan_context` admits an anonymous
    caller on an IP-keyed bucket; `plan_context` requires a signed-in one
    and is what `require_feature` is built on, so overriding only the first
    left the gated routes answering 401 regardless of the plan.
    """
    ctx = entitlements.PlanContext(
        user_id=f"user-on-{plan_id}",
        plan_id=plan_id,
        entitlements=plans.get_plan(plan_id).entitlements,
        status="active",
    )
    app.dependency_overrides[entitlements.optional_plan_context] = lambda: ctx
    app.dependency_overrides[entitlements.plan_context] = lambda: ctx


@needs_db
def test_an_anonymous_caller_gets_the_preview_not_the_paid_export(
    client, with_allowance
):
    body = client.post("/describe/terraform/inspect", json=WORKLOAD).json()

    assert body["files"], "the Free preview is a sold feature; it must arrive"
    assert set(body["files"]) == {"main.tf"}
    leaked = PAID_FILES & set(body["files"])
    assert not leaked, f"paid files handed to an anonymous caller: {sorted(leaked)}"


@needs_db
def test_the_free_plan_gets_the_preview_too(client, with_allowance):
    _as("free")
    body = client.post("/describe/terraform/inspect", json=WORKLOAD).json()
    assert set(body["files"]) == {"main.tf"}
    assert not PAID_FILES & set(body["files"])


@needs_db
def test_a_withheld_export_says_so_rather_than_looking_broken(client, with_allowance):
    """A file tree quietly one file long reads as a broken generator."""
    body = client.post("/describe/terraform/inspect", json=WORKLOAD).json()

    assert body["preview_only"] is True
    # Every file held back is named, so the page can say what Pro contains
    # instead of showing an unexplained gap.
    assert PAID_FILES <= set(body["withheld"])
    assert "main.tf" not in body["withheld"], "what you got is not withheld"


@needs_db
def test_pro_gets_the_whole_project(client, with_allowance):
    """The gate must not break what Pro pays for."""
    _as("pro")
    body = client.post("/describe/terraform/inspect", json=WORKLOAD).json()

    assert PAID_FILES <= set(body["files"])
    assert body["preview_only"] is False
    assert body["withheld"] == []


@needs_db
def test_the_price_and_the_options_survive_the_trim(client, with_allowance):
    """Free is sold the preview AND the pricing -- only the files are gated."""
    body = client.post("/describe/terraform/inspect", json=WORKLOAD).json()

    assert body["monthly_cost"] > 0
    assert body["region"]
    assert body["all_options"], "the tier switcher is not a paid feature"


@needs_db
def test_a_spent_allowance_refuses_instead_of_serving_the_export(client, monkeypatch):
    """The unlimited half of the hole.

    inspect ran the planner with no quota involvement, so once /describe
    started refusing at 5, inspect kept answering -- forever.
    """
    monkeypatch.setattr(billing_store, "get_usage", lambda user_id, feature: 999)

    response = client.post("/describe/terraform/inspect", json=WORKLOAD)

    assert response.status_code == 402
    detail = response.json()["detail"]
    assert "architecture estimates" in detail["detail"]
    assert detail["upgrade_to"]


@needs_db
def test_checking_the_allowance_does_not_spend_one(client, monkeypatch):
    """/terraform fires /describe and inspect for the same description.

    If inspect consumed a unit too, opening the page once would cost two of
    three monthly estimates.
    """
    spent: list[tuple] = []
    monkeypatch.setattr(billing_store, "get_usage", lambda user_id, feature: 0)
    monkeypatch.setattr(
        billing_store,
        "consume",
        lambda user_id, feature: spent.append((user_id, feature)) or 1,
    )

    client.post("/describe/terraform/inspect", json=WORKLOAD)

    assert spent == [], "inspect must check the allowance, not charge it"


# ── the same hole, at /plan ─────────────────────────────────────────────
#
# Auditing every route that runs the planner found two more:
#
#   POST /plan/export.tf   planning.build + generator.generate, NO gate
#   POST /plan             planning.build,                      NO gate
#
# /plan/export.tf is wired to a live download button in PlanView.tsx and
# answered 200 with the whole ZIP -- main.tf, variables.tf, outputs.tf,
# environments/dev.tfvars, environments/prod.tfvars, README.md -- to an
# anonymous caller, while /describe/export.tf refused the identical payload
# with a 401. /plan returned three priced architectures without limit while
# /describe refused at five, which made the allowance a property of one
# route rather than of the service.


@needs_db
def test_the_plan_zip_refuses_an_anonymous_caller(client):
    """It answered 200 with the full project, beside a 401'ing twin."""
    response = client.post(
        "/plan/export.tf",
        json={"description": "a billing system for 40 retail stores", "tier": "tier_2"},
    )
    assert response.status_code in (401, 402), (
        f"the production ZIP was served to an anonymous caller: "
        f"{response.status_code}, {response.headers.get('content-type')}"
    )
    assert "zip" not in (response.headers.get("content-type") or "")


@needs_db
def test_the_plan_zip_still_reaches_a_plan_that_bought_it(client):
    _as("pro")
    response = client.post(
        "/plan/export.tf",
        json={"description": "a billing system for 40 retail stores", "tier": "tier_2"},
    )
    assert response.status_code == 200
    assert "zip" in response.headers["content-type"]


@needs_db
def test_a_priced_plan_spends_the_estimate_allowance(client, monkeypatch):
    """Ungated, /plan was an unlimited /describe.

    Asserts the NET: QuotaGuard takes the unit on entry and gives it back on
    exit unless `keep()` was called, so recording only `consume` would pass
    for a route that charges and refunds. `release` has to not happen.
    """
    taken: list[str] = []
    given_back: list[str] = []
    monkeypatch.setattr(billing_store, "get_usage", lambda user_id, feature: 0)
    monkeypatch.setattr(
        billing_store, "consume", lambda u, f: taken.append(f) or 1
    )
    monkeypatch.setattr(
        billing_store, "release", lambda u, f, window=None: given_back.append(f)
    )

    response = client.post(
        "/plan",
        json={
            "description": (
                "a billing system for 40 retail stores in India with "
                "200 orders a minute"
            )
        },
    )

    assert response.status_code == 200
    assert response.json()["tiers"], "this description has to price, or the test proves nothing"
    assert taken == [entitlements.ESTIMATES]
    assert given_back == [], "a priced answer keeps the unit"


@needs_db
def test_an_unpriced_plan_costs_nothing(client, monkeypatch):
    """A refusal is not a product. The guard gives the unit back."""
    given_back: list[str] = []
    monkeypatch.setattr(billing_store, "get_usage", lambda user_id, feature: 0)
    monkeypatch.setattr(billing_store, "consume", lambda u, f: 1)
    monkeypatch.setattr(
        billing_store, "release", lambda u, f, window=None: given_back.append(f)
    )

    body = client.post("/plan", json={"description": "x"}).json()

    if not body.get("tiers"):
        assert given_back == [entitlements.ESTIMATES]


@needs_db
def test_plan_refuses_once_the_allowance_is_spent(client, monkeypatch):
    monkeypatch.setattr(billing_store, "get_usage", lambda user_id, feature: 999)

    response = client.post("/plan", json={"description": "a shop for 40 stores"})

    assert response.status_code == 402
    assert "architecture estimates" in response.json()["detail"]["detail"]
