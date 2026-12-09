"""The operator is not locked out of their own product by its free tier.

Three estimates a month is right for a stranger evaluating the product and
wrong for the person demonstrating it, who hits "allowance spent" on their
own live site and can do nothing about it until the 1st.

These tests pin both directions. The grant is the feature; the refusals are
the reason it is safe to ship -- an entitlement bypass that is sloppy about
who it matches is a way to hand Enterprise to strangers.
"""

import pytest

from whichcloud import entitlements, plans


def _estimates_free() -> int:
    """Read rather than repeat: this test is about who is exempt, not about
    what the free allowance happens to be this month."""
    return plans.get_plan(plans.DEFAULT_PLAN_ID).entitlements.estimates_per_month

OWNER = "user_2abcOWNERxyz"
STRANGER = "user_2defSTRANGER"


@pytest.fixture(autouse=True)
def _no_subscriptions(monkeypatch):
    """Nobody here has paid for anything, so the plan must come from the
    exemption alone rather than from a row left by another test."""
    monkeypatch.setattr(
        entitlements.billing_store, "get_subscription", lambda _uid: None
    )


def _set(monkeypatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv(entitlements.UNLIMITED_OWNERS_ENV, raising=False)
    else:
        monkeypatch.setenv(entitlements.UNLIMITED_OWNERS_ENV, value)


def test_configured_owner_gets_everything(monkeypatch):
    _set(monkeypatch, OWNER)
    ctx = entitlements.context_for(OWNER)

    assert ctx.plan_id == "enterprise"
    assert ctx.entitlements.estimates_per_month == plans.UNLIMITED
    assert ctx.allows("terraform_zip")
    assert ctx.allows("iac_environments")
    assert ctx.entitlements.archetypes == ("*",)


def test_the_exemption_is_not_sold_as_a_subscription(monkeypatch):
    """An exempt owner has never paid. Reporting them as an active
    Enterprise customer would corrupt every revenue figure that reads
    status, and hide the exemption from whoever audits it later."""
    _set(monkeypatch, OWNER)
    assert entitlements.context_for(OWNER).status == "owner"


def test_everyone_else_is_still_metered(monkeypatch):
    _set(monkeypatch, OWNER)
    ctx = entitlements.context_for(STRANGER)

    assert ctx.plan_id == plans.DEFAULT_PLAN_ID
    assert ctx.entitlements.estimates_per_month == _estimates_free()
    assert not ctx.allows("terraform_zip")


@pytest.mark.parametrize(
    "configured",
    [
        None,          # never set
        "",            # set but empty
        "   ",         # whitespace only
        ",,",          # separators with nothing between them
    ],
)
def test_an_unset_or_empty_list_exempts_nobody(monkeypatch, configured):
    """The default has to be that this feature does not exist. A bug that
    turns an empty value into a match gives every caller Enterprise."""
    _set(monkeypatch, configured)

    assert entitlements._unlimited_owners() == frozenset()
    assert entitlements.context_for(OWNER).plan_id == plans.DEFAULT_PLAN_ID
    assert entitlements.context_for("").plan_id == plans.DEFAULT_PLAN_ID


def test_a_wildcard_is_a_literal_and_matches_no_real_user(monkeypatch):
    """If someone reaches for "*" expecting it to mean "everyone", it must
    fail safe rather than open the product to the internet."""
    _set(monkeypatch, "*")
    assert entitlements.context_for(OWNER).plan_id == plans.DEFAULT_PLAN_ID


def test_matching_is_exact_not_partial_or_case_folded(monkeypatch):
    """Clerk ids are case-sensitive, and a prefix match would let anyone
    who could register a longer id inherit the exemption."""
    _set(monkeypatch, OWNER)

    for near_miss in (
        OWNER.upper(),
        OWNER.lower(),
        OWNER[:-1],          # prefix
        OWNER + "0",         # extension
        " " + OWNER,         # caller-side whitespace is not stripped for us
    ):
        if near_miss == OWNER:
            continue
        assert (
            entitlements.context_for(near_miss).plan_id == plans.DEFAULT_PLAN_ID
        ), f"{near_miss!r} must not inherit the owner's exemption"


def test_several_owners_and_untidy_spacing(monkeypatch):
    """A real value pasted from a dashboard carries spaces."""
    other = "user_2ghiSECOND"
    _set(monkeypatch, f"  {OWNER} , {other}  ")

    assert entitlements.context_for(OWNER).plan_id == "enterprise"
    assert entitlements.context_for(other).plan_id == "enterprise"
    assert entitlements.context_for(STRANGER).plan_id == plans.DEFAULT_PLAN_ID


def test_anonymous_callers_are_untouched(monkeypatch):
    """The anonymous bucket is IP-keyed. An "anon:" pseudo-id must never
    collide with the exemption, however the list is configured."""
    _set(monkeypatch, "anon:1.2.3.4")
    ctx = entitlements.context_for("anon:9.9.9.9")
    assert ctx.plan_id == plans.DEFAULT_PLAN_ID
