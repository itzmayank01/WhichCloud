"""Azure connect: it must make the calls it says it made.

The replaced implementation returned

    ok=True, "Azure Service Principal verified successfully.
              Read access to Cost Management confirmed."

whenever the client id was ten characters or longer, without contacting
Azure at all. The first test here is the one that matters: a credential
that Azure would reject must not verify. The rest check that the two
failure modes people actually hit -- a wrong secret, and Reader granted
without Cost Management Reader -- are reported as themselves rather than
as an empty cost report a week later.

No test here reaches the network. `httpx` is stubbed, which is also how
they assert that a call WAS attempted.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest

from whichcloud.connections import azure

TENANT = "11111111-1111-1111-1111-111111111111"
CLIENT = "22222222-2222-2222-2222-222222222222"
SECRET = "a-client-secret-value"
SUB = "33333333-3333-3333-3333-333333333333"

CREDS = {
    "tenant": TENANT,
    "appId": CLIENT,
    "password": SECRET,
    "subscription_id": SUB,
}


def _response(status: int, payload: dict) -> httpx.Response:
    return httpx.Response(
        status_code=status,
        json=payload,
        request=httpx.Request("POST", "https://example.invalid"),
    )


@pytest.fixture(autouse=True)
def _no_token_cache():
    """The token cache is module state; a stale entry would mask a 401."""
    azure._TOKENS.clear()
    yield
    azure._TOKENS.clear()


@pytest.fixture
def azure_api(monkeypatch):
    """A fake Azure. Records what was called so tests can assert it was."""

    class Fake:
        def __init__(self):
            self.token_calls = 0
            self.query_calls = 0
            self.sub_calls = 0
            self.token_status = 200
            self.token_body = {"access_token": "tok", "expires_in": 3600}
            self.sub_status = 200
            self.sub_body = {"displayName": "Production"}
            self.query_status = 200
            self.query_body = {
                "properties": {
                    "columns": [
                        {"name": "Cost"}, {"name": "UsageDate"},
                        {"name": "ServiceName"}, {"name": "ResourceLocation"},
                    ],
                    "rows": [
                        [12.5, 20261130, "Virtual Machines", "centralindia"],
                        [3.25, 20261130, "Storage", "centralindia"],
                        [8.0, 20261201, "Virtual Machines", "centralindia"],
                    ],
                }
            }

        def post(self, url, **kwargs):
            if "oauth2" in url:
                self.token_calls += 1
                return _response(self.token_status, self.token_body)
            self.query_calls += 1
            return _response(self.query_status, self.query_body)

        def get(self, url, **kwargs):
            self.sub_calls += 1
            return _response(self.sub_status, self.sub_body)

    fake = Fake()
    monkeypatch.setattr(azure.httpx, "post", fake.post)
    monkeypatch.setattr(azure.httpx, "get", fake.get)
    return fake


# ------------------------------------------------- the regression itself


def test_a_credential_azure_rejects_does_not_verify(azure_api):
    """The whole point. This returned ok=True before, having asked nobody."""
    azure_api.token_status = 401
    azure_api.token_body = {
        "error": "invalid_client",
        "error_description": "AADSTS7000215: Invalid client secret provided.",
    }
    result = azure.verify(CREDS)
    assert result.ok is False
    assert "client secret is wrong" in result.message
    assert azure_api.token_calls == 1, "did not even try to sign in"


def test_a_long_client_id_is_not_evidence_of_anything(azure_api):
    """The old implementation's actual rule was `len(client_id) >= 10`."""
    azure_api.token_status = 401
    azure_api.token_body = {"error_description": "AADSTS700016: not found."}
    result = azure.verify({**CREDS, "appId": "x" * 40})
    assert result.ok is False


def test_verify_contacts_azure_three_times_on_the_happy_path(azure_api):
    """Sign in, see the subscription, read its costs -- each proves a
    different thing, and only the third proves Cost Management access."""
    result = azure.verify(CREDS)
    assert result.ok is True
    assert azure_api.token_calls == 1
    assert azure_api.sub_calls == 1
    assert azure_api.query_calls >= 1
    assert "Production" in result.message


# --------------------------------------------------------- failure modes


def test_reader_without_cost_management_reader_is_reported_as_itself(azure_api):
    """The common misconfiguration: sign-in works, costs 403.

    Reporting this as success is what made the old version dangerous --
    the connection looked fine and produced an empty report days later.
    """
    azure_api.query_status = 403
    azure_api.query_body = {"error": {"code": "AuthorizationFailed", "message": "no"}}
    result = azure.verify(CREDS)
    assert result.ok is False
    assert "Cost Management Reader" in result.message


def test_a_wrong_subscription_says_so(azure_api):
    azure_api.sub_status = 404
    azure_api.sub_body = {"error": {"code": "SubscriptionNotFound", "message": "no"}}
    result = azure.verify(CREDS)
    assert result.ok is False
    assert "not found" in result.message.lower()


def test_rate_limiting_is_distinguished_from_a_permission_problem(azure_api):
    azure_api.query_status = 429
    azure_api.query_body = {"error": {"code": "TooManyRequests", "message": "slow"}}
    result = azure.verify(CREDS)
    assert result.ok is False
    assert "rate-limit" in result.message


@pytest.mark.parametrize(
    "code,expected",
    [
        ("AADSTS7000215", "client secret is wrong"),
        ("AADSTS7000222", "expired"),
        ("AADSTS700016", "No application"),
        ("AADSTS90002", "tenant id does not exist"),
    ],
)
def test_entra_error_codes_become_the_thing_to_fix(azure_api, code, expected):
    azure_api.token_status = 401
    azure_api.token_body = {"error_description": f"{code}: raw Azure prose."}
    result = azure.verify(CREDS)
    assert result.ok is False and expected in result.message


def test_an_unreachable_azure_is_not_a_bad_credential(azure_api, monkeypatch):
    def boom(*_a, **_k):
        raise httpx.ConnectError("network down")

    monkeypatch.setattr(azure.httpx, "post", boom)
    result = azure.verify(CREDS)
    assert result.ok is False
    assert "Could not reach Azure" in result.message


def test_missing_credentials_name_what_is_missing(azure_api):
    result = azure.verify({"tenant": TENANT, "appId": CLIENT})
    assert result.ok is False
    assert "password" in result.message and "subscription_id" in result.message
    assert azure_api.token_calls == 0, "should not call Azure with nothing to send"


def test_the_azure_cli_json_is_accepted_verbatim(azure_api):
    """People paste `az ad sp create-for-rbac` output as-is."""
    cli = {
        "appId": CLIENT, "password": SECRET, "tenant": TENANT,
        "displayName": "whichcloud", "subscription_id": SUB,
    }
    assert azure.verify(cli).ok is True


def test_snake_case_names_work_too(azure_api):
    assert azure.verify({
        "tenant_id": TENANT, "client_id": CLIENT,
        "client_secret": SECRET, "subscription_id": SUB,
    }).ok is True


# ----------------------------------------------------------------- facts


def test_fetch_turns_azure_rows_into_billing_facts(azure_api):
    facts = list(azure.fetch(CREDS, SECRET, date(2026, 11, 30), date(2026, 12, 1)))
    assert len(facts) == 3
    first = facts[0]
    assert first.usage_date == date(2026, 11, 30)
    assert first.service == "Virtual Machines"
    assert first.region == "centralindia"
    assert first.unblended_usd == Decimal("12.5")
    assert first.account_id == SUB
    assert sum(f.unblended_usd for f in facts) == Decimal("23.75")


def test_a_row_with_an_unreadable_date_is_skipped_not_guessed(azure_api):
    azure_api.query_body["properties"]["rows"].append(
        [99.0, "not-a-date", "Mystery", "nowhere"]
    )
    facts = list(azure.fetch(CREDS, SECRET, date(2026, 11, 30), date(2026, 12, 1)))
    assert all(f.service != "Mystery" for f in facts)
    assert len(facts) == 3


def test_amortised_falls_back_to_unblended_when_the_second_query_fails(
    azure_api, monkeypatch
):
    """A reservation view we cannot get must not zero the amortised figure.

    `BillingFact` treats amortized=0 as "not supplied" and copies
    unblended in, which is right for every non-reservation line and an
    honest approximation for the rest -- better than failing the sync.
    """
    calls = {"n": 0}
    original = azure_api.post

    def flaky(url, **kwargs):
        if "oauth2" not in url:
            calls["n"] += 1
            if calls["n"] == 2:  # the AmortizedCost query
                return _response(403, {"error": {"message": "no"}})
        return original(url, **kwargs)

    monkeypatch.setattr(azure.httpx, "post", flaky)
    facts = list(azure.fetch(CREDS, SECRET, date(2026, 11, 30), date(2026, 12, 1)))
    assert facts and all(f.amortized_usd == f.unblended_usd for f in facts)


def test_an_over_long_window_is_refused_before_the_call(azure_api):
    with pytest.raises(ValueError, match="365 days"):
        list(azure.fetch(CREDS, SECRET, date(2024, 1, 1), date(2026, 1, 1)))
    assert azure_api.query_calls == 0


def test_fetch_without_credentials_raises_rather_than_returning_nothing(azure_api):
    """An empty iterator would read as "this account spent nothing"."""
    with pytest.raises(ValueError, match="reconnect"):
        list(azure.fetch({}, "", date(2026, 11, 1), date(2026, 11, 30)))


def test_the_token_is_reused_across_pages(azure_api):
    azure.verify(CREDS)
    before = azure_api.token_calls
    list(azure.fetch(CREDS, SECRET, date(2026, 11, 30), date(2026, 12, 1)))
    assert azure_api.token_calls == before, "re-authenticated unnecessarily"


def test_setup_names_the_cost_management_role(azure_api):
    """Step 2 exists because Reader alone silently fails later."""
    steps = azure.setup({"subscription_id": SUB})
    assert any("Cost Management Reader" in s.snippet for s in steps.steps)
    assert steps.stores_secret is True
    assert SUB in "".join(s.snippet for s in steps.steps)
