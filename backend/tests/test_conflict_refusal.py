"""An unsatisfiable description is refused, not answered with a 500.

"EU customer data must never leave the EU" and "we cannot lose a single
document edit, ever" are both perfectly readable, and no single-region
design satisfies the pair. Every archetype with its own service graph
reported that as IncompatibleRequirements and refused with the conflict
named. web_app -- still built by _spec_for, which predates the archetypes
package -- raised a bare AssertionError in the tier loop, so the same
description answered 400 under four shapes and 500 "Internal Server Error"
under the fifth.
"""

import pytest

from whichcloud.constraint_filter import FilterResult
from whichcloud.constraints import Constraints
from whichcloud import plan as plan_module
from whichcloud.plan import plan_from


VIOLATION = (
    "keeps every copy in one region, so losing the region loses the data "
    "— you said it cannot be lost"
)


def _demanding() -> Constraints:
    c = Constraints()
    c.country = "india"
    c.country_lock = True
    c.durability = "high"
    c.availability = "high"
    c.availability_class = "always_on"
    c.users = 180_000
    c.storage_gb = 40_000
    for field in ("country", "durability", "availability", "users", "storage_gb"):
        c.stated.add(field)
    return c


@pytest.fixture
def every_design_fails(monkeypatch):
    """Whatever the generator builds, the filter rejects it.

    Stubbed rather than reproduced from a description, because the point
    under test is what the tier loop DOES with a rejection -- not which
    inputs provoke one, which moves with the generator.
    """
    monkeypatch.setattr(
        plan_module, "check",
        lambda *a, **k: FilterResult(valid=False, violations=[VIOLATION]),
    )


def test_web_app_refuses_instead_of_raising(every_design_fails):
    """The regression. This used to be AssertionError -> HTTP 500."""
    plan = plan_from(_demanding(), "", archetype="web_app")
    assert not plan.priced
    assert plan.tiers == []


def test_the_refusal_names_the_requirement_that_could_not_hold(every_design_fails):
    plan = plan_from(_demanding(), "", archetype="web_app")
    assert "cannot both hold in one design" in plan.archetype_note
    assert VIOLATION in plan.withheld_reason


def test_the_refusal_says_what_to_do_about_it(every_design_fails):
    """Which requirement to relax is the user's call, so it has to be asked."""
    plan = plan_from(_demanding(), "", archetype="web_app")
    assert "Relax one of the two" in plan.withheld_reason


def test_the_reader_is_still_reported_on_a_refusal(every_design_fails):
    """A refusal is still an answer: the extraction is a real finding, and
    hiding it leaves nobody able to judge whether the refusal was fair."""
    plan = plan_from(_demanding(), "", archetype="web_app")
    assert plan.extraction_reader


def test_a_satisfiable_description_still_prices():
    """The stub is the only reason the tests above refuse -- without it the
    same constraints must still produce three priced tiers, or this file is
    asserting against a planner that refuses everything."""
    plan = plan_from(_demanding(), "", archetype="web_app")
    assert plan.priced
    assert len(plan.tiers) == 3
