"""Turning "which plan" into "may this request proceed".

`plans.py` says what a plan allows. `billing_store.py` says who has one.
This module is the only place those two meet, so there is exactly one
answer to "what is this caller allowed to do" and routes cannot each
invent their own.

THE EXPIRY RULE IS THE RELIABILITY PART.
A subscription is honoured while the period the person paid for is still
running. If `period_end` has passed, the plan drops to free **even if
`status` still says active** -- because the thing that would have
corrected the status is a webhook, and a webhook is exactly what can go
missing. A gateway outage, a rotated webhook secret, or a deploy that was
down during the delivery all end the same way: a row that says "active"
forever. Trusting `status` alone turns any one of those into a permanent
free Enterprise plan. Trusting the clock bounds the damage to one grace
period, and a renewal webhook that does arrive moves `period_end`
forward, so the correct case is unaffected.

The reverse direction never happens here: nothing in this module can
raise a plan. Only a verified webhook does that.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, replace

from fastapi import Depends, Header, HTTPException, Request

from . import billing_store, plans
from .auth import current_owner

#: How long after `period_end` a plan still works. Gateways retry a failed
#: renewal charge for days, and dropping someone to free on the hour would
#: punish them for their bank being slow. Three days is inside every
#: gateway's own dunning window.
GRACE_SECONDS = 3 * 24 * 60 * 60

#: Statuses that mean "no entitlement", whatever the period says.
DEAD_STATUSES = {"canceled", "cancelled", "unpaid", "halted", "expired"}

#: The quota feature keys. Strings because they are also column values in
#: `billing_usage`; named here so a typo is a NameError rather than a
#: silently separate counter that never reaches its limit.
ESTIMATES = "estimates"


@dataclass(frozen=True)
class PlanContext:
    """The caller, their plan, and what it allows. Passed to routes."""

    user_id: str
    plan_id: str
    entitlements: plans.Entitlements
    status: str = "none"
    period_end: int = 0
    #: Anonymous callers only: the network's bucket, counted alongside the
    #: browser's own (`user_id`) so one address cannot farm allowances by
    #: clearing storage. Empty for everyone else.
    shared_key: str = ""

    @property
    def plan(self) -> plans.Plan:
        return plans.get_plan(self.plan_id)

    def allows(self, feature: str) -> bool:
        return bool(getattr(self.entitlements, feature, False))

    @property
    def is_anonymous(self) -> bool:
        """Nobody is signed in: this is an IP-keyed trial bucket.

        `plan_id` is "free" for these callers because the free plan is
        what the entitlements are derived FROM, but the estimate
        allowance is replaced with ANON_ESTIMATES_PER_MONTH -- so
        quoting `plan.name` next to that number told anonymous visitors
        "the Starter / Free plan includes 5 architecture estimates per
        month" when signing up actually gets them 3.
        """
        return self.status == "anonymous"


#: Clerk user ids that are entitled to everything without a subscription,
#: comma-separated. Set it to the operator's own account so they are not
#: locked out of their own product by its free tier -- the owner demoing
#: the live site hits "allowance spent" after three estimates like anyone
#: else, and no amount of waiting for the 1st makes that a good demo.
#:
#: Deliberately an environment variable, never a literal in this file.
#: Hardcoding an id (or worse, an email) would publish it to anyone who can
#: read the repository, and would make the exemption a code change to grant
#: or revoke rather than a configuration one.
#:
#: Ids, not email addresses: `current_owner` returns the Clerk subject
#: (`user_...`), which is what every quota key is already built from, and
#: an email is both re-assignable and personal data this service has no
#: reason to hold. Find yours in the Clerk dashboard under Users, or in
#: the browser on a signed-in page with `await window.Clerk.user.id`.
UNLIMITED_OWNERS_ENV = "WHICHCLOUD_UNLIMITED_OWNERS"

#: What an exempt owner is treated as. Enterprise rather than a bespoke
#: "unlimited" branch so there is exactly one place where entitlements are
#: defined: UNLIMITED estimates, every archetype, every feature.
OWNER_PLAN_ID = "enterprise"


def _unlimited_owners() -> frozenset[str]:
    """The exempt Clerk subjects, read fresh each call.

    Read at call time rather than import time so a deployment can change
    the list by restarting, and so tests can set it with monkeypatch
    without reloading the module.

    Fails closed in every direction that matters: unset, empty, or all
    whitespace yields an empty set, and an empty set exempts nobody. An
    entry has to match the subject exactly once stripped -- no prefixes,
    no wildcards, no case folding, because Clerk ids are case-sensitive
    and a "*" here would hand Enterprise to the entire internet.
    """
    raw = os.getenv(UNLIMITED_OWNERS_ENV, "")
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def is_operator(user_id: str) -> bool:
    """Is this caller one of the configured owners of the deployment?

    A public name for the exemption list, because something other than
    entitlements now needs it: confirming a UPI transfer that arrived in
    the operator's own bank account is an operator's act, and the route
    that does it must be gated on the same list rather than on a second,
    separately-configurable idea of who is in charge.

    Reuses `WHICHCLOUD_UNLIMITED_OWNERS` deliberately. Two lists would
    drift, and the capabilities coincide: whoever is already trusted to
    hold every entitlement without paying is whoever owns the bank
    account the money lands in.
    """
    return bool(user_id) and user_id in _unlimited_owners()


def plan_id_for(user_id: str) -> str:
    """The plan this user is entitled to right now.

    Free unless a stored subscription says otherwise AND that
    subscription is still inside the period it paid for -- or unless the
    caller is a configured owner, who is entitled to everything.
    """
    if user_id and user_id in _unlimited_owners():
        return OWNER_PLAN_ID

    row = billing_store.get_subscription(user_id)
    if not row:
        return plans.DEFAULT_PLAN_ID

    status = str(row.get("status") or "").lower()
    if status in DEAD_STATUSES:
        return plans.DEFAULT_PLAN_ID

    period_end = int(row.get("period_end") or 0)
    if period_end and time.time() > period_end + GRACE_SECONDS:
        # The webhook that should have renewed or cancelled this never
        # arrived. See the module docstring: the clock is the backstop.
        return plans.DEFAULT_PLAN_ID

    return str(row.get("plan_id") or plans.DEFAULT_PLAN_ID)


def context_for(user_id: str) -> PlanContext:
    row = billing_store.get_subscription(user_id) or {}
    resolved = plan_id_for(user_id)
    status = str(row.get("status") or "none")
    if resolved == OWNER_PLAN_ID and user_id in _unlimited_owners():
        # Reported as "owner", not as an active subscription. Usage
        # summaries and the billing pages read this, and showing a paid
        # Enterprise status for an account that has never paid would be a
        # lie told to the operator by their own product -- and would make
        # a configured exemption indistinguishable from a real contract
        # when reconciling revenue.
        status = "owner"

    return PlanContext(
        user_id=user_id,
        plan_id=resolved,
        entitlements=plans.entitlements_for(resolved),
        status=status,
        period_end=int(row.get("period_end") or 0),
    )


def plan_context(owner: str = Depends(current_owner)) -> PlanContext:
    """FastAPI dependency: the caller with their plan resolved."""
    return context_for(owner)


#: How many estimates an unauthenticated visitor gets per month. `/describe`
#: is public by product decision -- the landing page demos it without a
#: sign-up -- so it cannot simply require a token.
ANON_ESTIMATES_PER_MONTH = int(
    os.getenv("WHICHCLOUD_ANON_ESTIMATES_PER_MONTH", "5")
)


#: Ceiling on anonymous estimates from one network address per month, across
#: every browser behind it. The per-browser allowance above is what a person
#: sees; this only stops one address minting unlimited browsers.
ANON_IP_CEILING_PER_MONTH = int(
    os.getenv("WHICHCLOUD_ANON_IP_CEILING_PER_MONTH", "60")
)

#: A random id the browser generates and keeps (lib/api.ts). Not an
#: identity and not trusted for anything but telling apart people who
#: share one address.
VISITOR_HEADER = "x-whichcloud-visitor"
_VISITOR_ID = re.compile(r"^[A-Za-z0-9-]{16,64}$")


def optional_plan_context(
    request: Request,
    authorization: str | None = Header(default=None),
) -> PlanContext:
    """The caller's plan, or an anonymous bucket when there is no token.

    `/describe` is public, which creates an obvious hole: a signed-in free
    user could drop the Authorization header and get a fresh allowance.
    So the anonymous caller gets a *counted* bucket too, keyed by client
    IP, rather than unlimited access. Dropping the token therefore trades
    one small quota for another instead of escaping the quota.

    The residual gap is real and worth naming: an IP is not a person.
    Several colleagues behind one office NAT share a bucket, and someone
    with a pool of addresses can still get more than their share. Closing
    it properly means requiring sign-in on `/describe`, which is a product
    decision rather than a code one.

    A malformed or expired token is treated as anonymous, not as an error:
    the public route must keep working for a visitor whose Clerk session
    has gone stale mid-page.
    """
    if authorization and authorization.lower().startswith("bearer "):
        try:
            from .auth import verify

            user_id = str(verify(authorization.split(" ", 1)[1].strip())["sub"])
            return context_for(user_id)
        except Exception:
            pass  # stale or forged token -> anonymous, below

    forwarded = request.headers.get("x-forwarded-for", "")
    client_ip = (
        forwarded.split(",")[0].strip()
        or (request.client.host if request.client else "unknown")
    )
    # Keyed by address AND browser. Keyed by address alone, everyone behind
    # one mobile carrier's NAT -- in India most phones on Jio or Airtel --
    # shared one bucket of five, and a first-time visitor could be told
    # their allowance was spent before they had tried anything.
    visitor = (request.headers.get(VISITOR_HEADER) or "").strip()
    if not _VISITOR_ID.match(visitor):
        visitor = ""
    free = plans.get_plan("free")
    return PlanContext(
        user_id=f"anon:{client_ip}:{visitor}" if visitor else f"anon:{client_ip}",
        shared_key=f"anon:{client_ip}" if visitor else "",
        plan_id="free",
        entitlements=replace(
            free.entitlements, estimates_per_month=ANON_ESTIMATES_PER_MONTH
        ),
        status="anonymous",
    )


# --------------------------------------------------------------- enforcement


def _upgrade_error(detail: str, *, needs: str) -> HTTPException:
    """402, with the plan that would satisfy it.

    402 rather than 403 so the frontend can tell "you need to pay" apart
    from "you may never do this" and show an upgrade prompt instead of an
    error toast. `upgrade_to` lets it deep-link the right plan.
    """
    return HTTPException(
        status_code=402,
        detail={
            "detail": detail,
            "upgrade_to": needs,
            "upgrade_url": "/pricing",
            "plan_name": plans.get_plan(needs).name,
        },
    )


def _cheapest_plan_with(feature: str) -> str:
    """The least expensive plan whose entitlements include `feature`.

    Computed rather than hardcoded so the upgrade prompt stays correct
    when a feature moves between tiers -- the usual failure being a
    message that still tells people to buy Team for something Pro now has.
    """
    for plan in plans.all_plans():
        if getattr(plan.entitlements, feature, False):
            return plan.id
    return "enterprise"


def require_feature(feature: str, label: str):
    """Dependency factory: the caller's plan must include `feature`."""

    def dependency(ctx: PlanContext = Depends(plan_context)) -> PlanContext:
        if not ctx.allows(feature):
            raise _upgrade_error(
                f"{label} is not included in the {ctx.plan.name} plan.",
                needs=_cheapest_plan_with(feature),
            )
        return ctx

    return dependency


def check_archetype(ctx: PlanContext, archetype: str) -> None:
    if not plans.allows_archetype(ctx.plan_id, archetype):
        allowed = ", ".join(ctx.entitlements.archetypes)
        raise _upgrade_error(
            f"The {ctx.plan.name} plan covers {allowed}; "
            f"costing a {archetype} workload needs a paid plan.",
            needs=_cheapest_plan_with("terraform_zip"),
        )


def check_count(ctx: PlanContext, limit_field: str, current: int, label: str) -> None:
    """A countable limit -- saved projects, connected cloud accounts.

    Takes the current count from the caller rather than counting here,
    because the thing being counted lives in a different store each time
    and this module deliberately knows about only two.
    """
    limit = getattr(ctx.entitlements, limit_field)
    if not plans.within(limit, current):
        raise _upgrade_error(
            f"The {ctx.plan.name} plan allows {plans.describe_limit(limit)} "
            f"{label}; you have {current}.",
            needs=_next_plan_with_more(limit_field, limit),
        )


def _next_plan_with_more(limit_field: str, current_limit: int) -> str:
    for plan in plans.all_plans():
        value = getattr(plan.entitlements, limit_field)
        if value == plans.UNLIMITED or (
            current_limit != plans.UNLIMITED and value > current_limit
        ):
            return plan.id
    return "enterprise"


class QuotaGuard:
    """A consumed quota unit that is given back if the work fails.

    Used as a context manager so the release cannot be forgotten:

        with consume_quota(ctx, ESTIMATES, "estimates_per_month") as guard:
            result = do_the_expensive_thing()
            guard.keep()

    Without `keep()` the unit is returned on exit. That ordering is
    deliberate -- the default has to be "give it back", because the
    failure mode of the opposite default is charging somebody one of
    three monthly estimates for a request that 500'd.
    """

    def __init__(self, user_id: str, feature: str, shared_key: str = "") -> None:
        self.user_id = user_id
        self.feature = feature
        self.shared_key = shared_key
        self._keep = False
        self.used = 0

    def keep(self) -> None:
        self._keep = True

    def __enter__(self) -> "QuotaGuard":
        self.used = billing_store.consume(self.user_id, self.feature)
        if self.shared_key:
            billing_store.consume(self.shared_key, self.feature)
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if not self._keep:
            billing_store.release(self.user_id, self.feature)
            if self.shared_key:
                billing_store.release(self.shared_key, self.feature)
        return False  # never swallow the exception


def _quota_error(
    ctx: PlanContext, limit: int, used: int, label: str, limit_field: str
) -> Exception:
    """The 402 for a spent allowance. One wording, two callers."""
    if ctx.is_anonymous:
        # Do NOT name the plan here. The limit being reported is the
        # anonymous trial allowance, not this plan's, and the two differ --
        # saying "the Starter / Free plan includes 5" sent people off to
        # sign up for 3.
        detail = (
            f"You have used all {limit} {label} available without an "
            f"account this month. Signing in gives you your own "
            f"allowance, and the counter resets on the 1st."
        )
    else:
        detail = (
            f"The {ctx.plan.name} plan includes {limit} {label} per "
            f"month and you have used {used}. The counter resets on "
            f"the 1st."
        )
    return _upgrade_error(detail, needs=_next_plan_with_more(limit_field, limit))


def check_quota(ctx: PlanContext, feature: str, limit_field: str, label: str) -> None:
    """Refuse when the allowance is spent, WITHOUT spending another unit.

    For a route that renders work a quota-consuming route already paid for.
    `/terraform` fires `/describe` and `/describe/terraform/inspect` for the
    same description from two separate effects, so charging both would cost
    two of three monthly estimates for one page load -- but leaving inspect
    ungated entirely, which is what it was, made the allowance meaningless:
    the whole priced architecture was available from inspect, unlimited,
    after /describe had started refusing.

    So: inspect requires the allowance to EXIST, and /describe is what
    spends it.
    """
    limit = getattr(ctx.entitlements, limit_field)
    if limit != plans.UNLIMITED:
        used = billing_store.get_usage(ctx.user_id, feature)
        if not plans.within(limit, used):
            raise _quota_error(ctx, limit, used, label, limit_field)
    if ctx.shared_key:
        shared = billing_store.get_usage(ctx.shared_key, feature)
        if not plans.within(ANON_IP_CEILING_PER_MONTH, shared):
            raise _upgrade_error(
                f"So many {label} have come from your network this month that the "
                "free allowance without an account is used up here. Signing in is "
                "free and gives you your own.",
                needs=_next_plan_with_more(limit_field, limit),
            )


def consume_quota(ctx: PlanContext, feature: str, limit_field: str, label: str) -> QuotaGuard:
    """Check the quota, then take one unit. Raises 402 when exhausted."""
    check_quota(ctx, feature, limit_field, label)
    return QuotaGuard(ctx.user_id, feature, ctx.shared_key)


def usage_summary(ctx: PlanContext) -> dict:
    """What the account page and the workspace header show."""
    limit = ctx.entitlements.estimates_per_month
    used = billing_store.get_usage(ctx.user_id, ESTIMATES)
    return {
        "estimates": {
            "used": used,
            "limit": None if limit == plans.UNLIMITED else limit,
            "unlimited": limit == plans.UNLIMITED,
            "remaining": None if limit == plans.UNLIMITED else max(0, limit - used),
            "window": billing_store.window_key(),
        }
    }
