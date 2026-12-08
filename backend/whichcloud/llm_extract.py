"""Extraction, by language model. Raw prompt in, Constraints out.

Why this replaced the phrase tables: they refused 85% of real phrasings
(tests/probes/classifier_accuracy.md). Twenty prompts written to defeat
them produced twenty different near-misses with almost no overlap -- the
tail is unbounded, not long, and reading open-ended English is what a
language model is actually for.

What this module is NOT allowed to do is the whole design:

  * It returns CONSTRAINTS ONLY. Never a regulation name, never a price,
    never a service or component. Compliance stays a (country, sector)
    table lookup and pricing stays a catalog lookup, because those are
    checkable facts and a model that invents one is the failure mode this
    project exists to avoid -- citing HIPAA at an Indian hospital is
    exactly the error the compliance table was built to make impossible.
  * It does not touch the decision layer. Constraints in, components out
    stays 100% deterministic, and is separately asserted.

Determinism is preserved rather than abandoned, by splitting the claim:

    decision + pricing : fully deterministic, asserted at 100 iterations
    extraction         : reproducible via cache, agreement rate measured

The cache is keyed on sha256(prompt|model|schema) and the first answer
wins, so a user who re-reads their own plan sees the plan they saw.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from whichcloud import quantity_audit
from whichcloud.archetype import ARCHETYPES, COMPOSITE, UNKNOWN
from whichcloud.architecture.readers import candidates, is_exhausted
from whichcloud.constraints import (
    stated_storage_gb,
    stated_size_is_retained_total,
    foreign_budget_note,
    REQUIRED,
    Constraints,
)
from whichcloud.constraints import extract as phrase_extract
from whichcloud.pricing import store

#: Bumped whenever the prompt or schema below changes meaning, so a cached
#: answer produced under different rules is never served as a current one.
#: v2: `archetype` (one value) became `archetypes` (a list), so a prompt
#: describing two workloads can say so. Bumped rather than reused --
#: a v1 row cannot be read as v2, and serving one silently would answer
#: a multi-shape prompt with whichever half v1 happened to pick.
#: v7: the shape-specific sizing drivers -- model_size_gb,
#: peak_concurrent_connections, searchable_history.
#: v6: `interruptible` -- the gate on Spot, which must be stated.
#: v5: active_hours_per_day. Its absence was producing ZEROES -- asked
#: for a per-day figure on a business-hours workload the model had no
#: way to say 'eight hours' worth' and returned 0, discarding a rate it
#: had read correctly.
#: v4: requests_per_day gained explicit time-basis normalisation and a
#: `requests_basis` quote; a v3 row was read under rules that dropped
#: 'predictions a second' and per-clinic multipliers entirely.
#: v3: the source-estate fields (source_vm_count, source_os, the vCPU/RAM/
#: disk totals, cpu_architecture). A v2 row has none of them, so a cached
#: migration would come back with a zero machine count -- which the
#: quantity audit would correctly refuse to price, but refusing a prompt
#: we can now read properly is a worse answer than re-reading it.
SCHEMA_VERSION = "constraints-v7"

#: THE PINNED PRIMARY. One provider and one model, named, because
#: different models return different Constraints from the same prompt --
#: so "98.5% field agreement" is a statement about THIS pair, and a plan
#: read by anything else is not strictly comparable to it. Failover still
#: happens (a demo with no reachable model is worse than one read by a
#: second choice), but it is marked rather than silent.
PRIMARY_PROVIDER = "groq"
PRIMARY_MODEL = "openai/gpt-oss-120b"

#: Per-provider model names. Gemini's `gemini-2.5-flash` -- what the older
#: architecture reader still names -- is no longer served to new keys and
#: 404s, hence `-latest`.
_MODELS: dict[str, str] = {
    "groq": PRIMARY_MODEL,
    "gemini": "gemini-flash-latest",
    "anthropic": "claude-sonnet-4-5",
}

#: Part of the cache key, so a change of primary produces new extractions
#: rather than silently serving ones made by a different model.
_MODEL = PRIMARY_MODEL

#: The minimum-evidence bar, as confidence BANDS rather than a flat
#: two-span requirement.
#:
#: The flat rule measured the wrong thing. It rejected eight correct
#: classifications that came back at 0.90 confidence, purely because the
#: model quoted one long span ("Consultants need to log candidates,
#: attach CVs, and track where each one is in the process") instead of
#: fragmenting it into two short ones. Worse, span COUNT is not stable
#: between calls on identical input -- the same prompt returned 1 span
#: then 2 -- so it was injecting variance rather than filtering it.
#:
#: What the bar is actually for is stopping a guess: one incidental
#: keyword, unopposed, must not classify. Confidence is the stable
#: signal for that, and span count only earns a vote in the middle band
#: where confidence alone is not decisive.
HIGH_CONFIDENCE = 0.85       # one substantive span is enough
MIN_ARCHETYPE_CONFIDENCE = 0.60  # below this, nothing classifies
MID_BAND_MIN_SPANS = 2       # between the two, corroboration is required

#: A span has to describe behaviour, not just contain a noun. "Postgres"
#: is a keyword; "drivers log what they picked up and dropped off" is a
#: workload. Four words is a coarse proxy for that difference, and coarse
#: is appropriate -- the alternative is another table of what counts.
MIN_SUBSTANTIVE_SPAN_WORDS = 4


def _substantive(span: str) -> bool:
    return len(span.split()) >= MIN_SUBSTANTIVE_SPAN_WORDS


def passes_evidence_bar(confidence: float, spans: list[str]) -> tuple[bool, str]:
    """Whether this classification has earned the right to be believed.

    Returns (ok, why) so the reason survives into the output -- a refusal
    that cannot say what it wanted is not much better than a guess.
    """
    substantive = [s for s in spans if _substantive(s)]
    if confidence >= HIGH_CONFIDENCE:
        if substantive:
            return True, f"confidence {confidence:.2f} with a substantive span"
        return False, (
            f"confidence {confidence:.2f} but no span describing the workload "
            "-- a high score resting on an incidental keyword is still a guess"
        )
    if confidence >= MIN_ARCHETYPE_CONFIDENCE:
        if len(spans) >= MID_BAND_MIN_SPANS:
            return True, f"confidence {confidence:.2f} corroborated by {len(spans)} spans"
        return False, (
            f"confidence {confidence:.2f} is mid-band and only {len(spans)} "
            "span(s) support it"
        )
    return False, f"confidence {confidence:.2f} is below {MIN_ARCHETYPE_CONFIDENCE}"


class ExtractionError(RuntimeError):
    """No model could read the description."""


# ── the wire schema ──────────────────────────────────────────────────
# Deliberately a mirror of Constraints, not a superset. Every field the
# model may return is one the decision layer already knows how to
# consume; there is nowhere for it to put a service name even if it
# wanted to.

Source = Literal["stated", "assumed"]


#: Cap on returned evidence. Spans are evidence, not transcript: two
#: short quotes prove a classification as well as five long ones, and
#: the difference is output tokens against a daily cap.
MAX_SPANS = 2
MAX_SPAN_WORDS = 12


class Field_(BaseModel):
    # No docstring: pydantic emits it as a schema "description", and this
    # one is for readers of the code, not the model.
    value: str = Field(description="digits for numbers, true/false for booleans")
    source: Source = Field(description="stated if the text says it, else assumed")
    span: str = Field(default="", description="quote it came from, <=12 words, '' if assumed")


def _unstated(value: str = "0") -> "Field_":
    """The default for a field nobody was asked about.

    The migration fields below carry one, unlike every field above them,
    and the difference is deliberate. Those describe an EXISTING estate,
    so on the six-in-seven prompts that are not a migration there is
    genuinely nothing to say -- and making them required meant a model
    that sensibly omitted them failed schema validation and discarded an
    otherwise perfect extraction. Failing soft to "unstated" is the same
    rule the coercion layer already follows for every other field.
    """
    return Field_(value=value, source="assumed", span="")


class ArchetypeCall(BaseModel):
    name: str = Field(description=f"one of: {', '.join(ARCHETYPES)}")
    confidence: float = Field(description="0.0-1.0")
    spans: list[str] = Field(
        default_factory=list,
        description="<=2 quotes, <=12 words each, describing the workload",
    )


class Extraction(BaseModel):
    """The wire shape: a mirror of Constraints, never a superset.

    Per-field guidance lives HERE rather than in the prose instruction,
    because the JSON schema is sent to the provider either way and
    saying it twice was costing ~900 tokens a call against a 200k/day
    org cap. There is nowhere in this shape for the model to put a
    service name, a price or a regulation even if it wanted to.
    """

    country: Field_ = Field(description="ISO-2 from any place named, '' if none")
    sector: Field_ = Field(
        description="healthcare|fintech|ecommerce|education|internal_tools|public_web|other")
    availability: Field_ = Field(
        description="high|low. HIGH when the text names a business "
                    "consequence of being slow or down (lost revenue, "
                    "refunds, complaints, missed deadlines, safety), or "
                    "describes an existing system failing under load -- no "
                    "technical wording needed. 'busiest during business "
                    "hours' is traffic timing, NOT an uptime need")
    durability: Field_ = Field(
        description="high if loss is serious/regulated | ephemeral ONLY if text "
                    "says disposable | else normal. Downtime tolerance implies "
                    "NOTHING about data loss")
    users: Field_ = Field(description="people using it, 0 if unstated")
    requests_per_day: Field_ = Field(
        description=(
            "Work items per DAY. NORMALISE from whatever basis the text "
            "uses: /sec x86400, /min x1440, /hour x24, /week /7, "
            "/month /30, /year /365. "
            "COUNT AS A WORK ITEM: request, visit, visitor, session, "
            "pageview, transaction, order, booking, appointment, event, "
            "lookup, query, message, prediction, submission, application, "
            "webhook, API call, hit. "
            "MULTIPLY when the text gives a per-unit rate and a count: "
            "'40 stores at ~200 transactions each a day'->8000; "
            "'12 clinics, 150 appointments each per day'->1800. "
            "If the text says the work happens only part of the day "
            "('business hours', 'nightly'), multiply the rate by "
            "active_hours_per_day rather than by 24, and NEVER return 0 "
            "just because the day is partial: '50/sec in business hours' "
            "with active_hours_per_day=9 is 1620000, not 0. "
            "source MUST be 'stated' whenever the text gives ANY figure "
            "you normalised from, even after arithmetic — it is stated, "
            "not assumed. 0 and 'assumed' ONLY when no volume is given"
        ))
    #: What the figure above was read FROM. Required by the same rule that
    #: makes `span` required elsewhere: a normalised number is arithmetic
    #: on someone's words, and a reader who cannot see the words cannot
    #: check the arithmetic. "1,728,000/day" is unfalsifiable on its own;
    #: "20 predictions a second in business hours" can be argued with.
    requests_basis: Field_ = Field(
        default_factory=lambda: _unstated(""),
        description="the exact phrase the requests figure came from and "
                    "its unit, e.g. '30,000 visitors a month' or "
                    "'40 stores x 200 transactions/day'; '' if unstated")
    model_size_gb: Field_ = Field(
        default_factory=_unstated,
        description="GB of the trained model artefact being served; 0 if "
                    "unstated or not a model-serving workload")
    peak_concurrent_connections: Field_ = Field(
        default_factory=_unstated,
        description="sockets/sessions open AT THE SAME TIME at peak, for "
                    "chat, live feeds or presence. NOT users total and "
                    "NOT requests: '100,000 users' with no concurrency "
                    "figure is 0 here. 0 if unstated")
    searchable_history: Field_ = Field(
        default_factory=lambda: _unstated("false"),
        description="true if the text says past messages/events must be "
                    "searchable or queryable ('history must be "
                    "searchable'); false if unstated")
    interruptible: Field_ = Field(
        default_factory=lambda: _unstated("false"),
        description="true ONLY if the text says the work can be safely "
                    "restarted, re-run or resumed after a failure "
                    "('we can rerun it in the morning', 'a failed batch "
                    "just runs again'). false when unstated — do not "
                    "infer it from the work merely looking batch-like")
    #: The workload's duty cycle, as hours. Added because its ABSENCE was
    #: producing zeroes: asked for a per-day figure on a workload the text
    #: said runs only in business hours, the model had no way to say
    #: "eight hours' worth" and returned 0 instead -- silently discarding
    #: a rate it had read perfectly well. Measured: "50 predictions a
    #: second during business hours" -> requests_per_day 0.
    active_hours_per_day: Field_ = Field(
        default_factory=lambda: _unstated("24"),
        description="hours per DAY this workload is actually running or "
                    "serving. 24 when continuous or unstated. 'business "
                    "hours'/'office hours'->9, 'nightly batch that takes "
                    "2 hours'->2, 'weekday evenings'->4. Use it with "
                    "requests_per_day: a rate given per second/minute "
                    "applies only during these hours")
    peak_shape: Field_ = Field(description="flat|morning|evening|spiky")
    budget_monthly_usd: Field_ = Field(description="monthly USD, 0 if unstated")
    storage_gb: Field_ = Field(description="GB, 0 if unstated")
    egress_gb: Field_ = Field(description="GB/month, 0 if unstated")
    public_facing: Field_ = Field(
        description="used BY the public, not merely holding data ABOUT them")
    # "data must stay in <country>" is the actual trigger, and the
    # shorter wording that omitted it dropped the Pune hospital's lock --
    # measured, not guessed. Length here buys accuracy.
    country_lock: Field_ = Field(
        description="true if data must stay in a country, or a national "
                    "regulator is named; a city name alone is NOT")
    static_assets: Field_ = Field(
        description="none|light|heavy. heavy when serving video, large media "
                    "or file downloads is a core user activity")
    emails_per_month: Field_ = Field(
        description="transactional emails/notifications per month, 0 if none")
    async_processing: Field_ = Field(
        description="true if work happens after the response (grading, "
                    "notification fan-out, report generation)")
    content_storage_gb: Field_ = Field(
        description="GB of SHARED library/catalogue everyone reads; does not "
                    "scale with users; 0 if unstated")
    user_data_gb: Field_ = Field(
        description="GB ONE user accumulates (not the total); 0 if unstated")

    # ── the source estate, for a migration ───────────────────────────
    # Sized from an inventory of what already runs, never from traffic.
    # "40 virtual machines" used to have nowhere to go and was dropped.
    source_vm_count: Field_ = Field(
        default_factory=_unstated,
        description="how many EXISTING machines/servers/VMs are being "
                    "moved as-is. Count them however the text says it: "
                    "'40 virtual machines'->40, '12 servers'->12, 'two "
                    "racks of 20'->40. 0 ONLY if no count is given")
    source_os: Field_ = Field(
        default_factory=lambda: _unstated("unknown"),
        description="linux|windows|mixed|unknown for the machines being "
                    "moved. 'a mix of Windows and Linux'->mixed. Any "
                    "mention of Windows at all->windows or mixed, never "
                    "linux. unknown if not a migration or not said")
    source_vcpu_total: Field_ = Field(
        default_factory=_unstated,
        description="TOTAL vCPUs across all machines being moved (not per "
                    "machine); multiply if the text gives a per-machine "
                    "figure and a count; 0 if unstated")
    source_ram_gb_total: Field_ = Field(
        default_factory=_unstated,
        description="TOTAL RAM in GB across all machines being moved; 0 "
                    "if unstated")
    source_disk_gb_total: Field_ = Field(
        default_factory=_unstated,
        description="TOTAL attached disk in GB across all machines being "
                    "moved; 0 if unstated")
    cpu_architecture: Field_ = Field(
        default_factory=lambda: _unstated("unknown"),
        description="x86_required|arm_ok|unknown. x86_required whenever "
                    "Windows is involved, or the text names commercial "
                    "software licensed per-core or x86-only (SQL Server, "
                    ".NET Framework, SAP, Oracle DB), or says legacy/"
                    "as-is/lift-and-shift of existing binaries. arm_ok "
                    "ONLY if the text positively says ARM/Graviton is "
                    "fine or it is new code in a portable runtime. "
                    "unknown when nothing indicates either way — do NOT "
                    "guess arm_ok")
    #: A LIST, not one value. A prompt describing a web app AND a nightly
    #: batch job is two workloads, and a single-valued field forces the
    #: model to discard one of them -- which is how "0/4 multi-shape
    #: prompts refused" happened. See _to_constraints for what a
    #: multi-entry answer becomes.
    archetypes: list[ArchetypeCall] = Field(
        default_factory=list,
        description="shapes described, strongest first; two only for two "
                    "separate workloads; empty if undeterminable",
    )


#: Everything the field descriptions cannot carry: the role, the
#: archetype definitions (which belong to no single field), and the two
#: judgement calls the model gets wrong without being told. Deliberately
#: short -- per-field guidance is in the schema, sent once.
_INSTRUCTION = """Extract constraints from a workload description. Return only
what the text supports. Do not name services, regulations or prices.

Shapes:
web_app request-serving app with a database | static_site files only, no app
server or database | batch_etl scheduled, idle between runs | event_driven
ingests and processes a STREAM of events or telemetry as it arrives --
streaming ingest, continuous event processing, sensor/IoT or clickstream data,
a metrics or logs pipeline -- rather than serving user requests |
ml_inference serves model predictions | realtime persistent connections
(chat, live feeds) | migration moving EXISTING servers/VMs as-is

Return every shape the text actually describes. Two entries only when it
describes two separate workloads (e.g. a web app AND a nightly batch job) --
not for one workload with several features. Return none when the text does not
say enough to tell the shapes apart: "we need to move to the cloud" without
saying what is being moved is undeterminable, not migration.

Description:
"""


# ── result ───────────────────────────────────────────────────────────


@dataclass
class ExtractionMeta:
    """How the Constraints were obtained, so the output can say so."""

    reader: str = ""
    model: str = ""
    #: True when the phrase-table fallback produced this, because no model
    #: could be reached or none returned a valid response.
    degraded: bool = False
    degraded_reason: str = ""
    cached: bool = False
    archetype: str = UNKNOWN
    archetype_confidence: float = 0.0
    archetype_spans: list[str] = field(default_factory=list)
    #: Why the classification was believed or refused, in words.
    evidence_verdict: str = ""
    #: Every shape that cleared the bar, strongest first. Length > 1 is
    #: what makes `archetype` COMPOSITE.
    archetype_candidates: list[dict] = field(default_factory=list)
    #: The known shape the model rated highest, whether or not it cleared
    #: the bar. Never used to price -- only to say "it reads most like X"
    #: and offer X first when the reader is asked to choose.
    archetype_guess: str = ""
    composite_of: list[str] = field(default_factory=list)
    #: True when a provider OTHER than the pinned primary answered.
    #: Different models produce different Constraints, so a plan read by
    #: a failover provider is not strictly comparable to one read by the
    #: primary -- and the agreement figures quoted in the report are
    #: primary-to-primary. Surfaced for the same reason DEGRADED is.
    failover: bool = False
    failover_note: str = ""
    #: field name -> the input substring it was read from.
    spans: dict[str, str] = field(default_factory=dict)


def cache_key(description: str) -> str:
    parts = "|".join([description.strip(), _MODEL, SCHEMA_VERSION])
    return hashlib.sha256(parts.encode()).hexdigest()


# ── coercion ─────────────────────────────────────────────────────────
# The model returns strings; Constraints wants typed values. Every
# conversion here fails soft to the field's default rather than raising:
# one unparseable field must not discard an otherwise good extraction.


def _as_int(raw: str) -> int:
    try:
        return int(float(str(raw).replace(",", "").strip() or 0))
    except (TypeError, ValueError):
        return 0


def _as_float(raw: str) -> float:
    try:
        return float(str(raw).replace(",", "").replace("$", "").strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def _as_bool(raw: str) -> bool:
    return str(raw).strip().lower() in ("true", "yes", "1")


_ENUMS: dict[str, tuple[str, ...]] = {
    "sector": ("healthcare", "fintech", "ecommerce", "education",
               "internal_tools", "public_web", "other"),
    "availability": ("low", "high"),
    "durability": ("normal", "high", "ephemeral"),
    "peak_shape": ("flat", "morning", "evening", "spiky"),
    "static_assets": ("none", "light", "heavy"),
    "source_os": ("linux", "windows", "mixed", "unknown"),
    "cpu_architecture": ("x86_required", "arm_ok", "unknown"),
}

#: Fields outside REQUIRED that the model still returns. Coerced and set
#: like any other, but never added to `stated` -- they select components
#: rather than sizing anything, so they have no assumed/stated accounting
#: of their own and must not appear in assumed_fields().
_NON_REQUIRED_FIELDS = (
    "country_lock", "static_assets", "emails_per_month", "async_processing",
    "content_storage_gb", "user_data_gb",
    "source_vm_count", "source_os", "source_vcpu_total",
    "source_ram_gb_total", "source_disk_gb_total", "cpu_architecture",
    "requests_basis", "active_hours_per_day", "interruptible",
    "model_size_gb", "peak_concurrent_connections", "searchable_history",
)

#: Operating systems that put x86 beyond argument. Not a phrase table --
#: a value table over an already-extracted enum, which can only ever
#: TIGHTEN a constraint (never loosen one) and therefore cannot invent a
#: capability the workload does not have.
_X86_FORCING_OS = frozenset({"windows", "mixed"})


def _correct_requests_provenance(c: Constraints) -> None:
    """A figure quoted from the text is STATED, whatever the model filed it as.

    Measured before this: "roughly 2,000 transactions an hour", "about
    30,000 visitors a month" and "3.65 million claims submissions a year"
    were all normalised to the right number and then recorded as
    `assumed`. That is not a cosmetic mislabel. `assumed` drives
    assumed_fields(), the confidence map and the "what did we guess"
    panel, so the interface asked the user to confirm a figure they had
    just given it -- and, worse, presented their own number back as the
    engine's guess.

    The model is asked to get this right and is not trusted to: a quoted
    basis is objective evidence that the figure came from the text, so
    the basis decides. Only ever promotes assumed -> stated; nothing here
    can invent a value or claim provenance for a figure nobody gave.
    """
    if c.requests_basis and c.requests_per_day > 0:
        c.stated.add("requests_per_day")
        c.evidence.setdefault("requests_per_day", c.requests_basis)


def _force_x86_where_required(c: Constraints) -> None:
    """ARM is ruled out by facts, not by the model's opinion of them.

    The model is asked for `cpu_architecture`, but it is not trusted to
    hold the line: it returned arm_ok for a Windows estate often enough
    that the previous engine recommended Graviton for a lift-and-shift of
    legacy Windows Server images -- infrastructure that would not have
    run at all, which is worse than an infrastructure that costs the
    wrong amount.

    So the OS decides, and the model's answer is only allowed to survive
    where the OS does not contradict it. This can only ever move a
    workload TOWARDS x86, never away from it.
    """
    if c.source_os in _X86_FORCING_OS:
        c.cpu_architecture = "x86_required"
        c.forced_x86_reason = (
            f"the machines being moved run {c.source_os} — Windows images "
            "do not run on ARM, so Graviton is not an option here however "
            "much cheaper it is"
        )


def _to_constraints(payload: Extraction) -> tuple[Constraints, ExtractionMeta]:
    """The wire shape, validated into the object the decision layer takes.

    Validation is OURS, not the model's: structured output guarantees the
    shape, this guarantees the values. A hallucinated sector fails here
    and falls back to its default rather than reaching the engine.
    """
    c = Constraints()
    meta = ExtractionMeta()

    for name in REQUIRED + _NON_REQUIRED_FIELDS:
        entry: Field_ = getattr(payload, name)
        raw = entry.value

        if name in _ENUMS:
            value = str(raw).strip().lower()
            if value not in _ENUMS[name]:
                continue  # keep the dataclass default, and leave it 'assumed'
        elif name in ("users", "requests_per_day", "emails_per_month",
                      "source_vm_count", "source_vcpu_total",
                      "peak_concurrent_connections"):
            value = _as_int(raw)
        elif name in ("budget_monthly_usd", "storage_gb", "egress_gb",
                      "content_storage_gb", "user_data_gb",
                      "source_ram_gb_total", "source_disk_gb_total",
                      "active_hours_per_day", "model_size_gb"):
            value = _as_float(raw)
        elif name in ("public_facing", "country_lock", "async_processing",
                      "interruptible", "searchable_history"):
            value = _as_bool(raw)
        elif name == "requests_basis":
            value = str(raw).strip()
        else:  # country
            value = str(raw).strip().upper()[:2]

        setattr(c, name, value)
        if entry.source == "stated":
            c.stated.add(name)
            c.evidence[name] = entry.span or "(stated, no span given)"
            if entry.span:
                meta.spans[name] = entry.span

    # These are not REQUIRED fields -- they have no stated/assumed
    # accounting of their own -- so drop them back out of the stated set.
    # `source_*` and `cpu_architecture` keep theirs: a migration IS sized
    # from them, so "was this told to us or guessed" is exactly as
    # load-bearing there as it is for requests_per_day.
    _KEEPS_PROVENANCE = frozenset({
        "source_vm_count", "source_os", "source_vcpu_total",
        "source_ram_gb_total", "source_disk_gb_total", "cpu_architecture",
    })
    for name in _NON_REQUIRED_FIELDS:
        if name not in _KEEPS_PROVENANCE:
            c.stated.discard(name)

    # ZERO HOURS MEANS UNSTATED, NOT "NEVER RUNS". The model returns 0
    # for a field it has nothing to say about, and 0 active hours read
    # literally would bill a workload for one percent of a month -- an
    # under-bill, which is no more honest than an over-bill. 24 is the
    # honest default: something nobody described the schedule of runs all
    # the time until told otherwise.
    if c.active_hours_per_day <= 0:
        c.active_hours_per_day = 24.0

    # Facts override the model's reading of them. Both of these can
    # only ever tighten a constraint or strengthen a provenance claim;
    # neither can invent a value.
    _correct_requests_provenance(c)
    _force_x86_where_required(c)

    # Every shape that clears the bar, strongest first. One is an
    # ordinary classification; two or more is a composite -- a prompt
    # describing two workloads, which a single-valued field could only
    # ever answer by discarding one of them.
    passing: list[tuple[str, float, list[str]]] = []
    verdicts: list[str] = []
    for call in payload.archetypes:
        name = (call.name or "").strip().lower()
        spans = [s for s in dict.fromkeys(call.spans) if s.strip()][:MAX_SPANS]
        confidence = float(call.confidence or 0.0)
        if name not in ARCHETYPES:
            verdicts.append(f"{name!r} is not an archetype this engine knows")
            continue
        ok, why = passes_evidence_bar(confidence, spans)
        verdicts.append(f"{name}: {why}")
        if ok:
            passing.append((name, confidence, spans))

    passing.sort(key=lambda t: t[1], reverse=True)
    known = sorted(
        ((float(c.confidence or 0.0), (c.name or "").strip().lower()) for c in payload.archetypes
         if (c.name or "").strip().lower() in ARCHETYPES),
        reverse=True,
    )
    meta.archetype_guess = known[0][1] if known else ""
    meta.archetype_candidates = [
        {"name": n, "confidence": c, "spans": s} for n, c, s in passing
    ]

    if not passing:
        meta.archetype = UNKNOWN
        meta.archetype_confidence = max(
            (float(c.confidence or 0.0) for c in payload.archetypes), default=0.0
        )
        meta.archetype_spans = []
    elif len(passing) == 1:
        name, confidence, spans = passing[0]
        meta.archetype = name
        meta.archetype_confidence = confidence
        meta.archetype_spans = spans
    else:
        meta.archetype = COMPOSITE
        meta.composite_of = [n for n, _c, _s in passing]
        meta.archetype_confidence = passing[0][1]
        meta.archetype_spans = passing[0][2]

    meta.evidence_verdict = "; ".join(verdicts) or "no archetype returned"

    return c, meta


# ── the call ─────────────────────────────────────────────────────────


def _gemini(description: str, key: str) -> Extraction:
    from google import genai

    client = genai.Client(api_key=key)
    result = client.models.generate_content(
        model=_MODELS["gemini"],
        contents=_INSTRUCTION + description,
        config={
            "response_mime_type": "application/json",
            "response_schema": Extraction,
            # Sampling is the difference between a tool and a slot machine.
            "temperature": 0.0,
        },
    )
    return Extraction.model_validate_json(result.text)


def _anthropic(description: str, key: str) -> Extraction:
    import anthropic

    client = anthropic.Anthropic(api_key=key)
    schema = _lean_schema()
    message = client.messages.create(
        model=_MODELS["anthropic"],
        max_tokens=2048,
        temperature=0,
        tools=[{
            "name": "return_constraints",
            "description": "Return the extracted constraints.",
            "input_schema": schema,
        }],
        tool_choice={"type": "tool", "name": "return_constraints"},
        messages=[{"role": "user", "content": _INSTRUCTION + description}],
    )
    for block in message.content:
        if block.type == "tool_use":
            return Extraction.model_validate(block.input)
    raise ExtractionError("anthropic returned no tool_use block")


#: Groq serves an OpenAI-compatible API, so one function covers it. Kept
#: in the chain because it is the only free tier here with quota left --
#: the Gemini keys are exhausted and the Anthropic ones are out of
#: credit, and an extractor with no reachable model is an extractor that
#: silently degrades to the phrase tables it was built to replace.
def _lean_schema() -> dict:
    """The JSON schema with pydantic's boilerplate removed.

    `title` is emitted for every field and every model and carries no
    information the description does not -- it was ~350 characters of
    pure cost per call against a 200,000 token/day org cap.
    """
    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node

    return strip(Extraction.model_json_schema())


#: Last observed prompt-token count, for the token budget report. Set on
#: every real call; None until one happens.
LAST_PROMPT_TOKENS: int | None = None


def _groq(description: str, key: str) -> Extraction:
    from openai import OpenAI

    global LAST_PROMPT_TOKENS
    client = OpenAI(api_key=key, base_url="https://api.groq.com/openai/v1")
    completion = client.chat.completions.create(
        model=_MODELS["groq"],
        temperature=0,
        # gpt-oss is a reasoning model, and reasoning was the single
        # largest cost per call: 1302 of 1532 completion tokens at the
        # default effort. Extraction is a reading task with a fixed
        # schema, not a problem that needs working through -- measured
        # identical classifications at "low" for 2/3 of the tokens.
        reasoning_effort="low",
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "extraction",
                "schema": _lean_schema(),
                "strict": False,
            },
        },
        messages=[{"role": "user", "content": _INSTRUCTION + description}],
    )
    if completion.usage:
        LAST_PROMPT_TOKENS = completion.usage.total_tokens
    return Extraction.model_validate_json(completion.choices[0].message.content)


_READERS = {"gemini": _gemini, "groq": _groq, "anthropic": _anthropic}


def _call_with_failover(description: str) -> tuple[Extraction, str]:
    """Try every configured key until one answers.

    WHICHCLOUD_EXTRACT_PROVIDER moves one provider to the front. Worth
    having because the chain's default order is by cost, not by
    availability: when the free Gemini keys are quota-exhausted every
    call still pays ~25s discovering that before reaching a key that
    works, which turns a 125-call measurement into an hour of timeouts.
    """
    preferred = os.getenv("WHICHCLOUD_EXTRACT_PROVIDER") or PRIMARY_PROVIDER
    chain = [c for c in candidates(preferred) if c.provider in _READERS]
    if not chain:
        raise ExtractionError("no model credentials configured")

    failures: list[tuple[str, Exception]] = []
    for candidate in chain:
        try:
            return _READERS[candidate.provider](description, candidate.key), candidate.label
        except Exception as exc:  # noqa: BLE001 -- any failure tries the next key
            failures.append((candidate.label, exc))

    if failures and all(is_exhausted(exc) for _, exc in failures):
        raise ExtractionError(
            "every configured model is out of capacity: "
            + ", ".join(label for label, _ in failures)
        )
    label, exc = failures[0]
    raise ExtractionError(f"{label}: {str(exc)[:200]}") from exc


class NotInCacheError(RuntimeError):
    """Offline mode, and this prompt has never been extracted."""



def _apply_stated_sizes(description: str, constraints) -> None:
    """A size the description states outright is not the model's to invent.

    The model is asked for storage and is free to answer with a guess it
    marks `assumed`. For "We keep about 2 TB of history" it answered 75,000
    GB -- object storage $1,875, backup tracking it to 15,000 GB / $825, and
    the two together 97% of a $2,783 estimate against the $600 budget the
    same sentence states. It scales, too: 3 TB came back as 112,500 GB.

    Applied at every return path, including the cached one and for the same
    reason the quantity audit is: a row written before this existed would
    otherwise serve the invented figure forever, and re-deriving it from the
    description is pure, so it can only tighten the answer.
    """
    stated = stated_storage_gb(description)
    if not stated:
        return
    constraints.storage_gb = stated
    constraints.stated.add("storage_gb")
    constraints.evidence["storage_gb"] = (
        f"stated in the description ({stated:,.0f} GB)"
    )
    # Derived splits must not survive alongside a stated total, or
    # _default_storage_gb adds invented content/user data on top of the real
    # figure.
    constraints.content_storage_gb = 0.0
    constraints.user_data_gb = 0.0
    constraints.storage_is_retained_total = stated_size_is_retained_total(description)


def _drop_foreign_budget(description: str, constraints) -> None:
    """A budget in another currency is not the model's to convert.

    The field is handed to the model documented as "monthly USD, 0 if
    unstated". Asked to read "Budget is about Rs 45,000 a month" into it, it
    sometimes answers 0 and sometimes answers 600 -- roughly 45,000 rupees
    at a rate it was never given and this tool has no source for. The second
    is the dangerous one: an invented figure, indistinguishable from a
    stated one, deciding `within_budget` on all three tiers. Guarding on
    "the model returned nothing" would miss exactly that case, so the figure
    goes whatever came back.

    Dropping it silently is its own bug, though -- the person stated the one
    number they most wanted the estimate checked against. So the budget is
    cleared and a question takes its place.

    Applied at every return path, the cached one included, for the same
    reason `_apply_stated_sizes` is: rows are keyed by description, so a row
    written before this existed would serve the converted figure forever to
    exactly the people who had already asked.
    """
    note = foreign_budget_note(description)
    if not note:
        return
    constraints.budget_monthly_usd = 0.0
    constraints.stated.discard("budget_monthly_usd")
    constraints.evidence.pop("budget_monthly_usd", None)
    constraints.currency_note = note


#: One reading per description, however many requests want it at once.
#:
#: /terraform opens two effects on mount -- api.describe for the diagram and
#: api.describeInspectTf for the files -- against the same description. They
#: fire together, so both missed the cache (nothing is written until the
#: first one finishes), both called a model, and on a backend running
#: WEB_CONCURRENCY=1 the second queued behind the first: roughly 10s became
#: roughly 20s, and one free-tier quota charge became two. The honest "this
#: can take up to 20s" copy that shipped for it described the symptom.
#:
#: The leader extracts; everyone else waits on its Event and then reads the
#: payload it left behind. Waiters parse that JSON into their OWN Constraints
#: rather than sharing the leader's object, because Constraints is mutable
#: and _audit_on_the_way_out writes to it.
_READING_GUARD = threading.Lock()
_READING: dict[str, threading.Event] = {}
#: cache_key -> the raw payload JSON a completed reading produced. Also a
#: process-local cache in its own right, which matters because the durable
#: one lives in Postgres and a cold or unreachable database must never stop
#: an extraction.
_READINGS: "OrderedDict[str, str]" = OrderedDict()
_READINGS_MAX = 64

#: Long enough to cover a slow reader plus a failover hop, short enough that
#: a leader which dies never strands a waiter: on expiry the waiter simply
#: does its own reading, which is exactly the old behaviour.
_READING_WAIT_S = 45.0


def _remember_reading(key: str, payload_json: str) -> None:
    with _READING_GUARD:
        _READINGS[key] = payload_json
        _READINGS.move_to_end(key)
        while len(_READINGS) > _READINGS_MAX:
            _READINGS.popitem(last=False)


def _finish_reading(key: str) -> None:
    """Release the waiters, whether the reading worked or raised."""
    with _READING_GUARD:
        waiter = _READING.pop(key, None)
    if waiter is not None:
        waiter.set()


def _audit_on_the_way_out(description: str, constraints) -> None:
    """Everything re-derived from the raw text after a reading is obtained.

    Run on the way OUT rather than the way in, and on every path: a row
    cached before one of these checks existed would otherwise serve its
    answer forever, to exactly the people who had already asked. Each step
    is pure over (description, constraints), so re-running one costs nothing
    and can only tighten the answer.

    It was two copies, one on the cached path and one on the fresh path,
    nineteen lines each. Keeping them in step was manual, and this codebase
    has already paid for that habit more than once -- a fix landing in one
    reader and not its twin is the most repeated bug in it.
    """
    _apply_stated_sizes(description, constraints)
    _drop_foreign_budget(description, constraints)
    constraints.unparsed_quantities = quantity_audit.audit(description, constraints)
    if not description:
        return
    from whichcloud.availability import classify_availability

    cls, ev = classify_availability(description)
    if cls != "standard" or constraints.availability_class == "standard":
        constraints.availability_class = cls
        if cls in ("business_hours", "always_on", "regulated_dr"):
            constraints.availability = "high"
            constraints.stated.add("availability")
            constraints.evidence["availability"] = ev or f"class:{cls}"
        if cls == "regulated_dr":
            constraints.durability = "high"
            constraints.stated.add("durability")
            constraints.evidence["durability"] = "regulated_dr"


def extract(
    description: str,
    *,
    use_cache: bool = True,
    allow_fallback: bool = True,
    dsn: str | None = None,
) -> tuple[Constraints, ExtractionMeta]:
    """Read a description into Constraints, with the phrase tables as a net.

    Never raises for a model failure when allow_fallback is on: a degraded
    answer that says it is degraded beats no answer, and the phrase tables
    still handle the phrasings they always did.

    WHICHCLOUD_OFFLINE serves cache only and raises NotInCacheError for
    anything missing. That is deliberately NOT the phrase-table fallback:
    for a live demonstration, a clear "this prompt was not warmed" is a
    recoverable mistake, whereas a silent 85%-miss reader producing a
    confident-looking wrong answer on stage is not.
    """
    offline = bool(os.getenv("WHICHCLOUD_OFFLINE"))

    if os.getenv("WHICHCLOUD_DISABLE_LLM") and not offline:
        return _fallback(description, "LLM extraction disabled by environment")

    key = cache_key(description)
    if use_cache or offline:
        try:
            stored = store.cached_constraints(key, dsn)
        except Exception:
            stored = None  # a cold cache must never block an extraction
        if stored:
            try:
                payload = Extraction.model_validate_json(stored)
                constraints, meta = _to_constraints(payload)
                # Audited on the way OUT of the cache, not on the way in.
                # A row cached before this check existed would otherwise
                # serve a dropped quantity forever, and the audit is pure
                # over (description, constraints) so re-running it costs
                # nothing and can only tighten the answer.
                _audit_on_the_way_out(description, constraints)
                meta.cached = True
                meta.model = _MODEL
                meta.reader = f"{PRIMARY_PROVIDER} (cached)"
                return constraints, meta
            except Exception:
                pass  # a stale-shaped row is re-read, not fatal

    if offline:
        raise NotInCacheError(
            "Offline mode: this description has not been extracted before, "
            "so there is no cached reading of it. Run "
            "`python scripts/warm_cache.py --prompt ...` while a model is "
            "reachable, or unset WHICHCLOUD_OFFLINE. Pricing is not "
            "attempted from an unread prompt."
        )

    # ── one reading per description, however many callers want it ──
    #
    # Only for use_cache callers: one that asked for a fresh reading means
    # it, and handing it the reading another request just took would be the
    # same answer under a different name.
    lead = False
    shared: str | None = None
    waiter: threading.Event | None = None
    if use_cache:
        with _READING_GUARD:
            shared = _READINGS.get(key)
            if shared is None:
                waiter = _READING.get(key)
                if waiter is None:
                    waiter = threading.Event()
                    _READING[key] = waiter
                    lead = True
        if shared is None and waiter is not None and not lead:
            waiter.wait(_READING_WAIT_S)
            with _READING_GUARD:
                shared = _READINGS.get(key)

    if shared is not None:
        try:
            payload = Extraction.model_validate_json(shared)
            constraints, meta = _to_constraints(payload)
            _audit_on_the_way_out(description, constraints)
            meta.model = _MODEL
            meta.reader = f"{PRIMARY_PROVIDER} (shared)"
            meta.cached = True
            return constraints, meta
        except Exception:
            pass  # fall through and read it ourselves

    try:
        payload, label = _call_with_failover(description)
    except Exception as exc:  # noqa: BLE001
        if lead:
            _finish_reading(key)
        if not allow_fallback:
            raise
        return _fallback(description, str(exc)[:200])

    if lead:
        try:
            _remember_reading(key, payload.model_dump_json())
        finally:
            _finish_reading(key)

    constraints, meta = _to_constraints(payload)
    _audit_on_the_way_out(description, constraints)
    meta.reader, meta.model = label, _MODEL
    # `label` is "groq", "groq#2", "gemini"... -- the provider is the part
    # before the '#', since a second key for the primary is still primary.
    provider = label.split("#", 1)[0]
    if provider != PRIMARY_PROVIDER:
        meta.failover = True
        meta.model = _MODELS.get(provider, provider)
        meta.failover_note = (
            f"Extracted by failover provider {provider!r} "
            f"({meta.model}), not the pinned primary "
            f"{PRIMARY_PROVIDER!r} ({PRIMARY_MODEL}). Different models read "
            "the same prompt differently, so this plan is not strictly "
            "comparable to one read by the primary, and the published "
            "agreement figures do not cover it."
        )

    if use_cache:
        try:
            store.cache_constraints(
                key, description, label, _MODEL, SCHEMA_VERSION,
                payload.model_dump_json(), dsn,
            )
        except Exception:
            pass  # failing to cache is not failing to extract

    return constraints, meta


def _fallback(description: str, reason: str) -> tuple[Constraints, ExtractionMeta]:
    """The phrase tables, kept precisely for this. Marked DEGRADED so a
    plan built on the weaker reader never passes for a full one -- it
    misses 85% of phrasings, and hiding that would be worse than the
    refusal it produces."""
    from whichcloud.archetype import classify as phrase_classify

    constraints = phrase_extract(description)
    # The degraded reader misses far more, so the net matters MORE here,
    # not less: this is the path most likely to have dropped a figure.
    _apply_stated_sizes(description, constraints)
    _drop_foreign_budget(description, constraints)
    constraints.unparsed_quantities = quantity_audit.audit(
        description, constraints,
    )
    detected, _ = phrase_classify(description)
    return constraints, ExtractionMeta(
        reader="phrase-tables",
        model="none",
        degraded=True,
        degraded_reason=(
            f"Language-model extraction was unavailable ({reason}). Fell back "
            "to phrase matching, which reads far fewer phrasings — treat a "
            "missing constraint here as unread rather than absent."
        ),
        archetype=detected,
        archetype_confidence=0.0,
        spans=dict(constraints.evidence),
    )
