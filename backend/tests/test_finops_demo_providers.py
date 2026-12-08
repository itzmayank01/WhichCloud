"""Demo mode must work for every provider, and its numbers must agree.

`/api/finops/*` refuses non-AWS providers with a 501 because presenting
invented money as somebody's real bill is worse than showing nothing. That
gate used to sit ABOVE the `account_id == "demo"` check, so it also caught
the sample dataset -- and /connect offered four providers whose demo link
led to "Live AZURE billing isn't built yet".

These tests pin both halves: demo answers for all four providers, and a
real account id still gets the 501 for everything but AWS.

The consistency assertions matter more than they look. Four views read the
same dataset through different routes, and a demo whose dashboard total
disagrees with its own report total teaches a reader to distrust the live
view too.

    .venv/bin/pytest tests/test_finops_demo_providers.py -q
"""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from whichcloud.api import app
from whichcloud.connections import demo_data

PROVIDERS = ("aws", "azure", "gcp", "github")
#: AWS's dataset predates this module and is a hand-written literal in
#: `aws_live`, so the derived-field invariants below apply to the three
#: built by `demo_data` itself.
DERIVED = ("azure", "gcp", "github")


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


# ── the routes answer at all ─────────────────────────────────────────────


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("route", ["live", "resources", "issues", "planning", "reports"])
def test_demo_answers_for_every_provider(client, provider, route):
    res = client.get(f"/api/finops/{route}?provider={provider}&account_id=demo")
    assert res.status_code == 200, f"{route}/{provider}: {res.text[:200]}"


@pytest.mark.parametrize("route", ["live", "resources", "issues", "planning", "reports"])
def test_demo_needs_no_sign_in(client, route):
    """proxy.ts lets `/finops?account_id=demo` through without Clerk.

    `/api/finops/reports` took `Depends(finops_owner)`, so it answered 401
    before the demo branch could run -- the Reports tab was the one panel a
    signed-out visitor could not open. No Authorization header here on
    purpose.
    """
    res = client.get(f"/api/finops/{route}?provider=azure&account_id=demo")
    assert res.status_code == 200, res.text[:200]


# ── and the 501 for a real account is untouched ──────────────────────────


@pytest.mark.parametrize("route", ["live", "resources", "issues", "planning", "reports"])
def test_github_has_no_bill_to_read(client, route):
    """GitHub is a Terraform scanner, not a billing source: still 501."""
    res = client.get(f"/api/finops/{route}?provider=github&account_id=123456789012")
    assert res.status_code == 501
    assert "not implemented" in res.json()["detail"].lower()


@pytest.mark.parametrize("provider", ["azure", "gcp"])
@pytest.mark.parametrize("route", ["live", "resources", "issues", "planning", "reports"])
def test_a_real_azure_or_gcp_account_needs_the_callers_own_connection(client, provider, route):
    """Azure and GCP are read for real now, so the rule is AWS's rule.

    A plausible real `account_id` with no sign-in must be refused -- and
    must never fall through to the demo dataset, which would present sample
    figures as the caller's own bill.
    """
    res = client.get(f"/api/finops/{route}?provider={provider}&account_id=123456789012")
    assert res.status_code == 401
    assert "sample" not in res.text.lower()


def test_demo_is_matched_case_and_space_insensitively(client):
    res = client.get("/api/finops/live?provider=gcp&account_id=%20DEMO%20")
    assert res.status_code == 200
    assert res.json()["account"]["id"] == "demo"


# ── the numbers agree with each other ────────────────────────────────────


@pytest.mark.parametrize("provider", DERIVED)
def test_nodes_sum_to_the_headline_total(provider):
    payload = demo_data.demo_account(provider)
    nodes_total = round(sum(n["monthly_usd"] for n in payload["nodes"]), 2)
    assert payload["summary"]["total_monthly_usd"] == nodes_total


@pytest.mark.parametrize("provider", DERIVED)
def test_waste_sums_to_the_savings_figure(provider):
    payload = demo_data.demo_account(provider)
    waste = round(sum(n["waste_usd"] for n in payload["nodes"]), 2)
    assert payload["summary"]["realizable_savings_usd"] == waste
    assert payload["summary"]["projected_monthly_usd"] == round(
        payload["summary"]["total_monthly_usd"] - waste, 2
    )


@pytest.mark.parametrize("provider", DERIVED)
def test_every_share_is_that_nodes_fraction_of_the_total(provider):
    payload = demo_data.demo_account(provider)
    total = payload["summary"]["total_monthly_usd"]
    for node in payload["nodes"]:
        assert node["share"] == pytest.approx(node["monthly_usd"] / total, abs=5e-5)
    assert sum(n["share"] for n in payload["nodes"]) == pytest.approx(1.0, abs=1e-3)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_previous_month_is_a_real_figure(provider):
    """GitHub's was left at 0.0, which rendered "vs prev month -$889".

    A delta tile that reports the entire bill as this month's saving is
    worse than no tile, and it is invisible in the payload -- it only looks
    wrong once rendered.
    """
    payload = demo_data.demo_account(provider)
    previous = payload["summary"]["previous_monthly_usd"]
    total = payload["summary"]["total_monthly_usd"]
    assert previous > 0, f"{provider} has no previous month to compare against"
    # Within a plausible month-over-month move, not an order of magnitude.
    assert 0.5 < previous / total < 2.0


@pytest.mark.parametrize("provider", DERIVED)
def test_the_report_series_sums_to_its_own_headline(provider):
    report = demo_data.demo_reports(provider)
    series_total = round(sum(point["total"] for point in report["series"]), 2)
    assert series_total == pytest.approx(report["total_accrued_usd"], abs=0.05)
    assert report["series"][-1]["cumulative"] == pytest.approx(series_total, abs=0.05)


@pytest.mark.parametrize("provider", DERIVED)
def test_month_to_date_accrual_projects_back_to_the_monthly_total(provider):
    """The report is a period-to-date figure, not the month total relabelled.

    It used to report a whole month's spend as the month-to-date accrual,
    so the page's own straight-line projection (spend so far over the
    fraction of the month elapsed) turned a $1,012 bill seven days in into
    a $4,483 month-end forecast, up 334%. The demo made the product's
    forecasting look broken.
    """
    from datetime import date

    live = demo_data.demo_account(provider)
    report = demo_data.demo_reports(provider, "cumulative")
    monthly = live["summary"]["total_monthly_usd"]

    today = date.today()
    days_in_month = (
        date(today.year + (today.month == 12), today.month % 12 + 1, 1) - today.replace(day=1)
    ).days
    projected = report["total_accrued_usd"] / today.day * days_in_month

    assert report["total_accrued_usd"] < monthly or today.day == days_in_month
    assert projected == pytest.approx(monthly, rel=0.02)


@pytest.mark.parametrize("provider", DERIVED)
def test_the_trailing_six_month_report_covers_six_months(provider):
    live = demo_data.demo_account(provider)
    report = demo_data.demo_reports(provider, "monthly")
    monthly = live["summary"]["total_monthly_usd"]
    assert len(report["series"]) == 6
    assert report["total_accrued_usd"] == pytest.approx(monthly * 6, rel=0.05)


@pytest.mark.parametrize("provider", DERIVED)
@pytest.mark.parametrize("period", ["cumulative", "daily", "monthly"])
def test_the_period_delta_is_like_for_like(provider, period):
    """`previous_accrued_usd` must cover the same span as the accrual.

    Comparing a 7-day accrual against a full previous month renders a
    -78% "saving" that is just the calendar.
    """
    report = demo_data.demo_reports(provider, period)
    ratio = report["total_accrued_usd"] / report["previous_accrued_usd"]
    assert 0.8 < ratio < 1.25, f"{period}: {ratio:.2f}"
    assert abs(report["change_pct"]) < 25


@pytest.mark.parametrize("provider", DERIVED)
def test_every_issue_is_backed_by_a_node_carrying_waste(provider):
    payload = demo_data.demo_account(provider)
    issues = demo_data.demo_issues(provider)
    wasteful = {n["id"] for n in payload["nodes"] if n["waste_usd"]}
    assert {i["resource_id"] for i in issues} == wasteful
    assert round(sum(i["waste_monthly_usd"] for i in issues), 2) == (
        payload["summary"]["realizable_savings_usd"]
    )


@pytest.mark.parametrize("provider", DERIVED)
def test_resources_cover_every_node(provider):
    payload = demo_data.demo_account(provider)
    rows = demo_data.demo_resources(provider)
    assert len(rows) == len(payload["nodes"])
    assert round(sum(r["monthly_usd"] for r in rows), 2) == (
        payload["summary"]["total_monthly_usd"]
    )


@pytest.mark.parametrize("provider", DERIVED)
def test_the_forecast_lands_on_the_projected_total(provider):
    """The chart must tell the same story as the recommendations.

    The forecast walks from today's spend to `projected_monthly_usd` -- the
    total minus what the listed techniques claim -- rather than an invented
    downtrend that happens to look encouraging.
    """
    payload = demo_data.demo_account(provider)
    planning = demo_data.demo_planning(provider)
    forecast = [p for p in planning["monthly_data"] if p["isForecast"]]
    assert forecast, "no forecast points"
    assert forecast[-1]["spend"] == pytest.approx(
        payload["summary"]["projected_monthly_usd"], abs=0.02
    )
    for point in forecast:
        assert point["low"] < point["spend"] < point["high"]


# ── labelling: a demo must never read as a real bill ─────────────────────


@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_dataset_says_it_is_a_sample(provider):
    """The whole justification for serving these numbers at all.

    They are allowed to exist because nothing about them claims to be the
    reader's own account. If that labelling ever comes off, this is the
    test that should stop it.
    """
    account = demo_data.demo_account(provider)["account"]
    assert account["id"] == "demo"
    assert "sample" in account["name"].lower()
    assert "demo" in account["cloud_label"].lower()
    assert "sample" in account["synced_at"].lower()


@pytest.mark.parametrize("provider", DERIVED)
def test_every_technique_names_a_concrete_change(provider):
    payload = demo_data.demo_account(provider)
    assert payload["techniques"], f"{provider} offers no recommendations"
    for technique in payload["techniques"]:
        assert technique["monthly_saving"] > 0
        assert technique["terraform_diff"].strip(), technique["id"]
        assert len(technique["description"]) > 40


def test_an_unknown_provider_is_refused_not_guessed(client):
    res = client.get("/api/finops/live?provider=oracle&account_id=demo")
    assert res.status_code == 400
    assert "demo dataset" in res.json()["detail"].lower()


# ── the demo must never reach a real account ─────────────────────────────
#
# Both routes below resolve `_aws_credentials_for(owner)` -- the CALLER's
# own connected account -- and `delete-all` ignores the account id entirely
# when choosing what to destroy. So "Delete All Resources", pressed on a
# page whose every panel is labelled Sample Data, nuked the signed-in
# user's real infrastructure. These tests exist so that cannot come back.


@pytest.fixture()
def _signed_in(monkeypatch):
    """A caller who IS signed in and DOES have a connected AWS account.

    The dangerous case is not the anonymous visitor -- they are refused by
    auth anyway. It is the customer with real infrastructure who clicked
    into the demo to look around.
    """
    from whichcloud import api as api_module
    from whichcloud.auth import current_owner, finops_owner

    app.dependency_overrides[current_owner] = lambda: "demo-tester"
    app.dependency_overrides[finops_owner] = lambda: "demo-tester"

    reached = []

    def _never(owner):
        reached.append(owner)
        raise AssertionError(
            "the demo page resolved real AWS credentials -- this is the bug"
        )

    monkeypatch.setattr(api_module, "_aws_credentials_for", _never)
    yield reached
    app.dependency_overrides.clear()


def test_delete_all_refuses_the_demo_account(client, _signed_in):
    res = client.post(
        "/api/finops/resources/delete-all",
        json={
            "provider": "aws",
            "account_id": "demo",
            "confirm_phrase": "delete all resources",
            "dry_run": False,
        },
    )
    assert res.status_code == 400
    assert "sample dataset" in res.json()["detail"].lower()
    assert _signed_in == [], "credentials were resolved for a demo request"


def test_delete_all_refuses_demo_before_checking_the_phrase(client, _signed_in):
    """Order matters: the guard must not be reachable only via the phrase.

    If the confirmation check ran first, a demo request with the right
    phrase would fall straight through to the real deletion.
    """
    res = client.post(
        "/api/finops/resources/delete-all",
        json={"provider": "aws", "account_id": "DEMO", "confirm_phrase": "confirm"},
    )
    assert res.status_code == 400
    assert "sample dataset" in res.json()["detail"].lower()
    assert _signed_in == []


def test_resource_action_refuses_the_demo_account(client, _signed_in):
    res = client.post(
        "/api/finops/resources/action",
        json={
            "provider": "aws",
            "action": "terminate",
            "resource_id": "demo-aws-1",
            "account_id": "demo",
            "dry_run": False,
        },
    )
    assert res.status_code == 400
    assert "sample dataset" in res.json()["detail"].lower()
    assert _signed_in == []


@pytest.mark.parametrize("provider", ["azure", "gcp", "github"])
def test_destructive_routes_refuse_demo_on_every_provider(client, _signed_in, provider):
    """The demo now serves four providers, so the guard must cover all four.

    Checked before the AWS-only 501 as well, so the refusal says "this is
    sample data" rather than "bulk deletion is not implemented for gcp" --
    the second reads as a feature gap that might later be filled in.
    """
    res = client.post(
        "/api/finops/resources/delete-all",
        json={"provider": provider, "account_id": "demo", "confirm_phrase": "confirm"},
    )
    assert res.status_code == 400
    assert "sample dataset" in res.json()["detail"].lower()
    assert _signed_in == []


def test_a_real_account_id_still_reaches_the_credential_lookup(client, _signed_in):
    """The guard must not have disabled the feature for real accounts.

    `_aws_credentials_for` is patched to raise, so reaching it proves the
    request got past every demo check -- which is what a real delete must
    do.
    """
    with pytest.raises(AssertionError, match="real AWS credentials"):
        client.post(
            "/api/finops/resources/delete-all",
            json={
                "provider": "aws",
                "account_id": "210987654321",
                "confirm_phrase": "delete all resources",
            },
        )
    assert _signed_in == ["demo-tester"]


# ── the chart's own x-axis has to move ───────────────────────────────────


@pytest.mark.parametrize(
    "today,expected_first,expected_current,expected_last",
    [
        # The case the literals got right by accident, and the ones they did
        # not. In March the old labels still ended history at December and
        # put Jan/Feb/Mar -- already past -- in the FORECAST.
        (date(2026, 12, 8), "Jul", "Dec", "Jun"),
        (date(2027, 3, 1), "Oct", "Mar", "Sep"),
        (date(2027, 1, 31), "Aug", "Jan", "Jul"),
        (date(2027, 6, 15), "Jan", "Jun", "Dec"),
    ],
)
def test_month_labels_follow_the_calendar(today, expected_first, expected_current, expected_last):
    """Six months back through this one, then six ahead.

    Written against an injected date on purpose: the suite running in
    December would pass against the hardcoded Jul..Dec / Jan..Jun labels
    this replaced, so a test on the real clock would prove nothing.
    """
    labels = demo_data.month_labels(today)
    assert len(labels) == 12
    assert labels[0] == expected_first
    assert labels[5] == expected_current, "history must end on the current month"
    assert labels[6] != expected_current, "the forecast must start next month"
    assert labels[-1] == expected_last


def test_month_labels_never_repeat_across_the_year_boundary():
    labels = demo_data.month_labels(date(2026, 11, 20))
    assert len(set(labels)) == 12


@pytest.mark.parametrize("provider", DERIVED)
def test_planning_uses_those_labels(provider):
    planning = demo_data.demo_planning(provider)
    history = [p for p in planning["monthly_data"] if not p["isForecast"]]
    forecast = [p for p in planning["monthly_data"] if p["isForecast"]]
    assert len(history) == 6 and len(forecast) == 6
    expected = demo_data.month_labels()
    assert [p["month"] for p in history] == expected[:6]
    assert [p["month"] for p in forecast] == expected[6:]
