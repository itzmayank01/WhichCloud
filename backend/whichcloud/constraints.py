"""Module 1. Read a description into constraints, and be honest about which.

The rule that shapes this file: a field may be marked "assumed" only if
nothing in the text supports it, and that set is computed AFTER extraction
by subtracting what was found from what was required. Deciding in advance
which fields are usually missing is how "must stay inside India" ends up
filed under assumptions -- the fact was in the text, and the reader simply
did not look for it.

Phrase matching runs first and an LLM only fills what is left. That order
matters: a regex that finds "cannot be lost" cannot later be talked out of
it, whereas a model asked to fill a whole struct will occasionally return
its own defaults for fields the text answered plainly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from whichcloud.availability import classify_availability, AvailabilityClass

Source = Literal["stated", "assumed"]
Sector = Literal[
    "healthcare", "fintech", "ecommerce", "education",
    "internal_tools", "public_web", "other",
]
PeakShape = Literal["flat", "morning", "evening", "spiky"]
StaticAssets = Literal["none", "light", "heavy"]

#: What operating systems the machines being moved run. `mixed` is a real
#: and common answer, not a failure to decide -- "a mix of Windows and
#: Linux" is the single most common thing an estate actually is.
SourceOS = Literal["linux", "windows", "mixed", "unknown"]

#: Whether the workload may be moved to ARM.
#:
#: Three values, not a boolean, because "we know it must be x86" and "we
#: have not been told" are different claims and only one of them may be
#: acted on. The old code had a boolean defaulting to False, which meant
#: silence read as "ARM is fine" -- and a legacy Windows estate was
#: recommended Graviton on the strength of nobody having said otherwise.
CPUArchitecture = Literal["x86_required", "arm_ok", "unknown"]

#: Fields the planner cannot run without. `assumed` is this set minus
#: whatever extraction actually found -- never a hand-maintained list.
REQUIRED = (
    "country", "sector", "availability", "durability", "users",
    "requests_per_day", "peak_shape", "budget_monthly_usd",
    "storage_gb", "egress_gb", "public_facing",
)

#: What to ask when a field had to be assumed. The question is part of the
#: contract: an assumption the reader cannot challenge is just a guess.
QUESTIONS: dict[str, str] = {
    "country": "Which country must the data stay in?",
    "sector": "What kind of organisation is this for?",
    "availability": "What happens to the business if this is down for an hour?",
    "durability": "If you lost yesterday's data, could it be recreated?",
    "users": "Roughly how many people use it?",
    "requests_per_day": "Roughly how many actions or lookups per day?",
    "peak_shape": "When during the day is it busiest?",
    "budget_monthly_usd": "What is the monthly budget?",
    "storage_gb": "How much data is stored today, and how fast does it grow?",
    "content_storage_gb": (
        "How large is the shared library — total size of the videos, "
        "documents or catalogue everyone reads from?"
    ),
    "user_data_gb": (
        "Roughly how much data does one user accumulate — profile, "
        "submissions and history?"
    ),
    "egress_gb": "Roughly how much data leaves the network each month?",
    "public_facing": "Do members of the public use this directly, or only staff?",
}

# ── phrase tables ────────────────────────────────────────────────────
# Deliberately literal. Each entry is a phrase a person actually writes,
# not a stemmed token, because the cost of a false positive here is a
# constraint invented from nothing.

#: WHEN THE LOAD ARRIVES IS NOT AN UPTIME REQUIREMENT.
#:
#: "business hours", "working hours", "opd hours" and "trading hours"
#: were in this table and are now gone. PROBE-4 -- "about 50 predictions
#: a second during business hours, almost none at night" -- was read as
#: availability=high on the strength of that phrase alone. It is a
#: statement about TRAFFIC TIMING, and reading it as an uptime promise
#: forced Multi-AZ, a load balancer and a second instance onto a workload
#: whose own next clause says it is idle at night. The extraction schema
#: has said "'busiest during business hours' is traffic timing, NOT an
#: uptime need" since it was written; the phrase table simply disagreed
#: with it, and the phrase table was wrong.
#:
#: "downtime during <period>" stays: that phrasing names a consequence,
#: not a clock.
_AVAILABILITY_HIGH = (
    "downtime is unacceptable", "downtime during", "cannot go down",
    "can't go down", "must not go down", "no downtime", "24x7", "24/7",
    "always available", "critical", "must stay up", "high availability",
    "cannot have downtime", "can't have downtime", "must not have downtime",
)

#: An explicit LOW-availability statement is just as much "stated" as a
#: high one -- "if it's down for an hour nobody minds" answers the same
#: question business hours does, and defaulting it to "assumed" would
#: claim the text never addressed availability when it plainly did.
_AVAILABILITY_LOW = (
    "nobody minds", "no one minds", "if it is down", "if it goes down",
    "downtime is fine", "downtime is acceptable", "not critical",
    "can be down", "best effort", "not mission critical", "low priority",
)

_DURABILITY_HIGH = (
    "cannot be lost", "can't be lost", "must not lose", "must not be lost",
    "irreplaceable", "regulated", "patient record", "patient data",
    "medical record", "health record", "financial record", "lab report",
    "audit trail", "cannot lose", "no data loss",
    # Fintech record-keeping: KYC and repayment history are retained under
    # regulatory mandate whether or not the prompt uses the word
    # "regulated" -- "kyc" alone is specific enough to carry no false-
    # positive risk, unlike a bare word such as "records".
    "kyc", "repayment record", "loan record", "regulatory audit",
    "audited by", "audits us",
)

#: The ONLY value that removes backups entirely, and therefore the only
#: one that must be stated rather than inferred. Every phrase here says
#: the data can be recreated from something else -- a cache, a rebuild, a
#: re-run -- not merely that losing it would be survivable.
_DURABILITY_EPHEMERAL = (
    "data is disposable", "disposable data", "can be regenerated",
    "can be recreated", "reproducible from", "rebuilt from source",
    "just a cache", "purely a cache", "scratch data", "throwaway data",
    "no need to back up", "no need to back it up", "does not need backup",
    "doesn't need backup", "no backups needed",
)

_RESIDENCY = ("must stay inside", "must stay in", "must remain in",
              "data residency", "stay within", "not leave")

#: Naming one of these alongside a country is itself a residency signal --
#: "regulated by RBI" implies India-only storage even when nobody writes
#: the word "residency". Kept separate from _RESIDENCY so the evidence
#: string can say which kind of phrase triggered the lock.
_REGULATORS = ("rbi", "sebi", "irdai", "dpdp", "hipaa", "gdpr", "abdm",
               "pci dss", "sox", "ferpa", "ccpa", "reserve bank")

_SECTORS: tuple[tuple[Sector, tuple[str, ...]], ...] = (
    ("healthcare", ("hospital", "patient", "clinic", "doctor", "medical",
                    "lab report", "health record", "opd", "diagnostic")),
    ("fintech", ("bank", "payment", "lending", "loan", "kyc", "trading",
                 "financial record", "wallet", "upi", "insurance")),
    ("ecommerce", ("store", "shop", "retail", "checkout", "cart", "order",
                   "inventory", "catalogue", "catalog")),
    ("education", ("school", "college", "university", "student", "course",
                   "campus", "exam")),
    ("internal_tools", ("internal", "staff only", "back office", "back-office",
                        "employee", "admin panel", "intranet")),
)

#: City and region names to countries. Only places specific enough to be
#: unambiguous -- a bare "Springfield" names no country.
_PLACES: dict[str, str] = {
    "pune": "IN", "mumbai": "IN", "bengaluru": "IN", "bangalore": "IN",
    "delhi": "IN", "hyderabad": "IN", "chennai": "IN", "kolkata": "IN",
    "gurgaon": "IN", "noida": "IN", "ahmedabad": "IN", "india": "IN",
    "jaipur": "IN", "lucknow": "IN", "surat": "IN", "kochi": "IN",
    "cochin": "IN", "chandigarh": "IN", "indore": "IN", "nagpur": "IN",
    "bhopal": "IN", "coimbatore": "IN", "visakhapatnam": "IN",
    "patna": "IN", "vadodara": "IN", "thiruvananthapuram": "IN",
    "mysuru": "IN", "mysore": "IN", "amritsar": "IN", "guwahati": "IN",
    "bhubaneswar": "IN", "varanasi": "IN",
    "london": "GB", "manchester": "GB", "united kingdom": "GB", "uk": "GB",
    "dublin": "IE", "ireland": "IE",
    "singapore": "SG",
    "new york": "US", "san francisco": "US", "austin": "US", "seattle": "US",
    "united states": "US", "usa": "US", "u.s.": "US",
    "berlin": "DE", "frankfurt": "DE", "germany": "DE",
    "paris": "FR", "france": "FR",
    "sydney": "AU", "melbourne": "AU", "australia": "AU",
}

_PEAK_SHAPES: tuple[tuple[PeakShape, tuple[str, ...]], ...] = (
    ("morning", ("morning", "start of the day", "opd hours", "am rush",
                 "first thing")),
    ("evening", ("evening", "night", "after work", "end of day", "pm rush")),
    ("spiky", ("spike", "spiky", "burst", "sale", "campaign", "flash",
               "unpredictable", "sudden")),
    ("flat", ("steady", "flat", "constant", "even throughout", "all day")),
)

_PUBLIC = ("customer", "public", "consumer", "shopper", "visitor", "patient portal",
           "members of the public", "anyone can", "sign up online",
           "book their own", "book online", "book appointments online",
           "access their own", "manage their own", "log in themselves",
           "create an account", "register online", "self-service")
_STAFF_ONLY = ("staff", "employee", "internal", "front desk", "back office",
               "our team", "doctors and", "only staff")


_FOREIGN_MONEY = re.compile(
    r"(?:"
    r"(?:rs\.?|inr|rupees?|₹)\s*\d"
    r"|\d[\d,]*(?:\.\d+)?\s*(?:rs\.?|inr|rupees?|lakh|crore)"
    r"|[₹€£¥]\s*\d"
    r"|\d[\d,]*(?:\.\d+)?\s*(?:eur|gbp|jpy|aud|cad)\b"
    r")",
    re.I,
)

#: An explicit dollar figure.
_USD_MONEY = re.compile(r"\$\s?\d|\d[\d,]*(?:\.\d+)?\s*(?:usd|dollars?)\b", re.I)

#: Where a budget gets stated. Only money in the same breath as one of these
#: is the budget; a price, a turnover or a salary elsewhere in the paragraph
#: is money the description mentions, not money this tool would spend.
_BUDGET_ANCHOR = re.compile(
    r"\b(?:budget(?:ed|s)?|afford|spend|spending|cap(?:ped)?|ceiling)\b",
    re.I,
)

#: A sentence boundary. The budget's own clause is the window the currency is
#: read from, because the sentence next door routinely states money in another
#: one: "we charge $9 per seat. Budget is about Rs 45,000 a month."
_SENTENCE_BREAK = re.compile(r"[.;\n]")

#: What to call it, for the question asked back.
_CURRENCY_NAMES = (
    ("₹", "rupees"), ("rs", "rupees"), ("inr", "rupees"), ("rupee", "rupees"),
    ("lakh", "rupees"), ("crore", "rupees"),
    ("€", "euros"), ("eur", "euros"),
    ("£", "pounds"), ("gbp", "pounds"),
    ("¥", "yen"), ("jpy", "yen"),
    ("aud", "Australian dollars"), ("cad", "Canadian dollars"),
)


def _sentence_span(text: str, position: int) -> tuple[int, int]:
    """The sentence `position` falls inside, as (start, end)."""
    starts = [m.end() for m in _SENTENCE_BREAK.finditer(text) if m.end() <= position]
    ends = [m.start() for m in _SENTENCE_BREAK.finditer(text) if m.start() > position]
    return (starts[-1] if starts else 0), (ends[0] if ends else len(text))


def foreign_budget_note(description: str) -> str | None:
    """A question to ask when the BUDGET was stated in another currency.

    The figure that matters is the one the word "budget" is talking about,
    not any figure in the paragraph. A description routinely states money in
    two currencies for two different reasons -- "we did 2 crore in revenue
    last year, budget is $600 a month" states turnover in one and spend in
    the other -- and dropping a stated USD budget over a crore of turnover
    would be a worse error than the one this exists to prevent.

    So the currency is read from the budget's own sentence, and within it
    from whichever figure sits closest to the word. Both narrowings are
    load-bearing: without the sentence window, "we charge $9 per seat.
    Budget is about Rs 45,000 a month" reads as a dollar budget; without
    nearest-wins, "budget is Rs 45,000 and we charge $9" does too. Either
    way the rupee figure would be handed to a model documented to return
    monthly USD, and come back converted at a rate this tool has no source
    for.
    """
    text = description or ""
    for anchor in _BUDGET_ANCHOR.finditer(text):
        lo, hi = _sentence_span(text, anchor.start())
        clause = text[lo:hi]
        here = anchor.start() - lo

        def nearest(pattern: re.Pattern[str]) -> int | None:
            spans = [
                min(abs(m.start() - here), abs(m.end() - here))
                for m in pattern.finditer(clause)
            ]
            return min(spans) if spans else None

        foreign, usd = nearest(_FOREIGN_MONEY), nearest(_USD_MONEY)
        if foreign is None:
            continue
        if usd is not None and usd <= foreign:
            return None
        hit = _FOREIGN_MONEY.search(clause)
        token = hit.group(0).lower() if hit else ""
        name = next((n for t, n in _CURRENCY_NAMES if t in token), "that currency")
        return (
            f"Your budget looks like it is in {name}. Every figure here is in US "
            f"dollars, and converting it is not ours to guess \u2014 restate the budget "
            f"in USD and it will be checked against the estimate."
        )
    return None


@dataclass
class Constraints:
    """Extracted constraints, each carrying where it came from."""

    country: str = ""
    sector: Sector = "other"
    availability: str = "low"
    availability_class: str = "standard"
    durability: str = "normal"
    users: int = 0
    requests_per_day: int = 0
    peak_shape: PeakShape = "flat"
    budget_monthly_usd: float = 0.0
    #: Set when a budget was stated in a currency this tool does not
    #: price in. The figure is NOT converted and NOT stored; this is the
    #: question asked back instead, because a budget the description
    #: gives and the estimate ignores is worse unsaid than unread.
    currency_note: str = ""
    storage_gb: float = 0.0
    #: True when the stated size is the ACCUMULATED estate rather than
    #: the volume of one run. batch_etl multiplies a per-run figure by
    #: 30 runs and a curated copy (37.5x), so reading "2 TB of history"
    #: as per-run input priced 76,800 GB.
    storage_is_retained_total: bool = False
    egress_gb: float = 0.0
    public_facing: bool = False

    #: Distinct from merely naming a country. Naming Pune infers where the
    #: business is; it does not by itself demand a region-deny guardrail.
    #: Only a residency phrase, or a country plus its regulator, does that
    #: -- otherwise every prompt that names a city ends up hard-locked to
    #: it, including ones that never asked for that.
    country_lock: bool = False

    # ── signals that select components, rather than size them ────────
    # Deliberately OUTSIDE `REQUIRED`: these answer "does this workload
    # do X", not "how big is it". A workload that never mentions email
    # has not left `emails_per_month` unanswered -- the answer is none --
    # so listing them as assumptions to confirm would add noise to every
    # plan that legitimately has none of them.

    #: How much of the user-facing traffic is media or file downloads.
    #: `heavy` means serving media IS the product (video lessons, large
    #: PDFs): at that point a CDN stops being a performance nicety and
    #: becomes what keeps the origin from serving terabytes itself.
    static_assets: StaticAssets = "none"
    #: Transactional email volume. Stated volume selects SES; nothing
    #: mentioned means no email component, not an unpriced one.
    emails_per_month: int = 0
    #: Work that happens after the response is returned -- grading,
    #: notification fan-out, report generation. Selects a queue.
    async_processing: bool = False

    #: DEFECT 7. Storage split in two, because they scale differently.
    #: `content` is the shared library/repository everyone reads and does
    #: NOT grow with headcount; `user_data` is per-person records and
    #: does. Conflating them assumed 40,000 students each carry their own
    #: copy of the video library. Both 0 means "derive a default", and
    #: the default is always surfaced as an assumption to confirm.
    content_storage_gb: float = 0.0
    user_data_gb: float = 0.0

    # ── the source estate, for a migration ───────────────────────────
    # A lift-and-shift is sized from an inventory of what already runs,
    # not from a traffic estimate. None of these existed, so "40 virtual
    # machines" had nowhere to go and was discarded on the way in -- the
    # one figure that should have set the entire plan.

    #: How many machines are being moved. 0 means unstated; for the
    #: migration archetype that is a hard failure, not a small estate.
    source_vm_count: int = 0
    source_os: SourceOS = "unknown"
    #: Totals ACROSS the estate, not per machine. A per-machine average
    #: is derivable from these and the count; the reverse is not, because
    #: an estate is rarely uniform.
    source_vcpu_total: int = 0
    source_ram_gb_total: float = 0.0
    source_disk_gb_total: float = 0.0

    #: Whether ARM is permissible. Never inferred as arm_ok -- see
    #: CPUArchitecture. `forced_x86_reason` records what ruled ARM out, so
    #: the constraint can be argued with rather than merely obeyed.
    cpu_architecture: CPUArchitecture = "unknown"
    forced_x86_reason: str = ""

    # ── shape-specific sizing drivers ────────────────────────────────
    # Each of these sizes ONE archetype and is meaningless for the rest.
    # They exist because sizing every shape by requests-per-day is what
    # costed a 40-machine estate as one small instance: a model endpoint
    # is sized by predictions and model size, a chat backend by sockets
    # held open, and neither figure has anywhere else to live.

    #: GB of model artefact. Decides whether an endpoint needs an
    #: accelerator's memory or fits on CPU, and how long a cold start is.
    model_size_gb: float = 0.0
    #: Sockets open AT THE SAME TIME at peak. The figure a realtime
    #: workload is actually billed on -- connection-minutes are this
    #: times how long they are held, and no per-request meter can
    #: express it.
    peak_concurrent_connections: int = 0
    #: Whether message or event history has to be searchable. A STATED
    #: requirement when present: "history must be searchable" names a
    #: search index, and a design without one does not meet the brief.
    searchable_history: bool = False

    #: Whether the work can be safely restarted if it is interrupted.
    #:
    #: The gate on Spot. Only a STATED tolerance earns it: spot capacity
    #: is reclaimed with two minutes' notice, so assuming a job is
    #: restartable because it looks like one is how a nightly load that
    #: cannot be re-run gets recommended interruptible capacity. "If a
    #: night's run fails we can rerun it in the morning" is the statement
    #: this field exists to capture.
    interruptible: bool = False

    #: Hours per day the workload actually runs or serves. 24 means
    #: continuous. Distinct from peak_shape, which says WHEN the busy
    #: period is; this says how LONG the thing is switched on at all, and
    #: it is what stops a nightly two-hour job being billed 730 hours.
    active_hours_per_day: float = 24.0

    #: The phrase `requests_per_day` was normalised FROM, with its unit.
    #: A normalised figure is arithmetic on someone's words, and a reader
    #: who cannot see the words cannot check the arithmetic: "1,728,000 a
    #: day" is unfalsifiable on its own, while "20 predictions a second
    #: during business hours" can be argued with.
    requests_basis: str = ""

    #: Quantities the text STATED that extraction could not turn into a
    #: number. Non-empty withholds pricing: a plan built on a figure that
    #: was silently dropped is sized for a workload nobody described, and
    #: a zero that should have been forty is not a small error.
    unparsed_quantities: list[dict] = field(default_factory=list)

    #: Which fields the TEXT supported. Everything in REQUIRED and not in
    #: here is assumed, computed after the fact rather than declared.
    stated: set[str] = field(default_factory=set)
    evidence: dict[str, str] = field(default_factory=dict)

    def requires_x86(self) -> bool:
        """Whether ARM is ruled out. Only an explicit x86_required does
        it -- `unknown` is not permission, but it is also not a bar, and
        the caller decides which side of that to err on per archetype."""
        return self.cpu_architecture == "x86_required"

    def source(self, name: str) -> Source:
        return "stated" if name in self.stated else "assumed"

    def confidence(self, name: str) -> str:
        """"high" when matched from explicit text, "low" when it fell
        through to a default. The same distinction as source(), named for
        what a reader of the output actually wants to know: not where the
        value came from, but how much to trust it."""
        return "high" if name in self.stated else "low"

    def confidence_map(self) -> dict[str, str]:
        """Every required field's confidence, not just the low ones --
        so "what did extraction trust" is answerable without inferring it
        from what assumed_fields() left out."""
        return {name: self.confidence(name) for name in REQUIRED}

    @property
    def assumed(self) -> list[str]:
        """REQUIRED minus stated. Computed here, never maintained by hand."""
        return [f for f in REQUIRED if f not in self.stated]

    #: Always surfaced as an assumption to confirm, even when the text
    #: gave a figure. Storage drives the largest single line on a
    #: records-heavy workload and the default behind it is a coarse
    #: heuristic (load band x headcount x sector), so letting it pass
    #: unremarked is how an unexamined guess quietly sets a total.
    ALWAYS_CONFIRM = ("storage_gb", "content_storage_gb", "user_data_gb")

    def assumed_fields(self) -> list[dict]:
        """Field, what was assumed, what to ask -- every entry here is, by
        construction, confidence "low", except the ALWAYS_CONFIRM ones,
        which are listed even when stated and say so."""
        names = list(self.assumed)
        names += [n for n in self.ALWAYS_CONFIRM if n not in names]
        return [
            {
                "field": name,
                "assumption": getattr(self, name),
                "question": QUESTIONS.get(name, f"What is {name}?"),
                "confidence": self.confidence(name),
                # True when we are asking about a value the text DID give,
                # because the figure drives the bill hard enough to be
                # worth confirming rather than merely accepting.
                "confirm_even_if_stated": name in self.ALWAYS_CONFIRM,
            }
            for name in names
        ]


def _find(text: str, phrases: tuple[str, ...]) -> str:
    """The first phrase present, or "" -- returned so it can be quoted."""
    for phrase in phrases:
        if phrase in text:
            return phrase
    return ""


#: Scale words, longest/most-specific first so "million" is not cut short
#: by "m" matching first in the alternation.
_SCALE: tuple[tuple[str, int], ...] = (
    ("million", 1_000_000), ("m", 1_000_000), ("k", 1_000),
)


def _number_near(text: str, units: tuple[str, ...]) -> tuple[int | None, str]:
    """A figure written next to one of these units, with what matched.

    Handles "about 450 staff", "roughly 6,000 record lookups a day",
    "6k lookups" and "2 million requests a day" -- the forms people
    actually write. A bare "2" for "2 million requests" undercounts a
    marketplace's real traffic by six orders of magnitude, which is
    exactly the kind of error this exists to not make.
    """
    scale_group = "|".join(re.escape(word) + r"\b" for word, _ in _SCALE)
    for unit in units:
        # A leading DIGIT is required. "[\d,]+" alone matches a bare comma,
        # which survives the comma-stripping below as an empty string and
        # takes float() down with it.
        pattern = (
            rf"(\d[\d,]*(?:\.\d+)?)\s*({scale_group})?"
            rf"[^.\n]{{0,24}}?{re.escape(unit)}"
        )
        match = re.search(pattern, text)
        if match:
            raw = match.group(1).replace(",", "")
            if not raw:
                continue
            scale_word = (match.group(2) or "").lower()
            multiplier = next((m for w, m in _SCALE if w == scale_word), 1)
            value = float(raw) * multiplier
            return int(value), match.group(0).strip()
    return None, ""


def extract(description: str) -> Constraints:
    """Phrase matching first; whatever it cannot answer is left assumed."""
    text = description.lower()
    c = Constraints()

    # ── country ──
    for place, code in _PLACES.items():
        if re.search(rf"\b{re.escape(place)}\b", text):
            c.country = code
            c.stated.add("country")
            residency = _find(text, _RESIDENCY)
            regulator = _find(text, _REGULATORS)
            # The lock is the residency phrase or the regulator, not the
            # place name itself -- naming Pune says where the business is,
            # not that data may never leave India.
            c.country_lock = bool(residency or regulator)
            trigger = residency or (f"regulator {regulator!r}" if regulator else "")
            c.evidence["country"] = (
                f"named {place!r}" + (f"; {trigger}" if trigger else "")
            )
            break

    # ── sector ──
    for sector, phrases in _SECTORS:
        hit = _find(text, phrases)
        if hit:
            c.sector = sector
            c.stated.add("sector")
            c.evidence["sector"] = f"{hit!r}"
            break

    # ── availability ──
    cls, ev = classify_availability(text)
    c.availability_class = cls
    if c.availability_class in ("business_hours", "always_on", "regulated_dr"):
        c.availability = "high"
        c.stated.add("availability")
        c.evidence["availability"] = ev or f"class:{c.availability_class}"
    if c.availability_class == "regulated_dr":
        c.durability = "high"
        c.stated.add("durability")
        c.evidence["durability"] = "regulated_dr"

    hit = _find(text, _AVAILABILITY_HIGH)
    if hit:
        c.availability = "high"
        c.stated.add("availability")
        c.evidence["availability"] = f"{hit!r}"
    elif c.availability_class == "standard":
        low_hit = _find(text, _AVAILABILITY_LOW)
        if low_hit:
            # Value stays "low" (the default) -- only its source changes,
            # from unaddressed to explicitly answered.
            c.stated.add("availability")
            c.evidence["availability"] = f"{low_hit!r}"

    # ── durability ──
    # High wins over ephemeral if both somehow appear: "cannot be lost"
    # is a stronger claim than "can be regenerated", and the safe reading
    # of a contradictory prompt is the one that keeps the data.
    hit = _find(text, _DURABILITY_HIGH)
    if hit:
        c.durability = "high"
        c.stated.add("durability")
        c.evidence["durability"] = f"{hit!r}"
    else:
        # `ephemeral` is the only value that removes backups entirely, so
        # it is the only one that may never be inferred -- it has to be
        # said. Absence of a durability statement means `normal`, which
        # still takes backups.
        ephemeral_hit = _find(text, _DURABILITY_EPHEMERAL)
        if ephemeral_hit:
            c.durability = "ephemeral"
            c.stated.add("durability")
            c.evidence["durability"] = f"{ephemeral_hit!r}"

    # ── volumes ──
    users, ev = _number_near(
        text, ("staff", "users", "visitors", "customers", "people", "employees", "doctors", "person")
    )
    if users:
        c.users = users
        c.stated.add("users")
        c.evidence["users"] = ev

    reqs, ev = _number_near(
        text, ("lookups", "requests", "transactions", "orders", "appointments",
               "records a day", "queries", "visits", "visitors", "hits", "bookings",
               "page views", "views a day")
    )
    if reqs:
        # Only convert monthly -> daily when the monthly cadence modifies THIS
        # request figure (e.g. "30,000 visitors a month"), never when "a month"
        # belongs to another clause like "Budget is $900 a month".
        if re.search(
            rf"{re.escape(ev)}\s*(?:a|per|/)\s*month\b",
            text,
            re.IGNORECASE,
        ):
            reqs = max(1, reqs // 30)
        c.requests_per_day = reqs
        c.stated.add("requests_per_day")
        c.evidence["requests_per_day"] = ev

    # ── peak shape ──
    for shape, phrases in _PEAK_SHAPES:
        hit = _find(text, phrases)
        if hit:
            c.peak_shape = shape
            c.stated.add("peak_shape")
            c.evidence["peak_shape"] = f"{hit!r}"
            break

    # ── budget ──
    money = re.search(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*(k\b)?", text)
    if money:
        value = float(money.group(1).replace(",", "")) * (1000 if money.group(2) else 1)
        c.budget_monthly_usd = value
        c.stated.add("budget_monthly_usd")
        c.evidence["budget_monthly_usd"] = money.group(0).strip()
    else:
        # This reader needs a "$", so "Budget is about Rs 45,000 a month"
        # matched nothing and the budget was simply gone -- listed back as
        # an assumption, with every tier's `within_budget` left undecided
        # and no question asked. Not converting it is right; saying nothing
        # about it is not, because the person stated the one figure they
        # most wanted checked and the estimate came back as if they hadn't.
        c.currency_note = foreign_budget_note(text) or ""

    # ── storage / egress ──
    #
    # Was `_number_near(text, ("gb of", "gb ", "terabytes", "tb "))` straight
    # into `float(storage)`. It looked for TB and then recorded the bare
    # number: "about 2 TB of history" set storage_gb to 2.0, and "3
    # terabytes" to 3.0 -- a 1024x UNDER-count, from a reader that had gone
    # to the trouble of matching the unit and then dropped it.
    #
    # The shared reader converts, and refuses the readings this one never
    # checked for: "16 GB RAM" is memory and "500 GB egress" is traffic,
    # neither of which is a disk.
    stated = stated_storage_gb(description)
    if stated:
        c.storage_gb = stated
        c.stated.add("storage_gb")
        c.evidence["storage_gb"] = f"stated in the description ({stated:,.0f} GB)"

    # ── public facing ──
    public_hit = _find(text, _PUBLIC)
    staff_hit = _find(text, _STAFF_ONLY)
    if public_hit or staff_hit:
        # A concrete public-action phrase wins over a staff mention, not
        # the reverse: "doctors and front desk... patients also book their
        # own appointments online" describes a system BOTH groups use, and
        # the public half is what makes it public-facing. Staff-only is
        # only the answer when nothing describes the public doing
        # anything themselves -- "patient records" alone names whose data
        # it holds, not who is issuing the request, which is why bare
        # "patient" was deliberately left out of _PUBLIC.
        c.public_facing = bool(public_hit)
        c.stated.add("public_facing")
        c.evidence["public_facing"] = f"{public_hit or staff_hit!r}"

    return c

# ── sizes the description states outright ───────────────────────────
#
# Lives here rather than in either reader because BOTH need it and they
# must not disagree: /describe goes through llm_extract into Constraints,
# /recommend goes through intake into Requirement, and a figure the text
# states has to mean the same thing down either one.

#: Byte units, in GB. A description writes "2 TB", never "2048 GB".
_SIZE_IN_GB = {
    "mb": 1 / 1024, "gb": 1.0, "gib": 1.0,
    "tb": 1024.0, "tib": 1024.0, "pb": 1048576.0, "pib": 1048576.0,
}
_SIZE_RE = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(pib|tib|gib|pb|tb|gb|mb)\b", re.I)

#: Words that make a size a STORED size.
_STORAGE_WORDS = (
    "storage", "store", "stored", "storing", "data", "history", "historical",
    "archive", "archived", "retain", "retention", "records", "record",
    "database", "dataset", "backup", "backups", "files", "photos", "images",
    "documents", "logs", "media", "library", "catalogue", "catalog", "keep",
)
#: "<size> of <noun>" -- the construction itself, whatever the noun is.
#:
#: _STORAGE_WORDS is a whitelist of the things data is usually called, and it
#: decided outcomes by vocabulary rather than by sentence: "12 TB of logs" and
#: "12 TB of event history" both read, while "12 TB of events" returned None
#: and the description was refused for a figure plainly stated in it.
#: "uploads", "attachments" and "telemetry" fail the same way, and adding each
#: one as it turns up keeps the fragility while hiding it.
#:
#: Someone writing "12 TB of X" is stating a size of X, for any X. The
#: disqualifying list below still runs first and still has the final say, so
#: "16 GB of RAM" and "500 GB of egress" are excluded on the word that makes
#: them something else -- which is the check that was actually carrying the
#: safety here all along.
_OF_SOMETHING = re.compile(r"\s+of\s+[a-z]", re.I)

#: Words naming something that is either moved or kept, depending on the
#: sentence. See the use site.
_MOVED_OR_KEPT = frozenset({"upload", "download"})

#: Words that make it something else entirely. RAM is the dangerous one: a
#: description saying "4 vCPU / 16 GB" must never be read as 16 GB of disk.
_NOT_STORAGE_WORDS = (
    "ram", "memory", "vcpu", "cpu", "egress", "transfer", "bandwidth",
    "outbound", "inbound", "download", "upload", "throughput", "per second",
    "per day", "per month", "/s", "instance", "node",
)


#: Phrases that make a stated size the ACCUMULATED TOTAL rather than the
#: volume of one run or one load.
_RETAINED_TOTAL_WORDS = (
    "history", "historical", "retain", "retention", "archive", "archived",
    "accumulated", "we keep", "keep about", "stored in total", "estate",
    "altogether", "in total", "of data in", "grown to",
)
#: Phrases that make it explicitly per-cycle, which beats the above.
_PER_RUN_WORDS = (
    "per run", "each run", "per night", "each night", "nightly load",
    "per load", "each load", "per batch", "each batch", "per job",
    "per cycle", "a night", "every night",
)


def stated_size_is_retained_total(description: str) -> bool:
    """Whether a stated size describes the whole retained estate.

    This is the difference between "500 GB of sensor readings [each night]"
    and "about 2 TB of history", and it is worth a whole function because
    batch_etl multiplies the first by 30 runs and a curated copy -- 37.5x.
    Read the second as the first and 2 TB becomes 76,800 GB, which is what
    production did: $1,875 of object storage on a workload whose own
    sentence gives the answer.
    """
    text = description.lower()
    if any(w in text for w in _PER_RUN_WORDS):
        return False
    return any(w in text for w in _RETAINED_TOTAL_WORDS)


#: A clause boundary between two figures. Clipping at the neighbouring
#: figure is not enough on its own, because the words BETWEEN two figures
#: still belong to one of them: in "200 GB stored and 500 GB out", "stored"
#: sits after the first figure and describes it, yet it was still inside the
#: backward window of the second -- so the egress was read as storage. The
#: connective is where one figure's description ends and the next begins.
_CLAUSE_BREAK = re.compile(r"\b(?:and|or|plus|while|whereas)\b|[,;.]")


def _clause_floor(description: str, lower: int, start: int) -> int:
    """Where this figure's backward window may begin."""
    segment = description[lower:start]
    last = None
    for hit in _CLAUSE_BREAK.finditer(segment):
        last = hit
    return lower + last.end() if last else lower


def _clause_ceiling(description: str, end: int, upper: int) -> int:
    """Where this figure's forward window must stop."""
    hit = _CLAUSE_BREAK.search(description[end:upper])
    return end + hit.start() if hit else upper


def stated_storage_gb(description: str) -> float | None:
    """The stored size a description states outright, in GB, or None.

    THE MODEL DOES NOT GET A VOTE ON A FIGURE THE TEXT ALREADY GIVES.
    That is the same rule as "the model reads and classifies, it never sets
    a price", applied one level up: reading "about 2 TB of history" as
    75,000 GB is not a cheaper or dearer answer to the question asked, it is
    an answer to a different question. It is also not hypothetical -- groq
    returned exactly that for the batch fixture, object storage came out at
    75,000 GB and $1,875, and with backup tracking it the two made up 97% of
    a $2,783 estimate against a stated $600 budget.

    Deterministic, so it cannot drift between reads, and unit-aware, which
    the heuristic fallback never was: its regex matched `gb` only, so every
    description measured in TB fell through to a 50 GB default.
    """
    best: float | None = None
    # Where the OTHER figures are, so a window can stop at them.
    #
    # The windows below read the text around a number to decide what it is.
    # Unclipped they read straight past the next number and borrow its words,
    # which went wrong in both directions. "200 GB stored and 500 GB out"
    # returned 500: "stored" sat inside the wide window of the egress figure,
    # so the egress was taken as storage and max() preferred it -- storage
    # overstated two and a half times, and the egress figure lost. "We store
    # 200 GB and send 500 GB of egress a month" returned None: "egress"
    # reached backwards into the near window of the 200 and vetoed a
    # perfectly good figure.
    #
    # Text past another size belongs to that size. Clipping at the
    # neighbours is what makes "a disqualifying word RIGHT AGAINST the
    # figure" mean what the comment below has always claimed.
    spans = [(m.start(), m.end()) for m in _SIZE_RE.finditer(description)]

    for index, match in enumerate(_SIZE_RE.finditer(description)):
        try:
            value = float(match.group(1).replace(",", ""))
        except ValueError:
            continue
        gb = value * _SIZE_IN_GB[match.group(2).lower()]
        # Judge the phrase around the number, not the number -- and judge it
        # with two different reaches. What a size IS attaches tightly ("16 GB
        # RAM", "500 GB egress"), so a disqualifying word only counts when it
        # is right against the figure. What a size is FOR can sit further off
        # ("about 2 TB of history"), so the qualifying reach is wider.
        #
        # One window for both does not work: at ±60 either way, the RAM in
        # "4 vCPU / 16 GB RAM, and we keep about 2 TB of history" reaches the
        # 2 TB and throws away the one real figure in the sentence.
        floor = _clause_floor(description, spans[index - 1][1] if index > 0 else 0,
                              match.start())
        ceiling = _clause_ceiling(
            description,
            match.end(),
            spans[index + 1][0] if index + 1 < len(spans) else len(description),
        )
        near = description[
            max(floor, match.start() - 22) : min(ceiling, match.end() + 26)
        ].lower()
        wide = description[
            max(floor, match.start() - 60) : min(ceiling, match.end() + 60)
        ].lower()
        of_something = bool(
            _OF_SOMETHING.search(
                description[match.start() : min(ceiling, match.end() + 26)]
            )
        )
        # "upload" and "download" name either a transfer or a pile of files,
        # and only the sentence says which. "100 GB upload per day" is
        # bandwidth; "90 TB of uploads" is what users have stored. Treating
        # them as always-transfer dropped the second, so they stop
        # disqualifying when the size is stated AS a quantity of them. Every
        # other word in the list keeps its veto either way -- "500 GB of
        # egress" is still egress.
        disqualifiers = (
            tuple(w for w in _NOT_STORAGE_WORDS if w not in _MOVED_OR_KEPT)
            if of_something
            else _NOT_STORAGE_WORDS
        )
        if any(w in near for w in disqualifiers):
            continue
        if not (any(w in wide for w in _STORAGE_WORDS) or of_something):
            continue
        best = gb if best is None else max(best, gb)
    return best
