"""Signing in must never give a visitor less than they already had.

The product tells an anonymous caller, in the API's own words, "Signing in
gives you your own allowance", and the button under it says "Sign in --
it's free". Both were false: anonymous callers got five estimates a month
and an account got three, so the one action that begins a relationship
with a user was the action that cost them something.

Nothing crashed, no test failed, and nobody would notice from the code --
the two numbers live in different modules (plans.py and entitlements.py)
and neither mentions the other. That is exactly the kind of fact that
needs a test rather than a comment.
"""

import pytest

from whichcloud import entitlements, plans

PAID_ORDER = ["free", "pro", "team", "enterprise"]


def _estimates(plan_id: str) -> int:
    return plans.get_plan(plan_id).entitlements.estimates_per_month


def test_signing_in_is_an_upgrade_not_a_downgrade():
    anon = entitlements.ANON_ESTIMATES_PER_MONTH
    free = _estimates("free")

    assert free > anon, (
        f"The free plan gives {free} estimates a month and no account at "
        f"all gives {anon}. The product invites people to sign in for "
        f"'their own allowance' -- it must not shrink when they do."
    )


def test_the_default_plan_is_the_one_being_compared():
    """Guards the test above against the default plan being renamed or
    repointed, which would leave it asserting something true about a plan
    no new user is ever on."""
    assert plans.DEFAULT_PLAN_ID == "free"


@pytest.mark.parametrize(
    "lower,higher", list(zip(PAID_ORDER, PAID_ORDER[1:]))
)
def test_a_more_expensive_plan_never_gives_fewer_estimates(lower, higher):
    """Paying more must not buy less. UNLIMITED is -1, so compare on a
    scale where unlimited is the largest value rather than the smallest --
    a naive `>=` reads -1 as worse than 3 and would pass this backwards."""

    def rank(plan_id: str) -> float:
        value = _estimates(plan_id)
        return float("inf") if value == plans.UNLIMITED else float(value)

    assert rank(higher) >= rank(lower), (
        f"{higher} gives fewer estimates than {lower}"
    )


def test_every_plan_offers_at_least_one_estimate():
    """A plan that priced nothing would be a paid dead end."""
    for plan_id in PAID_ORDER:
        value = _estimates(plan_id)
        assert value == plans.UNLIMITED or value >= 1, (
            f"{plan_id} allows {value} estimates per month"
        )
