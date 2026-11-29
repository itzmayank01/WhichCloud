"""Module: workload archetype. Which shape a description matches, chosen
from a finite set this engine has -- or has not yet -- been taught to
build, and refusing to price when nothing fits confidently.

The coverage map (tests/probes/coverage.md) found six workload shapes
this engine had never been shown, all silently priced as EC2 + RDS
anyway. This module is the fix's first half: classify honestly, and
withhold pricing for any shape nothing has validated. The second half --
teaching the engine web_app's siblings -- happens one archetype at a
time, in the coverage map's severity order, each promoted into
IMPLEMENTED_ARCHETYPES only once its own service graph and fixture
exist.

Two rules make the phrase table below safe to be incomplete, which it
permanently will be:

  1. EVERY archetype must earn its classification from its own positive
     evidence. There is no fallback branch. web_app is not the default
     that wins when nothing else matches -- being the shape the engine
     happens to already build is not evidence about the workload, and
     treating it as such is exactly the silent default the coverage map
     found.
  2. Ambiguity resolves to unknown. No match, or a tie between two
     archetypes, means unknown -- and unknown withholds pricing.

So a missing phrase costs a refusal, never a confident wrong bill. That
is the whole trade, and it is why this table can be added to safely
later (including by replacing it wholesale with an LLM extractor, which
is the recorded follow-up) without any of it being load-bearing for
correctness.
"""

from __future__ import annotations

ARCHETYPES = (
    "web_app", "static_site", "batch_etl", "event_driven",
    "ml_inference", "realtime", "migration",
)
UNKNOWN = "unknown"

#: Archetypes with a real, priced service graph.
#:
#: DERIVED, never hand-maintained. It used to be a literal set, which
#: meant a name could be added here with no spec branch behind it and the
#: engine would confidently price a shape it had never been taught to
#: build -- exactly the failure the coverage map documented. Now a shape
#: is priceable if and only if a graph is registered for it, so the two
#: cannot drift apart.
#:
#: web_app predates the archetypes package and is still built by
#: plan._spec_for; it is named here explicitly until it is moved over.
def _implemented() -> frozenset[str]:
    from whichcloud.archetypes import implemented

    return frozenset({"web_app"}) | implemented()


IMPLEMENTED_ARCHETYPES = _implemented()

#: The three states a classification can land in. Both non-priced states
#: withhold pricing, but they are different claims and get different
#: copy: "we know what this is and haven't built it" is a far more
#: useful answer than "we don't know what this is", and collapsing them
#: throws away the more informative half.
PRICED = "priced"
RECOGNISED_UNPRICED = "recognised_unpriced"
STATE_UNKNOWN = "unknown"
#: Two or more shapes both clear the evidence bar. Not a failure to
#: classify -- a correct reading of a prompt that describes two
#: workloads. Withholds pricing like the other non-priced states,
#: because costing one half and presenting it as the whole is precisely
#: the confident-wrong-answer this engine refuses to give.
COMPOSITE = "composite"

#: Human-readable names, for copy that has to say what was found.
ARCHETYPE_LABELS: dict[str, str] = {
    "web_app": "a web application",
    "static_site": "a static site",
    "batch_etl": "a scheduled batch job",
    "event_driven": "an event-driven service",
    "ml_inference": "a model-serving endpoint",
    "realtime": "a real-time service",
    "migration": "a server migration",
}


def describe(name: str) -> str:
    return ARCHETYPE_LABELS.get(name, name)


#: Counted out in words up to the point where a description naming this
#: many distinct shapes is the real problem, not the wording.
_COUNT_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}


def _serial(items: list[str]) -> str:
    """A list a person would read out: "a, b, and c", not "a and b and c"."""
    if len(items) < 2:
        return items[0] if items else ""
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def composite_message(names: list[str]) -> str:
    """Copy that names the shapes found. A refusal that cannot say what it
    found is barely better than a guess.

    The count was the literal word "two" and the labels were joined with
    " and ", so a description that matched four shapes refused like this:

        This describes two workloads - a web application and a scheduled
        batch job and a real-time service and a model-serving endpoint.

    which miscounts in its first three words and then reads like a child
    listing presents. The number is the useful part of this sentence: it is
    how the person knows how many descriptions to split theirs into.
    """
    seen: list[str] = []
    for name in names:
        label = describe(name)
        if label not in seen:
            seen.append(label)
    if len(seen) < 2:
        return (
            "This describes more than one workload. Price them separately, "
            "or tell us which to cost first."
        )
    count = _COUNT_WORDS.get(len(seen), str(len(seen)))
    return (
        f"This describes {count} workloads — {_serial(seen)}. Price them "
        "separately, or tell us which to cost first."
    )

#: What each shape's architecture actually needs, in words. Used only for
#: the recognised_unpriced copy: the engine can describe the shape it
#: recognised without pretending to price it, which is the whole point of
#: the state existing separately from unknown.
ARCHETYPE_REQUIREMENTS: dict[str, str] = {
    "static_site": "Object storage holding the files, a CDN in front of it, "
                   "and DNS. No application server, no database, and no VPC "
                   "— so none of the per-hour compute or NAT costs this "
                   "engine currently models apply.",
    "batch_etl": "Object storage for the raw and processed data, a scheduled "
                 "compute runner that exists only while a run is in flight, "
                 "an orchestrator to sequence the steps, and a query layer "
                 "over the results. Billed by run, not by the month.",
    "event_driven": "An ingestion endpoint, a durable queue that holds each "
                    "event until it is confirmed processed, a compute "
                    "consumer that scales with queue depth, and a datastore. "
                    "The queue — not the database — is what stops an event "
                    "being lost.",
    "ml_inference": "A model-serving endpoint on accelerated or "
                    "inference-optimised instances, autoscaled against "
                    "prediction rate, plus storage for the model artefact. "
                    "Sized from predictions/sec and model size, neither of "
                    "which this engine currently measures.",
    "realtime": "A connection-oriented gateway holding persistent sockets, a "
                "low-latency datastore for messages, a search index for "
                "history, and presence/fan-out state. Sized from concurrent "
                "connections, not requests per second.",
    "migration": "One instance per source machine, sized from each one's "
                 "existing vCPU, RAM and disk, with block storage attached "
                 "and the original operating systems preserved. Sized from "
                 "an inventory of what you already run, not from a traffic "
                 "estimate.",
}

#: Human-readable coverage, shown whenever pricing is withheld so the
#: reader can tell whether they described something adjacent.
ARCHETYPE_DESCRIPTIONS: dict[str, str] = {
    "web_app": "A request-serving application with a database behind it — "
               "portals, records systems, marketplaces, internal tools.",
    "static_site": "Files served to visitors, with no application server "
                   "and no database — marketing and brochure sites.",
    "batch_etl": "Scheduled work that processes data on a timetable and is "
                 "idle in between — nightly loads, report generation.",
    "event_driven": "Reacting to external events rather than direct user "
                    "requests — webhooks, queues, uploads.",
    "ml_inference": "Serving predictions from a trained model.",
    "realtime": "Persistent connections rather than discrete requests — "
                "chat, live feeds, presence.",
    "migration": "Moving existing servers or virtual machines to the cloud "
                 "as they are, before redesigning them.",
}

#: Evidence phrases per archetype, deliberately multi-word and specific.
#: A bare "database" or "model" is exactly the false-positive risk
#: earlier sessions kept finding one phrase at a time; this table starts
#: from that lesson rather than relearning it.
_SIGNALS: dict[str, tuple[str, ...]] = {
    "web_app": (
        "web app", "web application", "portal", "internal tool",
        "admin panel", "marketplace", "e-commerce", "ecommerce",
        "checkout", "storefront", "booking system", "appointments",
        "records system", "records online", "records and lab reports",
        "lending platform", "track equipment", "page views",
        "log in", "customer accounts", "saas", "crm",
        "billing system", "billing", "retail chain", "stock and billing",
    ),
    "static_site": (
        "no database", "no login", "marketing site", "brochure site",
        "landing page", "pages and images", "static site", "just pages",
        "portfolio site", "no backend",
    ),
    "batch_etl": (
        "every night", "overnight", "nightly", "batch job",
        "scheduled job", "rerun in the morning", "next-day report",
        "next-day reports", "nobody uses it during the day",
        "runs once a day", "runs once a night",
    ),
    "event_driven": (
        "webhook", "webhooks", "event-driven", "message queue",
        "cannot drop a single", "pub/sub", "events a day",
        "events per day", "in unpredictable bursts",
    ),
    "ml_inference": (
        "trained model", "scores loan applications", "machine learning model",
        "ml model", "inference endpoint", "predictions a second",
        "predictions per second", "scoring model", "model that scores",
    ),
    "realtime": (
        "in-app chat", "real-time", "realtime", "live chat",
        "must arrive instantly", "arrive instantly", "websocket",
        "live feed", "instant messaging", "chat application",
    ),
    "migration": (
        "virtual machines", "server room", "lift and shift", "lift-and-shift",
        "move them to the cloud", "move to the cloud", "on-premises",
        "on-prem", "our own data center", "our own datacenter",
        "before modernising", "before modernizing",
    ),
}

#: What a RECOGNISED shape still needs before it can be priced -- the
#: sizing driver for that archetype, phrased as questions.
#:
#: Distinct from CLARIFYING_QUESTIONS below, which asks "what shape is
#: this". These ask "we know the shape, what size is it", and they exist
#: because a refusal that names a shape and then stops is a dead end: the
#: reader is told what they described and given no way forward. Each list
#: is the archetype's sizing_driver stated as things only the user knows.
#:
#: Deliberately NOT asked for web_app -- it is priced, so its sizing
#: questions are already answered by the plan's own assumed_fields.
PRICING_QUESTIONS: dict[str, tuple[str, ...]] = {
    "static_site": (
        "How many page views a month, and from which countries?",
        "What is the total size of the site's files and images?",
        "Is there a custom domain that needs a certificate?",
    ),
    "batch_etl": (
        "How often does a run start, and how long does one run take?",
        "How much data does a single run read and write?",
        "If a run is interrupted, can it safely be restarted?",
    ),
    "event_driven": (
        "How many events arrive on an average day, and how many in the "
        "biggest burst?",
        "How large is one event, and how long must it be retained?",
        "Must events be processed in the order they arrived?",
    ),
    "ml_inference": (
        "How many predictions per second at peak, and how many at night?",
        "How large is the model, and does it need a GPU?",
        "What response time does a prediction have to meet?",
    ),
    "realtime": (
        "How many connections are open at the same time at peak?",
        "How many messages does one connection send per minute?",
        "How far back must message history stay searchable?",
    ),
    "migration": (
        "How many machines are you moving?",
        "For each one: how many vCPUs, how much RAM, and how much disk?",
        "Which of them run Windows or software licensed to x86?",
    ),
}

#: What tells these shapes apart, offered whenever pricing is withheld.
#: Generic rather than per-archetype: unknown has by definition not
#: narrowed anything down, so the questions must cover all of them.
CLARIFYING_QUESTIONS = (
    "Does it run continuously and answer live requests, or on a schedule?",
    "Is there a login and a database, or is it files served to visitors?",
    "Are you reacting to external events (webhooks, uploads, messages) "
    "rather than to direct user requests?",
    "Is it serving predictions from a model, rather than storing and "
    "returning records?",
    "Do you have existing servers or virtual machines to move as-is, "
    "rather than something new to build?",
)

#: Canonical bridge from legacy `workload_type` enum values (used by the
#: structured `/recommend` form) to the unified archetype system used by
#: `plan.py` and `/describe`. Keeps one source of truth for classification.
WORKLOAD_TYPE_TO_ARCHETYPE: dict[str, str] = {
    "web": "web_app",
    "api": "web_app",
    "batch": "batch_etl",
    "ml": "ml_inference",
    "iot": "event_driven",
    "realtime": "realtime",
    "storage": "static_site",
    "migration": "migration",
}


def archetype_from_workload_type(workload_type: str | None) -> str:
    """Map a legacy workload_type string to its canonical archetype name."""
    if not workload_type:
        return UNKNOWN
    return WORKLOAD_TYPE_TO_ARCHETYPE.get(workload_type.strip().lower(), UNKNOWN)


def classify(description: str) -> tuple[str, str]:
    """The archetype with the strongest textual evidence, or UNKNOWN.

    Returns (archetype, evidence). Deliberately takes only the raw
    description: classification must not be able to lean on how much
    extraction happened to find, because "extraction found things"
    is evidence about the prompt's specificity, not about its shape.

    No match wins by default and no tie is broken. Both resolve to
    UNKNOWN, and UNKNOWN withholds pricing upstream.
    """
    text = description.lower()
    hits = {
        name: [p for p in phrases if p in text]
        for name, phrases in _SIGNALS.items()
    }
    ranked = sorted(hits.items(), key=lambda kv: len(kv[1]), reverse=True)

    best_name, best_hits = ranked[0]
    if not best_hits:
        return UNKNOWN, "no archetype phrase matched the description"

    runner_up_name, runner_up_hits = ranked[1]
    if len(runner_up_hits) == len(best_hits):
        return UNKNOWN, (
            f"ambiguous: {best_name} and {runner_up_name} matched equally "
            f"({best_hits[0]!r} vs {runner_up_hits[0]!r})"
        )

    return best_name, (
        f"matched {len(best_hits)} phrase(s), first {best_hits[0]!r}"
    )


def is_priceable(archetype: str) -> bool:
    """Whether a real service graph exists for this shape. Separate from
    classification on purpose: knowing what a workload IS and knowing how
    to build it are different claims, and conflating them is how an
    unimplemented shape gets priced as the one shape that is."""
    return archetype in IMPLEMENTED_ARCHETYPES


def state_for(archetype: str) -> str:
    """Which of the three states this classification lands in."""
    if archetype == UNKNOWN:
        return STATE_UNKNOWN
    return PRICED if is_priceable(archetype) else RECOGNISED_UNPRICED


def requirements_for(archetype: str) -> str:
    """What this shape's architecture needs, in words. Empty for shapes
    that are already priced -- there the components speak for themselves."""
    return ARCHETYPE_REQUIREMENTS.get(archetype, "")


def pricing_questions_for(archetype: str) -> list[str]:
    """What would have to be answered before this shape could be priced.

    Empty for a priced archetype (its gaps are ordinary assumed_fields)
    and for UNKNOWN (which has not narrowed anything down, and gets the
    generic CLARIFYING_QUESTIONS instead)."""
    if is_priceable(archetype):
        return []
    return list(PRICING_QUESTIONS.get(archetype, ()))


def coverage() -> list[dict[str, str]]:
    """Archetypes this engine can price, and those it can only name."""
    return [
        {
            "archetype": name,
            "description": ARCHETYPE_DESCRIPTIONS[name],
            "status": "priced" if is_priceable(name) else "recognised, not yet priced",
        }
        for name in ARCHETYPES
    ]


def coverage_summary() -> dict[str, int]:
    """Two numbers, reported rather than one: how many shapes the engine
    can NAME, and how many it can PRICE. A single "coverage" figure would
    hide which of the two it referred to, and they are very different
    claims about what the product does."""
    return {
        "shapes_recognised": len(ARCHETYPES),
        "shapes_priced": len(IMPLEMENTED_ARCHETYPES),
    }
