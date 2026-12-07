"""The engine cache is bounded by bytes held, not by number of entries.

`_ENGINE_CACHE_MAX = 256` entries sounds conservative and was not. Measured
against a real response:

    one /compare answer   207 KiB serialised   629 KiB as live objects
    256 of them           ~157 MiB of heap

on a free instance with 512 MiB total, shared with Python itself, psycopg,
the catalog working set and every in-flight request. Nothing ever surfaced
because the TTL was 300s, so entries expired long before the cache could
fill -- the count budget was never actually reached.

Lengthening the TTL to six hours (so that a visitor who tweaks one number
and asks again does not pay the full cold cost twice) removes that
accident, which is why the byte budget had to come first.
"""

from __future__ import annotations

import pytest

from whichcloud import api


@pytest.fixture(autouse=True)
def _clean():
    api._reset_engine_cache()
    limits = (api._ENGINE_CACHE_MAX_BYTES, api._ENGINE_CACHE_MAX, api._ENGINE_CACHE_TTL_S)
    yield
    (api._ENGINE_CACHE_MAX_BYTES, api._ENGINE_CACHE_MAX, api._ENGINE_CACHE_TTL_S) = limits
    api._reset_engine_cache()


def _blob(kib: int) -> dict:
    """A value whose heap cost is dominated by a known payload size."""
    return {"payload": "x" * (kib * 1024)}


def _held() -> int:
    return sum(entry[2] for entry in api._engine_cache.values())


# ── the budget ──────────────────────────────────────────────────────────


def test_the_cache_stops_growing_at_the_byte_budget():
    api._ENGINE_CACHE_MAX_BYTES = 2 * 1024 * 1024  # 2 MiB
    api._ENGINE_CACHE_MAX = 10_000               # not the binding limit here
    for i in range(60):
        api._cached_engine_call(f"blob-{i}", lambda i=i: _blob(256))
    assert api._engine_cache_bytes <= api._ENGINE_CACHE_MAX_BYTES, (
        f"held {api._engine_cache_bytes} over budget {api._ENGINE_CACHE_MAX_BYTES}"
    )
    assert len(api._engine_cache) < 60, "nothing was evicted"


def test_eviction_drops_the_least_recently_used_first():
    api._ENGINE_CACHE_MAX_BYTES = 1024 * 1024
    for i in range(4):
        api._cached_engine_call(f"lru-{i}", lambda i=i: _blob(200))
    # Touch the oldest surviving key so it is no longer the least recent.
    survivors = list(api._engine_cache)
    api._cached_engine_call(survivors[0], lambda: pytest.fail("should be a hit"))
    api._cached_engine_call("lru-new", lambda: _blob(200))
    assert survivors[0] in api._engine_cache, "evicted a freshly-read entry"


def test_the_counter_matches_what_is_actually_held():
    api._ENGINE_CACHE_MAX_BYTES = 4 * 1024 * 1024
    for i in range(20):
        api._cached_engine_call(f"sum-{i}", lambda i=i: _blob(64))
    assert api._engine_cache_bytes == _held()


def test_recomputing_the_same_key_does_not_double_count():
    api._ENGINE_CACHE_TTL_S = 0  # every read is a miss, so each call recomputes
    for _ in range(8):
        api._cached_engine_call("same", lambda: _blob(128))
    assert len(api._engine_cache) == 1
    assert api._engine_cache_bytes == _held(), "stale bytes left behind by a refresh"


def test_the_entry_ceiling_still_guards_a_flood_of_tiny_entries():
    api._ENGINE_CACHE_MAX_BYTES = 512 * 1024 * 1024  # never binding
    api._ENGINE_CACHE_MAX = 32
    for i in range(400):
        api._cached_engine_call(f"tiny-{i}", lambda i=i: {"n": i})
    assert len(api._engine_cache) <= 32


def test_an_entry_larger_than_the_whole_budget_does_not_wedge_the_cache():
    """Keeping it would mean caching nothing else ever again."""
    api._ENGINE_CACHE_MAX_BYTES = 64 * 1024
    api._cached_engine_call("huge", lambda: _blob(4096))
    assert api._engine_cache_bytes <= api._ENGINE_CACHE_MAX_BYTES
    api._cached_engine_call("small", lambda: {"n": 1})
    assert "small" in api._engine_cache, "a single huge value locked the cache out"


# ── the accounting is hard to desync ────────────────────────────────────


def test_reset_clears_the_counter_with_the_contents():
    api._cached_engine_call("r1", lambda: _blob(32))
    assert api._engine_cache_bytes > 0
    api._reset_engine_cache()
    assert len(api._engine_cache) == 0
    assert api._engine_cache_bytes == 0


def test_a_raw_clear_is_healed_rather_than_accumulated():
    """Tests reach for .clear() naturally; it must not strand the counter."""
    api._cached_engine_call("h1", lambda: _blob(128))
    api._engine_cache.clear()          # desync on purpose
    api._cached_engine_call("h2", lambda: _blob(8))
    assert api._engine_cache_bytes == _held(), "counter kept bytes it no longer holds"


# ── the size estimate ───────────────────────────────────────────────────


def test_a_size_estimate_is_never_zero():
    """A zero would exempt the value from the budget permanently."""
    for value in ({}, [], "", 0, None, set()):
        assert api._entry_bytes(value) >= 1


def test_a_bigger_value_measures_bigger():
    assert api._entry_bytes(_blob(512)) > api._entry_bytes(_blob(8))


def test_a_self_referencing_value_terminates():
    loop: dict = {"n": 1}
    loop["self"] = loop
    assert api._entry_bytes(loop) >= 1


def test_an_unwalkable_value_is_charged_rather_than_treated_as_free():
    class Hostile:
        @property
        def __dict__(self):  # type: ignore[override]
            raise RuntimeError("no introspection here")

    assert api._entry_bytes(Hostile()) > 0


def test_shared_subobjects_are_counted_once():
    shared = _blob(256)
    once = api._entry_bytes({"a": shared})
    twice = api._entry_bytes({"a": shared, "b": shared})
    assert twice < once * 1.5, "identity de-duplication is not happening"


# ── the TTL this was all for ────────────────────────────────────────────


def test_the_ttl_is_long_enough_to_help_a_real_visitor():
    """300s was shorter than the gap between a read and a re-ask."""
    assert api._ENGINE_CACHE_TTL_S >= 3600, (
        "a sub-hour TTL puts us back to serving cold recomputes to repeat visitors"
    )


def test_the_warmer_still_refreshes_well_inside_the_ttl():
    assert api._CACHE_WARM_INTERVAL_S < api._ENGINE_CACHE_TTL_S
