"""Two requests for the same description must not each pay a model call.

/terraform opens two effects on mount -- api.describe for the diagram and
api.describeInspectTf for the files -- against the same text. They fire
together, so both missed the durable cache (nothing is written there until
the first finishes), both called a model, and on a backend running
WEB_CONCURRENCY=1 the second queued behind the first. Roughly 10s became
roughly 20s and one free-tier quota charge became two. The copy that
shipped for this ("can take up to 20s") described the symptom accurately.
"""

import threading
import time

import pytest

from whichcloud import llm_extract


PROMPT = "A web app for 20,000 users a month with a Postgres database."


def _payload() -> "llm_extract.Extraction":
    """A valid reading, with every field marked unstated.

    What the reader returns does not matter here -- only how many times it
    is asked. It has to validate, though: a payload that raises would send
    every caller down the phrase-table fallback and the counts would look
    right for the wrong reason.
    """
    return llm_extract.Extraction(
        **{name: llm_extract._unstated() for name in llm_extract.Extraction.model_fields
           if name != "archetypes"},
        archetypes=[],
    )


@pytest.fixture(autouse=True)
def empty_sharing_state(monkeypatch):
    """Each test starts with nothing in flight and nothing remembered."""
    # conftest disables the reader for the whole suite. Every test here
    # replaces _call_with_failover with a stub, so lifting that guard calls
    # no model -- it only lets the code under test reach the stub.
    monkeypatch.delenv("WHICHCLOUD_DISABLE_LLM", raising=False)
    monkeypatch.delenv("WHICHCLOUD_OFFLINE", raising=False)
    monkeypatch.setattr(llm_extract, "_READINGS", llm_extract.OrderedDict())
    monkeypatch.setattr(llm_extract, "_READING", {})
    monkeypatch.setattr(llm_extract, "_READING_GUARD", threading.Lock())
    # The durable cache lives in Postgres; these tests are about the layer
    # in front of it, so it must not answer first.
    monkeypatch.setattr(
        llm_extract.store, "cached_constraints", lambda *a, **k: None,
    )
    monkeypatch.setattr(
        llm_extract.store, "cache_constraints", lambda *a, **k: None,
    )


@pytest.fixture
def slow_reader(monkeypatch):
    """A model call that takes long enough for a second request to arrive."""
    calls = []

    def fake(description):
        calls.append(description)
        time.sleep(0.4)
        return _payload(), "groq"

    monkeypatch.setattr(llm_extract, "_call_with_failover", fake)
    return calls


def test_two_concurrent_readings_call_the_model_once(slow_reader):
    results = []

    def read():
        results.append(llm_extract.extract(PROMPT))

    threads = [threading.Thread(target=read) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert len(slow_reader) == 1, (
        f"{len(slow_reader)} model calls for one description"
    )
    assert len(results) == 4, "every caller must still get an answer"


def test_every_caller_gets_its_own_constraints(slow_reader):
    """Constraints is mutable and the audit writes to it, so handing the
    leader's object to the waiters would let one request's correction land
    in another's plan."""
    objects = []

    def read():
        objects.append(llm_extract.extract(PROMPT)[0])

    threads = [threading.Thread(target=read) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert len({id(o) for o in objects}) == 3


def test_a_later_request_reuses_the_reading(slow_reader):
    """Not only the concurrent case: the second page to ask for the same
    description should not re-read it either."""
    llm_extract.extract(PROMPT)
    llm_extract.extract(PROMPT)
    assert len(slow_reader) == 1


def test_a_different_description_is_read_on_its_own(slow_reader):
    llm_extract.extract(PROMPT)
    llm_extract.extract("A static marketing site with four pages.")
    assert len(slow_reader) == 2


def test_a_caller_that_asked_for_a_fresh_reading_gets_one(slow_reader):
    llm_extract.extract(PROMPT)
    llm_extract.extract(PROMPT, use_cache=False)
    assert len(slow_reader) == 2


def test_a_failed_reading_does_not_strand_the_waiters(monkeypatch):
    """The leader raising must release the Event, or every later request for
    that description blocks for the full wait before doing its own work."""
    attempts = []

    def angry(description):
        attempts.append(description)
        time.sleep(0.2)
        raise RuntimeError("every model is out of capacity")

    monkeypatch.setattr(llm_extract, "_call_with_failover", angry)

    started = time.monotonic()
    first = llm_extract.extract(PROMPT)
    second = llm_extract.extract(PROMPT)
    elapsed = time.monotonic() - started

    # Both fell back, neither waited on a dead leader.
    assert first[1].degraded and second[1].degraded
    assert elapsed < 5, f"took {elapsed:.1f}s -- a waiter blocked on a dead leader"
    assert len(attempts) == 2


def test_the_shared_reading_says_it_was_shared(slow_reader):
    """A reader label nobody can trace is how a degraded answer passes for a
    full one; this answer did not come from a model call of its own."""
    llm_extract.extract(PROMPT)
    _, meta = llm_extract.extract(PROMPT)
    assert meta.cached
    assert "shared" in meta.reader
