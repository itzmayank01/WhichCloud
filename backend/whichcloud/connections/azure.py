"""Azure, via an Entra ID service principal with Reader on the subscription.

Costs come from the Cost Management query API rather than a scheduled
export to Blob Storage. An export would be cheaper to read at volume, but
it has to be configured first and takes up to 24 hours to produce its
first file -- so a brand new connection would show nothing and look
broken. The query API answers immediately with what the subscription has
spent, which is what someone who just connected wants to see.

WHAT THIS REPLACED, AND WHY IT MATTERED.
`verify` used to contact Azure not at all. It checked that a client id
was at least ten characters long and returned:

    ok=True, "Azure Service Principal verified successfully.
              Read access to Cost Management confirmed."

That is worse than the "Coming soon" badge the UI showed next to it. A
badge says a feature is absent; this said a credential had been checked
against Azure when nothing had been checked at all, so a typo'd secret,
a missing role assignment or a wrong tenant all reported success and
failed later as an empty cost report. Everything below actually makes
the call it claims to make.
"""

from __future__ import annotations

import time
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Iterator

import httpx

from .models import BillingFact, Setup, SetupStep, VerifyResult

LOGIN = "https://login.microsoftonline.com"
MANAGEMENT = "https://management.azure.com"

#: Azure's resource-manager scope. Client-credentials flow wants the
#: `/.default` form, not a list of individual permissions.
SCOPE = f"{MANAGEMENT}/.default"

#: Cost Management rejects windows longer than a year, and the UI asks for
#: 90 days. Kept here so `default_window` and the guard agree.
MAX_WINDOW_DAYS = 365

_TIMEOUT = 30.0

#: Tokens last an hour. Cached per (tenant, client) so a 90-day fetch that
#: pages a dozen times does not re-authenticate on every page.
_TOKENS: dict[tuple[str, str], tuple[str, float]] = {}


def setup(config: dict) -> Setup:
    app_name = config.get("app_name", "whichcloud")
    sub_id = config.get("subscription_id") or "<SUBSCRIPTION_ID>"

    return Setup(
        grants=(
            "Read-only access to your Azure Cost Management data and the "
            "names of your resources. Reader cannot start, stop, modify or "
            "delete anything, and cannot read data inside your databases "
            "or storage accounts."
        ),
        # Said plainly because it is true and it is the one thing that
        # distinguishes this from the AWS flow: AWS uses a role we assume,
        # so we hold no secret. Here we hold a client secret of theirs.
        stores_secret=True,
        steps=[
            SetupStep(
                title="Create a service principal",
                body=(
                    "Run this with the Azure CLI. It creates an identity "
                    f"for {app_name} scoped to Reader on the subscription "
                    "you want analysed -- so the role assignment in step 2 "
                    "is already done if you use this form."
                ),
                snippet=(
                    f'az ad sp create-for-rbac -n "{app_name}" \\\n'
                    "  --role Reader \\\n"
                    f'  --scopes "/subscriptions/{sub_id}"'
                ),
                language="bash",
            ),
            SetupStep(
                title="Allow it to read cost data",
                body=(
                    "Reader covers resource metadata. Cost Management is "
                    "billed separately in Azure's permission model, so "
                    "grant Cost Management Reader as well -- without it, "
                    "verification succeeds and every cost query returns "
                    "403."
                ),
                snippet=(
                    "az role assignment create \\\n"
                    "  --assignee <appId> \\\n"
                    '  --role "Cost Management Reader" \\\n'
                    f'  --scope "/subscriptions/{sub_id}"'
                ),
                language="bash",
            ),
            SetupStep(
                title="Paste the output below",
                body=(
                    "The command prints appId, password and tenant. Paste "
                    "all three, plus the subscription id. The password is "
                    "shown once and cannot be retrieved later; if you lose "
                    "it, run the command again to create a new secret."
                ),
                snippet="",
                language="text",
            ),
        ],
    )


# ------------------------------------------------------------------ auth


def _credentials(credentials: dict) -> tuple[str, str, str, str]:
    """Pull the four values out, accepting the Azure CLI's own key names.

    `az ad sp create-for-rbac` prints `appId`/`password`/`tenant`, and
    people paste that JSON verbatim. Accepting both spellings turns a
    confusing "missing credentials" into a connection that just works.
    """
    tenant = str(
        credentials.get("tenant_id") or credentials.get("tenant") or ""
    ).strip()
    client_id = str(
        credentials.get("client_id")
        or credentials.get("appId")
        # The connect page's own form sends this spelling; it was the one
        # name not read, so every connection made through the page failed
        # with "Missing appId" however carefully it was filled in.
        or credentials.get("app_id")
        or ""
    ).strip()
    secret = str(
        credentials.get("client_secret") or credentials.get("password") or ""
    ).strip()
    subscription = str(credentials.get("subscription_id") or "").strip()
    return tenant, client_id, secret, subscription


def _token(tenant: str, client_id: str, secret: str) -> str:
    """An access token, cached until shortly before it expires."""
    key = (tenant, client_id)
    cached = _TOKENS.get(key)
    if cached and cached[1] > time.time():
        return cached[0]

    response = httpx.post(
        f"{LOGIN}/{tenant}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret,
            "scope": SCOPE,
        },
        timeout=_TIMEOUT,
    )
    if response.status_code >= 400:
        raise PermissionError(_explain_token(response))

    payload = response.json()
    token = str(payload.get("access_token") or "")
    if not token:
        raise PermissionError("Azure returned no access token.")
    # Refresh a minute early rather than at the boundary, so a long fetch
    # cannot have a token expire between two pages.
    _TOKENS[key] = (token, time.time() + int(payload.get("expires_in", 3600)) - 60)
    return token


def _explain_token(response: httpx.Response) -> str:
    """Turn Entra's error codes into the thing to actually go and fix.

    The raw body is a paragraph of GUIDs and a correlation id. The code
    inside it is the useful part, and each one has exactly one cause.
    """
    try:
        body = response.json()
    except ValueError:
        return f"Azure sign-in failed (HTTP {response.status_code})."

    description = str(body.get("error_description") or "")
    for code, meaning in (
        ("AADSTS7000215", "The client secret is wrong. Create a new one with "
                          "`az ad sp credential reset` and paste it again."),
        ("AADSTS700016", "No application with that appId exists in this "
                         "tenant. Check the appId and tenant are from the "
                         "same `create-for-rbac` output."),
        ("AADSTS90002", "That tenant id does not exist."),
        ("AADSTS7000222", "The client secret has expired. Create a new one "
                          "with `az ad sp credential reset`."),
        ("AADSTS700027", "The client secret is malformed -- this usually "
                         "means the appId was pasted into the secret field."),
    ):
        if code in description:
            return meaning
    # Only the first sentence: the rest is a correlation id and a timestamp
    # that mean nothing to the person reading it.
    return (description.split(".")[0] or "Azure sign-in failed.").strip() + "."


def _get(url: str, token: str, params: dict | None = None) -> httpx.Response:
    return httpx.get(
        url,
        headers={"Authorization": f"Bearer {token}"},
        params=params or {},
        timeout=_TIMEOUT,
    )


def _explain(response: httpx.Response, subscription: str) -> str:
    """What a management-API refusal actually means."""
    try:
        error = (response.json().get("error") or {})
        code = str(error.get("code") or "")
        message = str(error.get("message") or "")
    except (ValueError, AttributeError):
        code, message = "", ""

    if response.status_code == 403:
        return (
            "Authenticated, but not authorised to read cost data for "
            f"subscription {subscription}. Grant the service principal the "
            '"Cost Management Reader" role -- step 2 of the instructions. '
            "Reader alone is not enough."
        )
    if response.status_code == 404 or code == "SubscriptionNotFound":
        return (
            f"Subscription {subscription} was not found, or this service "
            "principal cannot see it. Check the id, and that the role was "
            "assigned on this subscription rather than another one."
        )
    if response.status_code == 429:
        return (
            "Azure is rate-limiting Cost Management queries for this "
            "subscription. Try again in a few minutes."
        )
    return message or f"Azure returned HTTP {response.status_code}."


# ---------------------------------------------------------------- verify


def verify(credentials: dict) -> VerifyResult:
    """Actually sign in, and actually read a cost figure.

    Two calls rather than one, because they fail for different reasons and
    the fix differs: the token proves the secret, the cost query proves the
    role. A connection that signs in but cannot query is the common case
    (Reader granted, Cost Management Reader forgotten), and reporting it
    as success is what this function used to do.
    """
    tenant, client_id, secret, subscription = _credentials(credentials)

    missing = [
        name
        for name, value in (
            ("tenant", tenant), ("appId", client_id),
            ("password", secret), ("subscription_id", subscription),
        )
        if not value
    ]
    if missing:
        return VerifyResult(
            ok=False,
            message=(
                f"Missing {', '.join(missing)}. Paste the whole JSON that "
                "`az ad sp create-for-rbac` printed, plus the subscription id."
            ),
        )

    try:
        token = _token(tenant, client_id, secret)
    except PermissionError as exc:
        return VerifyResult(ok=False, message=str(exc))
    except httpx.HTTPError as exc:
        return VerifyResult(ok=False, message=f"Could not reach Azure: {exc}")

    # Does this principal see the subscription at all?
    try:
        sub = _get(
            f"{MANAGEMENT}/subscriptions/{subscription}",
            token,
            {"api-version": "2020-01-01"},
        )
    except httpx.HTTPError as exc:
        return VerifyResult(ok=False, message=f"Could not reach Azure: {exc}")
    if sub.status_code >= 400:
        return VerifyResult(ok=False, message=_explain(sub, subscription))

    display_name = str(sub.json().get("displayName") or subscription)

    # And can it read COSTS for it? Reader does not imply this.
    end = date.today()
    start = end - timedelta(days=7)
    try:
        rows = list(_query_costs(token, subscription, start, end))
    except PermissionError as exc:
        return VerifyResult(ok=False, message=str(exc))
    except httpx.HTTPError as exc:
        return VerifyResult(ok=False, message=f"Could not reach Azure: {exc}")

    spent = sum((r.unblended_usd for r in rows), Decimal(0))
    return VerifyResult(
        ok=True,
        account_id=subscription,
        message=(
            f"Read Cost Management for {display_name}. "
            + (
                f"${spent:,.2f} across the last 7 days."
                if rows
                else "No usage in the last 7 days -- the connection works, "
                     "the subscription is simply idle."
            )
        ),
        data={"subscription_name": display_name, "days_sampled": len(rows)},
    )


# ----------------------------------------------------------------- costs

#: Cost Management names its USD column `CostUSD`. `Cost` is in the
#: subscription's BILLING currency -- rupees for an Indian pay-as-you-go
#: subscription -- and every reader downstream treats these figures as
#: dollars. So USD is asked for alongside, and used whenever Azure gives it.
_COST = "Cost"
_COST_USD = "CostUSD"


class _QueryRefused(PermissionError):
    """A Cost Management refusal, with the status kept so a 400 about a
    column can be told apart from a 403 about a role."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


#: Daily cost by service and region. `ActualCost` rather than
#: `AmortizedCost` so a reservation's up-front charge lands on the day it
#: was billed -- the amortised view is fetched separately below, because
#: Azure will not return both in one query.
def _query_body(
    start: date,
    end: date,
    metric: str,
    usd: bool = True,
    grouping: list[str] | None = None,
    granularity: str = "Daily",
) -> dict:
    aggregation = {"totalCost": {"name": _COST, "function": "Sum"}}
    if usd:
        aggregation["totalCostUSD"] = {"name": _COST_USD, "function": "Sum"}
    return {
        "type": metric,
        "timeframe": "Custom",
        "timePeriod": {
            "from": start.isoformat() + "T00:00:00+00:00",
            "to": end.isoformat() + "T23:59:59+00:00",
        },
        "dataset": {
            "granularity": granularity,
            "aggregation": aggregation,
            "grouping": [
                {"type": "Dimension", "name": name}
                for name in (grouping or ["ServiceName", "ResourceLocation"])
            ],
        },
    }


def _rows(payload: dict) -> Iterator[dict]:
    """Azure returns columns and rows separately; zip them into dicts."""
    props = payload.get("properties") or {}
    columns = [str(c.get("name") or "") for c in (props.get("columns") or [])]
    for row in props.get("rows") or []:
        yield dict(zip(columns, row))


def _decimal(value) -> Decimal:
    if value in (None, ""):
        return Decimal(0)
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(0)


def _usage_date(raw) -> date | None:
    """Azure's daily grain arrives as the integer 20261130."""
    text = str(raw or "").strip()
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:]))
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


#: Cost Management pages at 5,000 rows. Six months of daily rows by
#: service and region passes that for any real subscription, and reading
#: only the first page reported a fraction of the bill as all of it.
_MAX_PAGES = 40


def _post_query(token: str, subscription: str, body: dict) -> dict:
    """Every page of one query, merged into a single response."""
    url = (
        f"{MANAGEMENT}/subscriptions/{subscription}"
        "/providers/Microsoft.CostManagement/query"
    )
    params: dict | None = {"api-version": "2023-03-01"}
    merged: dict | None = None
    for _ in range(_MAX_PAGES):
        response = httpx.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            json=body,
            timeout=_TIMEOUT,
        )
        if response.status_code >= 400:
            raise _QueryRefused(_explain(response, subscription), response.status_code)
        page = response.json()
        if merged is None:
            merged = page
        else:
            merged.setdefault("properties", {}).setdefault("rows", []).extend(
                (page.get("properties") or {}).get("rows") or []
            )
        next_link = (page.get("properties") or {}).get("nextLink")
        if not next_link:
            break
        # The link carries its own api-version and skip token.
        url, params = next_link, None
    return merged or {}


def _query_usd(token: str, subscription: str, body_for) -> tuple[list[dict], str]:
    """Rows from a query, and the currency their `amount` is in.

    `body_for(usd)` builds the body. USD is asked for first; some account
    types (older EA enrolments) refuse the `CostUSD` column with a 400, and
    for those the billing-currency figure is returned with its currency
    named rather than relabelled as dollars.
    """
    try:
        rows = list(_rows(_post_query(token, subscription, body_for(True))))
        usd = True
    except _QueryRefused as exc:
        if exc.status != 400:
            raise
        rows = list(_rows(_post_query(token, subscription, body_for(False))))
        usd = False

    currency = "USD"
    for row in rows:
        if usd and _COST_USD in row:
            row["amount"] = _decimal(row.get(_COST_USD))
        else:
            row["amount"] = _decimal(row.get(_COST))
            currency = str(row.get("Currency") or currency)
    return rows, currency


def query_costs(
    token: str, subscription: str, start: date, end: date, amortised: bool = True
) -> tuple[list[BillingFact], str]:
    """Daily facts over a window, and the currency they are in.

    Azure exposes ActualCost and AmortizedCost as separate query types, so
    a reservation shows as one large charge under the first and as a daily
    slice under the second. `BillingFact` keeps both because they answer
    different questions -- so both are asked, and the amortised figures are
    joined back on (day, service, region).
    """
    actual, currency = _query_usd(
        token, subscription,
        lambda usd: _query_body(start, end, "ActualCost", usd=usd),
    )

    amortised_by_key: dict[tuple, Decimal] = {}
    if amortised:
        try:
            rows, amortised_currency = _query_usd(
                token, subscription,
                lambda usd: _query_body(start, end, "AmortizedCost", usd=usd),
            )
            if amortised_currency == currency:
                for row in rows:
                    when = _usage_date(row.get("UsageDate"))
                    if when is None:
                        continue
                    key = (
                        when,
                        str(row.get("ServiceName") or ""),
                        str(row.get("ResourceLocation") or ""),
                    )
                    amortised_by_key[key] = amortised_by_key.get(key, Decimal(0)) + row["amount"]
        except (PermissionError, httpx.HTTPError):
            # Not fatal. Without it `BillingFact.__post_init__` copies
            # unblended into amortised, which is the right answer for every
            # line that is not a reservation, and an honest approximation for
            # the ones that are -- better than failing the whole sync.
            amortised_by_key = {}

    facts: list[BillingFact] = []
    for row in actual:
        when = _usage_date(row.get("UsageDate"))
        if when is None:
            continue
        service = str(row.get("ServiceName") or "")
        region = str(row.get("ResourceLocation") or "")
        cost = row["amount"]
        facts.append(BillingFact(
            usage_date=when,
            service=service,
            region=region,
            account_id=subscription,
            unblended_usd=cost,
            amortized_usd=amortised_by_key.get((when, service, region), cost),
            blended_usd=cost,
            # Azure reports reservation and savings-plan purchases as
            # ordinary lines under ActualCost; there is no per-line
            # purchase-type dimension in this query, so claiming one would
            # be inventing it.
            purchase_type="on_demand",
        ))
    return facts, currency


def resource_costs(
    token: str, subscription: str, start: date, end: date
) -> tuple[dict[str, Decimal], str]:
    """What each resource cost over a window, keyed by lower-cased id.

    This is what lets a finding say "this unattached disk cost $14.20 last
    month" off the bill rather than at a list price for a region and tier
    it might not be in. Resource ids are case-insensitive in Azure and the
    two APIs do not agree on case, hence the lower().
    """
    rows, currency = _query_usd(
        token, subscription,
        lambda usd: _query_body(
            start, end, "ActualCost", usd=usd,
            grouping=["ResourceId"], granularity="None",
        ),
    )
    costs: dict[str, Decimal] = {}
    for row in rows:
        resource_id = str(row.get("ResourceId") or "").lower()
        if resource_id:
            costs[resource_id] = costs.get(resource_id, Decimal(0)) + row["amount"]
    return costs, currency


def _query_costs(
    token: str, subscription: str, start: date, end: date
) -> Iterator[BillingFact]:
    facts, _currency = query_costs(token, subscription, start, end)
    yield from facts


def fetch(
    config: dict, secret: str, start: date, end: date
) -> Iterator[BillingFact]:
    """The adapter contract: daily billing facts over a window."""
    credentials = dict(config)
    if secret:
        credentials.setdefault("client_secret", secret)
    tenant, client_id, client_secret, subscription = _credentials(credentials)
    if not all((tenant, client_id, client_secret, subscription)):
        raise ValueError(
            "This Azure connection is missing credentials; reconnect it."
        )
    if (end - start).days > MAX_WINDOW_DAYS:
        raise ValueError(
            f"Azure Cost Management will not answer for more than "
            f"{MAX_WINDOW_DAYS} days at a time."
        )
    yield from _query_costs(
        _token(tenant, client_id, client_secret), subscription, start, end
    )


def default_window() -> tuple[date, date]:
    today = date.today()
    return today - timedelta(days=90), today
