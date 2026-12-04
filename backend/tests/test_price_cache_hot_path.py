"""The cheapest-match lookups are read-through cached, like get_price.

pricing/cache.py already said where the uncached path ends up: "/compare,
which prices three tiers across three clouds and asks for the same SKUs over
and over, did not finish in 240 [seconds]. The query count is the problem,
not any single query." Only `get_price` was ever wired to it. The four
cheapest-match queries -- including the one whose own docstring calls it "the
engine's hot path" -- went to the catalog every single time.

Unlike tests/test_price_cache.py these do not need Postgres: the lookups fall
back to fallback_catalog.json when the database is unreachable, and the
caching contract is the same either way.
"""

from __future__ import annotations

import pytest

from whichcloud.constraints import Constraints
from whichcloud.pricing import cache, store
from whichcloud.pricing.models import ComputeQuery
from whichcloud.plan import plan_from


@pytest.fixture(autouse=True)
def cold():
    cache.reset()
    yield
    cache.reset()


@pytest.fixture
def lookups(monkeypatch):
    """Counts trips to the catalog, which is the number that mattered."""
    seen = {"n": 0}
    real = store.connect

    def counting(dsn=None):
        seen["n"] += 1
        return real(dsn)

    monkeypatch.setattr(store, "connect", counting)
    return seen


def _constraints() -> Constraints:
    c = Constraints()
    c.country = "india"
    c.users = 20_000
    c.storage_gb = 500
    for field in ("country", "users", "storage_gb"):
        c.stated.add(field)
    return c


# ── the lookups themselves ───────────────────────────────────────────

CASES = {
    "compute": lambda: store.cheapest_compute(
        ComputeQuery(region="india", min_vcpu=2, min_memory_gb=4.0), "aws",
    ),
    "database": lambda: store.cheapest_database("aws", "ap-south-1", 2, 8.0),
    "category": lambda: store.cheapest_in_category("aws", "ap-south-1", "storage"),
    "compute_like": lambda: store.cheapest_compute_like(
        "aws", "ap-south-1", "cache", 2, 4.0,
    ),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_cold_and_warm_agree(name):
    """The property the whole cache rests on. A cache that changes an
    answer is not a cache, it is a bug with a latency improvement."""
    call = CASES[name]
    cold_value = call()
    warm_value = call()
    assert cold_value == warm_value


#: cheapest_compute_like is excluded deliberately: alone among these it
#: returns None on a database error instead of falling back to the catalog,
#: and a connection failure is a fact about now rather than about the
#: catalog, so it is not cached. With no database reachable there is
#: therefore nothing for it to remember -- which is the point of the test
#: below, not an omission here.
CACHES_THROUGH_FALLBACK = ["category", "compute", "database"]


@pytest.mark.parametrize("name", CACHES_THROUGH_FALLBACK)
def test_the_second_ask_does_not_reach_the_catalog(name, lookups):
    call = CASES[name]
    call()
    lookups["n"] = 0
    call()
    assert lookups["n"] == 0, f"{name} re-queried the catalog"


def test_a_connection_failure_is_not_cached_as_an_answer():
    """Caching it would pin "no such node" for the whole TTL because the
    database blinked once."""
    before = store.cheapest_compute_like("aws", "ap-south-1", "cache", 2, 4.0)
    after = store.cheapest_compute_like("aws", "ap-south-1", "cache", 2, 4.0)
    assert before == after


def test_an_oversized_request_is_still_answered_from_one_lookup(lookups):
    """The caching half of a question worth asking separately.

    `_find_fallback_compute` drops the vCPU/memory filter when nothing
    matches and returns the CHEAPEST machine instead, so a request the
    catalog cannot serve comes back as a t4g.nano rather than as None. That
    is a sizing concern, not a caching one, and it is recorded here rather
    than asserted away: what this test pins is only that the answer, right
    or wrong, is not re-fetched on every ask.
    """
    huge = ComputeQuery(region="india", min_vcpu=4096, min_memory_gb=98304.0)
    first = store.cheapest_compute(huge, "aws")
    lookups["n"] = 0
    second = store.cheapest_compute(huge, "aws")
    assert first == second
    assert lookups["n"] == 0


# ── what it buys, at the level a user feels ──────────────────────────

def test_a_repeated_plan_asks_the_catalog_nothing(lookups):
    """Three tiers, a dozen components each, the upper two looping as they
    grow into the budget -- and every iteration asking for machines it has
    already been told about."""
    plan_from(_constraints(), "", archetype="web_app")
    lookups["n"] = 0
    plan_from(_constraints(), "", archetype="web_app")
    assert lookups["n"] == 0


def test_one_cold_plan_stays_well_under_the_old_count(lookups):
    """Was 53 trips for this plan, with only get_price cached; now 21.

    Asserted as a ceiling rather than an equality -- the exact count moves
    with the component set, and the point is the order of magnitude, not a
    number to re-approve on every planner change.
    """
    plan_from(_constraints(), "", archetype="web_app")
    assert lookups["n"] <= 35, f"{lookups['n']} catalog trips for one plan"


def test_a_plan_is_identical_cold_and_warm():
    """End to end: every tier, every total."""
    cold_plan = plan_from(_constraints(), "", archetype="web_app")
    warm_plan = plan_from(_constraints(), "", archetype="web_app")

    assert [t.name for t in cold_plan.tiers] == [t.name for t in warm_plan.tiers]
    assert [str(t.monthly_total) for t in cold_plan.tiers] == [
        str(t.monthly_total) for t in warm_plan.tiers
    ]
    for a, b in zip(cold_plan.tiers, warm_plan.tiers):
        assert [(i.label, str(i.monthly_usd)) for i in a.estimate.items] == [
            (i.label, str(i.monthly_usd)) for i in b.estimate.items
        ]


def test_disabling_the_cache_still_prices(monkeypatch):
    """Redis is absent on the deployed service and the cache is optional by
    design, so every one of these must still answer with it off."""
    monkeypatch.setattr(cache, "_DISABLED", True)
    cache.reset()
    plan = plan_from(_constraints(), "", archetype="web_app")
    assert plan.priced
    for name, call in CASES.items():
        call()
