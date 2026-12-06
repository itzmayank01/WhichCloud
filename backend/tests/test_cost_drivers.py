"""`/plan`'s "What moves this estimate" table showed $0.00 in every cell.

The table names the assumptions the engine made -- storage it was not told,
egress it was not told -- and re-prices the plan at half and double each, so
a reader can see which unanswered question actually matters. Every figure in
it was $0.00, including the total range, under a heading asking the reader to
check those assumptions.

Two faults, stacked:

  * `plan_from` passed its own `archetype` PARAMETER into the re-pricing
    runs. That parameter is the caller's optional hint, and `build()` does
    not use it -- it carries the classification on `meta` -- so every re-run
    got None. With no archetype and `_analyse=False` there is no
    classification step to recover it, so each run hit the "not a validated
    pattern" refusal and came back with no tiers.

  * `_reprice_total` turned that into a number: `tier.monthly_total if tier
    else 0.0`. A plan that refused to price became $0.00.
"""

import pytest

from whichcloud import plan as planning

from .test_api import needs_db

#: Priceable, and carries neither a storage nor an egress figure, so both
#: assumed inputs are perturbed.
WORKLOAD = (
    "a billing system for 40 retail stores in India with 200 orders a minute"
)


@pytest.fixture(scope="module")
def planned():
    return planning.build(WORKLOAD)


@needs_db
def test_the_sensitivity_table_is_not_all_zeroes(planned):
    assert planned.cost_drivers, "the table had rows; they were just empty"
    assert any(d["swing"] > 0 for d in planned.cost_drivers), (
        "every cell read $0.00 under a heading asking the reader to check "
        "these assumptions"
    )


@needs_db
def test_re_pricing_actually_re_prices(planned):
    """Half and double must not both equal the base total."""
    base = next(t.monthly_total for t in planned.tiers if t.name == "tier_2")
    storage = next(d for d in planned.cost_drivers if d["field"] == "storage")

    assert storage["low_total"] < base < storage["high_total"], (
        f"storage at half/double priced {storage['low_total']}/"
        f"{storage['high_total']} against a base of {base}"
    )
    assert storage["swing"] == pytest.approx(
        storage["high_total"] - storage["low_total"], abs=0.02
    )


@needs_db
def test_the_total_range_brackets_the_recommended_tier(planned):
    base = next(t.monthly_total for t in planned.tiers if t.name == "tier_2")
    assert planned.total_low > 0 and planned.total_high > 0
    assert planned.total_low <= base <= planned.total_high


@needs_db
def test_a_failed_re_pricing_is_omitted_not_reported_as_zero(monkeypatch):
    """The fault that made a refusal look like a free input.

    A row of $0.00 under "what moves this estimate" reads as "this input
    does not affect the bill", which is a stronger claim than the engine
    can make -- and in this case was not the one it was making.
    """
    real = planning.plan_from

    def unpriceable(constraints, description="", meta=None, **kw):
        plan = real(constraints, description, meta, **kw)
        if not kw.get("_analyse", True):
            plan.tiers = []  # what the archetype refusal produced
        return plan

    monkeypatch.setattr(planning, "plan_from", unpriceable)
    result = real(
        planning.build(WORKLOAD).constraints,
        WORKLOAD,
        archetype="web_app",
    )

    assert result.cost_drivers == [], (
        "a driver that could not be re-priced must be left out, not "
        f"reported as zero: {result.cost_drivers}"
    )
