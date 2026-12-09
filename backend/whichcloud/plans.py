"""What each plan is allowed to do. One source of truth, read by everyone.

Before this module the plans existed only as copy on `/pricing`: the page
advertised "3 architecture estimates per month" on Free and "Connect 1 live
AWS account" on Pro, and the backend enforced neither. Every tier was in
practice Enterprise. A paid plan that grants nothing is worse than no
paid plan, because people pay for it.

So entitlements live here, server-side, and the pricing page is served
FROM this module rather than restating it. A limit that appears in the UI
and not in `ENTITLEMENTS` is a marketing claim; a limit here is a rule.

PRICES ARE LIST PRICES, NOT CONVERSIONS.
`price_inr_paise` is not `price_usd_cents` at some exchange rate. This
codebase has already been bitten once by inventing an FX rate it had no
source for (a budget stated in rupees was silently converted), and a
subscription price is a product decision besides -- nobody lists ₹2,414.
These are round numbers chosen for the Indian market and checked by
`test_inr_prices_are_not_an_fx_conversion`. Change them by editing them.

GATEWAY CHOICE FOLLOWS CURRENCY, NOT THE OTHER WAY AROUND.
Stripe takes the USD prices, Razorpay takes the INR ones. Both write the
same `Subscription` row, so `entitlements_for()` cannot tell which
gateway paid -- which is the point. See `payments/__init__.py`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from typing import Literal

#: Plan ids, cheapest first. Order matters: `is_at_least` compares rank,
#: so an entitlement check reads "team or better" rather than naming every
#: plan above it.
PLAN_IDS: tuple[str, ...] = ("free", "pro", "team", "enterprise")

Currency = Literal["usd", "inr"]

#: Quota windows. Only "month" exists today; named so a future per-day
#: limit does not have to guess what the counter meant.
QUOTA_WINDOW = "month"

#: A quota of this value means "no ceiling". Not None, because None in a
#: comparison is the kind of thing that silently permits everything.
UNLIMITED = -1


@dataclass(frozen=True)
class Entitlements:
    """What a plan may do. Every field is enforced somewhere.

    Adding a field here without a check that reads it is the failure this
    module exists to prevent, so `test_every_entitlement_is_enforced`
    greps for each name and fails if nothing uses it.
    """

    #: Architecture estimates per month. The Free limit the page already
    #: advertises.
    estimates_per_month: int = 3
    #: Archetypes the planner will cost. Free gets web apps only, which is
    #: what the comparison table says.
    archetypes: tuple[str, ...] = ("web_app",)
    #: Live cloud accounts connectable for FinOps.
    cloud_accounts: int = 0
    #: Saved architectures in the Projects Hub.
    saved_projects: int = 3
    #: Largest billing CSV accepted by the audit, in megabytes. 0 disables.
    bill_audit_mb: int = 0
    #: Full production Terraform ZIP, as opposed to the single-file preview.
    terraform_zip: bool = False
    #: The multi-environment IaC studio and its drift detection.
    iac_environments: bool = False
    #: Clerk Organizations: shared workspaces and RBAC.
    team_workspaces: bool = False
    #: Scheduled telemetry polling and the weekly digest.
    scheduled_reports: bool = False
    #: Support channel, for display only -- nothing enforces this one, and
    #: it is marked so the enforcement test does not demand a check.
    support: str = "community"

    #: Fields that are presentation, not permission. The enforcement test
    #: skips these.
    DISPLAY_ONLY = ("support",)

    #: Entitlements with no feature behind them YET. Listed rather than
    #: quietly passing the enforcement test, because the two states look
    #: identical from the outside and only one of them is honest.
    #:
    #: `team_workspaces` needs Clerk Organizations wired up; nothing in the
    #: app is org-scoped today, so there is no shared workspace to withhold.
    #: `scheduled_reports` needs a scheduler -- the weekly FinOps digest is
    #: advertised and does not exist in any tier.
    #: `iac_environments` is a harder case: the routes it would gate
    #: (`/api/iac/*`) authenticate with an X-API-Key and their own
    #: viewer/devops/admin roles, not a Clerk session, so a plan gate there
    #: would demand a token those callers cannot obtain -- it would break the
    #: subsystem rather than restrict it. Gating it needs plan-bearing API
    #: keys first. See the note at the top of `iac_api.py`.
    #:
    #: Both are sold on `/pricing`. Until they are built, the right fix is
    #: to build them or stop selling them, not to add a check that gates
    #: nothing. Removing a name from this tuple without adding real
    #: enforcement fails `test_every_entitlement_field_is_enforced_somewhere`.
    NOT_YET_BUILT = ("team_workspaces", "scheduled_reports", "iac_environments")


#: The catalog. `price_*` of 0 means the tier is not self-serve: Enterprise
#: is a conversation, and `checkout_allowed` is False for it.
@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    tagline: str
    price_usd_cents: int
    price_inr_paise: int
    #: Annual price per month, for the toggle the page already shows.
    annual_usd_cents_per_month: int
    annual_inr_paise_per_month: int
    entitlements: Entitlements
    checkout_allowed: bool = True
    badge: str = ""

    @property
    def rank(self) -> int:
        return PLAN_IDS.index(self.id)

    def price_minor(self, currency: Currency, *, annual: bool = False) -> int:
        """Price in the currency's minor unit (cents, paise)."""
        if currency == "usd":
            return self.annual_usd_cents_per_month * 12 if annual else self.price_usd_cents
        if currency == "inr":
            return self.annual_inr_paise_per_month * 12 if annual else self.price_inr_paise
        raise ValueError(f"no price in {currency!r}; add one to plans.py")


_CATALOG: dict[str, Plan] = {
    "free": Plan(
        id="free",
        name="Starter / Free",
        tagline="Explore the multi-cloud price index and size simple workloads.",
        price_usd_cents=0,
        price_inr_paise=0,
        annual_usd_cents_per_month=0,
        annual_inr_paise_per_month=0,
        checkout_allowed=False,  # nothing to charge for
        entitlements=Entitlements(
            # MUST stay above entitlements.ANON_ESTIMATES_PER_MONTH (5).
            # This was 3, which made signing up a DOWNGRADE: a visitor got
            # five estimates with no account, and the product answered
            # "Sign in -- it's free" and "signing in gives you your own
            # allowance" while quietly cutting them to three. Someone who
            # took that advice was punished for it, and the one action
            # that starts a relationship with a user was the action that
            # cost them something.
            #
            # test_allowance_invariants.py holds the ordering so it cannot
            # silently invert again. The number itself is a pricing call
            # and is meant to be edited; the ordering is not.
            estimates_per_month=10,
            archetypes=("web_app",),
            cloud_accounts=0,
            saved_projects=3,
            bill_audit_mb=0,
            terraform_zip=False,
            iac_environments=False,
            team_workspaces=False,
            scheduled_reports=False,
            support="community",
        ),
    ),
    "pro": Plan(
        id="pro",
        name="Pro Engineer",
        badge="Most Popular",
        tagline="For freelance architects, senior DevOps engineers, and fast-moving founders.",
        price_usd_cents=2_900,
        price_inr_paise=249_000,  # ₹2,490 -- a list price, not $29 converted
        annual_usd_cents_per_month=2_400,
        annual_inr_paise_per_month=207_000,  # ₹2,070/mo billed yearly
        entitlements=Entitlements(
            estimates_per_month=UNLIMITED,
            archetypes=("*",),
            cloud_accounts=1,
            saved_projects=25,
            bill_audit_mb=50,
            terraform_zip=True,
            iac_environments=False,
            team_workspaces=False,
            scheduled_reports=False,
            support="priority-email",
        ),
    ),
    "team": Plan(
        id="team",
        name="Team & Scale",
        badge="Best Value for Teams",
        tagline="For scaling startups and platform teams managing multi-cloud infrastructure.",
        price_usd_cents=9_900,
        price_inr_paise=849_000,  # ₹8,490
        annual_usd_cents_per_month=8_200,
        annual_inr_paise_per_month=705_000,  # ₹7,050/mo billed yearly
        entitlements=Entitlements(
            estimates_per_month=UNLIMITED,
            archetypes=("*",),
            cloud_accounts=5,
            saved_projects=UNLIMITED,
            bill_audit_mb=200,
            terraform_zip=True,
            iac_environments=True,
            team_workspaces=True,
            scheduled_reports=True,
            support="slack",
        ),
    ),
    "enterprise": Plan(
        id="enterprise",
        name="Enterprise",
        tagline="For high-scale enterprises needing custom pricing, EDP contracts, and private compliance.",
        price_usd_cents=49_900,
        price_inr_paise=4_299_000,  # ₹42,990
        annual_usd_cents_per_month=41_500,
        annual_inr_paise_per_month=3_575_000,
        # Enterprise is a contract, not a card. The page already points at
        # sales@; letting a card buy it would promise an SLA and a named
        # architect that no webhook can deliver.
        checkout_allowed=False,
        entitlements=Entitlements(
            estimates_per_month=UNLIMITED,
            archetypes=("*",),
            cloud_accounts=UNLIMITED,
            saved_projects=UNLIMITED,
            bill_audit_mb=1_000,
            terraform_zip=True,
            iac_environments=True,
            team_workspaces=True,
            scheduled_reports=True,
            support="dedicated-architect",
        ),
    ),
}

#: The plan an unknown or unsubscribed caller gets. Deliberately the most
#: restrictive one: a lookup that fails must not hand out Pro.
DEFAULT_PLAN_ID = "free"


def all_plans() -> list[Plan]:
    """The catalog, cheapest first, for the pricing page to render."""
    return [_CATALOG[pid] for pid in PLAN_IDS]


def get_plan(plan_id: str | None) -> Plan:
    """A plan by id, falling back to Free rather than raising.

    Falls back because the caller is usually resolving a subscription row
    written by a webhook, and a plan id this build does not recognise
    (renamed tier, rolled-back deploy) must degrade to the free tier
    rather than 500 the request or, worse, grant everything.
    """
    return _CATALOG.get((plan_id or "").strip().lower(), _CATALOG[DEFAULT_PLAN_ID])


def is_at_least(plan_id: str, floor: str) -> bool:
    """True when `plan_id` ranks at or above `floor`."""
    return get_plan(plan_id).rank >= get_plan(floor).rank


def entitlements_for(plan_id: str | None) -> Entitlements:
    """What this plan may do. The one function permission checks call.

    Note it takes a plan id and nothing else -- not a gateway, not a
    currency, not a customer. Stripe and Razorpay both resolve to a plan
    id before they get here, so no entitlement can depend on who charged.
    """
    return get_plan(plan_id).entitlements


def allows_archetype(plan_id: str | None, archetype: str) -> bool:
    allowed = entitlements_for(plan_id).archetypes
    return "*" in allowed or archetype in allowed


def within(limit: int, used: int) -> bool:
    """Is `used` still inside `limit`, treating UNLIMITED as no ceiling."""
    return True if limit == UNLIMITED else used < limit


def describe_limit(limit: int) -> str:
    return "Unlimited" if limit == UNLIMITED else str(limit)


# ---------------------------------------------------------------- overrides


def _env_override(plan_id: str, field_name: str) -> int | None:
    """Let a deployment move a number without a code change.

    `WHICHCLOUD_PLAN_FREE_ESTIMATES_PER_MONTH=10` raises the free quota.
    Only integer entitlements, and only upward-or-downward within the
    integer fields -- a deployment cannot flip a boolean feature on this
    way, because that is the kind of thing that should show up in a diff.
    """
    raw = os.getenv(f"WHICHCLOUD_PLAN_{plan_id.upper()}_{field_name.upper()}")
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def apply_env_overrides() -> None:
    """Re-read the integer quotas from the environment, in place."""
    for pid, plan in list(_CATALOG.items()):
        changes: dict[str, int] = {}
        for fname, fval in vars(plan.entitlements).items():
            if not isinstance(fval, int) or isinstance(fval, bool):
                continue
            override = _env_override(pid, fname)
            if override is not None:
                changes[fname] = override
        if changes:
            _CATALOG[pid] = replace(
                plan, entitlements=replace(plan.entitlements, **changes)
            )


apply_env_overrides()
