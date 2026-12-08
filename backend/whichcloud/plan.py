"""The output contract: description in, three compliant tiers out.

This is where the four reasoning modules meet the price catalog. The order
is deliberate and is the whole design:

    extract  ->  derive the rate  ->  filter  ->  price

Filtering BEFORE pricing is the behaviour change. The old flow priced a
cheapest option and then noticed it failed a stated requirement, which
produces a cheap number attached to a design the user already ruled out --
and a cheap number wins arguments. Nothing that fails the filter is ever
given a price here; it is shown separately, with its violations, if at all.

The three tiers are not three sizes of the same design -- see PHILOSOPHY.
Spend is allocated in a strict order (the spend priority ladder): stated
hard requirements first, then sector-mandated security and audit, then
operational maturity, and only then performance capacity. Tier 1 stops
after the first rung. Tier 2 adds the second and third. Tier 3 adds a
genuine architectural pattern change -- multi-region standby, not more of
what Tier 2 already has -- and buys capacity only as a last resort, only
where the workload's own rate justifies it.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from decimal import Decimal

from whichcloud import archetype as archetype_module
from whichcloud import archetypes as archetype_graphs
from whichcloud import llm_extract, quantity_audit
from whichcloud.constraint_filter import Architecture, check
from whichcloud.constraints import QUESTIONS as _QUESTIONS, Constraints
from whichcloud.estimator import ArchitectureSpec, Estimate, LineItem, estimate
from whichcloud.load_model import Load, build_load
from whichcloud.network_topology import (
    NO_VPC, PRIVATE_STANDARD, PUBLIC_SIMPLE, TopologyDecision,
)
from whichcloud.network_topology import decide as decide_topology
from whichcloud.objectives import compliance_notes, objectives
from whichcloud.planner import RPS_PER_VCPU, in_country_regions
from whichcloud.pricing import store as pricing_store
from whichcloud.pricing.models import HOURS_PER_MONTH, provider_region

#: Neutral region keys per country, in the order a plan should prefer them.
COUNTRY_REGIONS: dict[str, tuple[str, ...]] = {
    "IN": ("india", "india-south"),
    "SG": ("singapore",),
    "US": ("us-east",),
    "IE": ("eu-west",),
    "DE": ("eu-west",),
    "FR": ("eu-west",),
    "GB": ("eu-west",),
}

#: Storage assumed when the description gives none. Flagged, never hidden:
#: it drives the largest single line on a records-heavy workload, so an
#: unexamined default here quietly sets the total.
#: Storage and egress assumed when the description gives neither. These
#: are heuristics in the same class as BASE_SIZING -- conventional
#: judgement, collected here so they can be argued with -- but a single
#: flat constant was not even that: it assumed a 12-person equipment
#: tracker and a 450-staff hospital hold the same 500 GB, which is the
#: sort of unexamined default that quietly sets a total.
#:
#: Two inputs, because both matter and neither subsumes the other: the
#: load band says how much traffic the system carries, the user count
#: says how much data it accumulates. A busy public site with few
#: accounts and a quiet internal system with many both exist.
_STORAGE_BASE_BY_TIER: dict[str, float] = {
    "trivial": 25.0, "small": 100.0, "medium": 500.0, "large": 2000.0,
}
_EGRESS_BASE_BY_TIER: dict[str, float] = {
    "trivial": 10.0, "small": 50.0, "medium": 250.0, "large": 1000.0,
}
#: DEFECT 2. NAT processes traffic a private subnet ORIGINATES -- package
#: installs, third-party API calls, outbound webhooks. Responses to
#: inbound user requests return the way they came and never touch it.
#: Billing NAT for a mirror of internet egress double-counted every byte
#: the users pulled.
NAT_SHARE_OF_EGRESS = 0.05

#: When a CDN is in front, user-facing bytes leave from the EDGE, not the
#: origin. What still leaves the origin is cache fill -- each object
#: fetched once per edge location rather than once per viewer. Billing
#: the full user traffic as origin egress AND again as CDN transfer was
#: the same double-count as NAT, on a different pair.
ORIGIN_FILL_SHARE = 0.15

#: Egress still scales with headcount -- unlike storage, more users
#: genuinely does mean more bytes pulled. Kept per-user for that reason.
_EGRESS_PER_USER_GB = 0.1

# ── DEFECT 7: storage is two independent things ──────────────────────
#
# The old model was `base + users x 0.5GB x sector`, which assumed every
# user carries half a gigabyte of their own data. Almost no workload
# works that way, and on a 40,000-student coaching platform it produced
# 40 TB and 86% of the bill. 40,000 students share ONE video library.
#
# So: shared content does not scale with users at all, and per-user data
# is measured in MEGABYTES.

#: Per-user records: profile, submissions, history. Megabytes, and
#: deliberately at the low end -- these are rows and small attachments,
#: not media. Anything above low-tens of MB needs justifying, and none of
#: these are.
_USER_DATA_MB_BY_SECTOR: dict[str, float] = {
    "healthcare": 25.0,     # notes and referrals per person on the system
    "fintech": 15.0,        # statements, KYC documents
    "education": 10.0,      # submissions and progress history
    "ecommerce": 5.0,       # order history
    "internal_tools": 5.0,
    "public_web": 2.0,
    "other": 5.0,
}

#: Shared repository: the record store, catalogue or library everybody
#: reads from. Independent of headcount -- a 3-hospital records system
#: and a 30-hospital one differ in this figure, but not because of how
#: many staff log in.
_REPOSITORY_GB_BY_SECTOR: dict[str, float] = {
    "healthcare": 500.0, "fintech": 250.0, "ecommerce": 100.0,
    "education": 50.0, "internal_tools": 20.0, "public_web": 10.0,
    "other": 25.0,
}

#: A media library, when the description says media is the product. This
#: is the figure most likely to be wrong by an order of magnitude, which
#: is why `storage_is_dominant` exists to say so out loud rather than
#: letting it quietly set the total.
_CONTENT_GB_BY_ASSETS: dict[str, float] = {
    "none": 0.0, "light": 250.0, "heavy": 2000.0,
}

#: Hard ceiling on what headcount alone may contribute. The assertion
#: this backs is not decoration: without it, a million-user consumer app
#: would reproduce exactly the defect being fixed here at a larger scale.
MAX_USER_DERIVED_GB = 1024.0

#: A stated async workload with no stated volume still has a queue. This
#: floor exists so the COMPONENT appears; the figure is nominal and, like
#: every other derived quantity here, is surfaced as an assumption rather
#: than presented as measured.
_QUEUE_FLOOR_UNITS = 10_000.0

# ── DEFECT 8: what actually crosses a region boundary each month ─────
#
# The old model copied the whole dataset every month, so a cross-region
# backup cost 3.4x the storage it was protecting. What crosses monthly is
# what CHANGED. How much that is depends on the workload: a video library
# is written once and read forever; a transactional database rewrites a
# meaningful slice of itself every month.
_MONTHLY_CHANGE_RATE_BY_SECTOR: dict[str, float] = {
    "fintech": 0.15,        # transactions accumulate continuously
    "ecommerce": 0.12,
    "healthcare": 0.08,     # records appended, rarely rewritten
    "internal_tools": 0.08,
    "education": 0.04,      # a course library changes between terms
    "public_web": 0.04,
    "other": 0.10,
}
#: Media is written once and read forever, whatever the sector. A heavy
#: asset library changes far less than the records beside it.
_MEDIA_CHANGE_RATE = 0.02


def _monthly_change_rate(constraints: Constraints) -> float:
    if constraints.static_assets == "heavy":
        return _MEDIA_CHANGE_RATE
    return _MONTHLY_CHANGE_RATE_BY_SECTOR.get(constraints.sector, 0.10)


def _content_storage_gb(constraints: Constraints) -> float:
    """Shared assets. Does not scale with users, by construction."""
    return max(
        _CONTENT_GB_BY_ASSETS.get(constraints.static_assets, 0.0),
        _REPOSITORY_GB_BY_SECTOR.get(constraints.sector, 25.0),
    )


def _user_data_gb(constraints: Constraints) -> float:
    """Per-user records, in GB, capped so headcount can never dominate."""
    per_user_mb = _USER_DATA_MB_BY_SECTOR.get(constraints.sector, 5.0)
    return min(constraints.users * per_user_mb / 1024.0, MAX_USER_DERIVED_GB)


def _default_storage_gb(constraints: Constraints, load: Load) -> float:
    """Shared content plus per-user data. The load band no longer enters
    it: how much traffic a system carries says nothing about how much
    data it holds."""
    if constraints.content_storage_gb or constraints.user_data_gb:
        return constraints.content_storage_gb + constraints.user_data_gb
    return _content_storage_gb(constraints) + _user_data_gb(constraints)


def _default_egress_gb(constraints: Constraints, load: Load) -> float:
    return (
        _EGRESS_BASE_BY_TIER.get(load.tier, 100.0)
        + constraints.users * _EGRESS_PER_USER_GB
    )

#: Named only when the description forces x86: everything else defaults to
#: Graviton, on price and on the pricing rule that says so. A workload never
#: gets ARM by omission-of-evidence -- it gets ARM unless something here
#: rules it out.
_X86_REQUIRED = (
    "x86-only", "x86 only", "requires x86", "must run on x86",
    "not arm compatible", "cannot run on arm", "no arm support",
    ".net framework", "windows server", "sql server",
)

# ── Part 1: tier philosophy ─────────────────────────────────────────
# Three different designs for the same requirements, not three sizes of
# one design. Each tier renders its line above the price.
PHILOSOPHY: dict[int, str] = {
    1: "Cheapest design that satisfies every requirement you stated. "
       "Nothing bought beyond that — patching, deploys and on-call are "
       "your team's, by hand.",
    2: "The same guarantees, far less of your time to run them: managed "
       "compute instead of patched servers, managed identity and secrets, "
       "and the security baseline your sector expects.",
    3: "The design still worth running in three years. Every addition "
       "here either survives losing the region or is capacity the stated "
       "rate actually justifies — never both, and never headroom for its "
       "own sake.",
}

#: One AWS Foundational Security Best Practices standard evaluated roughly
#: once a day per resource -- the conservative floor for how SecurityHub's
#: per-check billing scales, not a measured account figure (that depends on
#: enabled standards and account activity, which this catalog cannot know).
#: Keeps the line proportional to the footprint instead of a flat fee.
CHECKS_PER_RESOURCE_PER_MONTH = 30.0

#: Interface endpoints Part 3 names beyond S3 (which moved to the free
#: gateway kind alongside DynamoDB, per the correction on NAT/endpoint
#: cost). Priced as a single "interface endpoints" line, one hourly rate
#: covering all five -- the catalog carries one interface-hour rate, not a
#: rate per named AWS service.
_INTERFACE_ENDPOINT_SERVICES = ("ECR", "SSM", "Secrets Manager",
                                 "CloudWatch Logs", "KMS")


@dataclass
class Tier:
    name: str
    label: str
    philosophy: str
    spec: ArchitectureSpec
    estimate: Estimate
    rto: str = ""
    rpo: str = ""
    region_rto: str = ""
    region_rpo: str = ""
    gives_up: list[str] = field(default_factory=list)
    justifications: dict[str, str] = field(default_factory=dict)
    #: What changed vs. the tier below, each line naming the risk it
    #: removes. Empty only when Part 4's fallback fires: no legitimate
    #: pattern change existed at this workload's size.
    pattern_diff: list[str] = field(default_factory=list)
    no_further_improvement: str = ""
    #: Non-fatal findings from validation -- e.g. NAT still costing more
    #: than compute after endpoints were correctly added. Recorded and
    #: shown, never hidden, but never a reason to fail the build.
    warnings: list[str] = field(default_factory=list)
    #: Advisory only -- never folded into monthly_total. List pricing has no
    #: committed-use rate to look up, so this is a labelled range, not a
    #: catalog figure, exactly like the advisory techniques in the
    #: knowledge base that are surfaced without being priced.
    committed_use_note: str = ""
    modules_included: list[str] = field(default_factory=list)
    modules_omitted: list[dict] = field(default_factory=list)
    budget_used_pct: float = 0.0
    budget_left_usd: float = 0.0

    @property
    def monthly_total(self) -> float:
        return float(self.estimate.total_monthly)

    def within_budget(self, budget: float) -> bool:
        return not budget or self.monthly_total <= budget


@dataclass
class Plan:
    constraints: Constraints
    load: Load
    tiers: list[Tier] = field(default_factory=list)
    below_requirements: dict | None = None
    compliance: list[dict] = field(default_factory=list)
    over_budget_note: str = ""
    unspent_budget: dict | None = None
    #: Part 1/3: which network shape every tier was built inside of, and
    #: why -- never silent, and naming the compliance obligation when one
    #: forced private_standard regardless of how small the workload is.
    network_topology: str = ""
    network_topology_reason: str = ""
    #: The workload shape as classified: a real archetype name, or
    #: "unknown". Always the honest answer -- never flattened to hide a
    #: recognised-but-unbuildable shape, which `archetype_state` reports
    #: separately.
    archetype: str = ""
    archetype_note: str = ""
    #: One of archetype.PRICED / RECOGNISED_UNPRICED / STATE_UNKNOWN.
    #: Two of the three withhold pricing, but for different reasons and
    #: with different copy -- "we know what this is and haven't built it"
    #: is a more useful answer than "we don't know what this is".
    archetype_state: str = ""
    #: What this shape's architecture needs, in words. Populated only for
    #: recognised_unpriced: describing a shape is not pricing it.
    archetype_requirements: str = ""
    #: What would have to be answered before this shape COULD be priced --
    #: the archetype's sizing driver, as questions. A refusal that names a
    #: shape and stops there is a dead end; these are the way forward.
    pricing_questions: list[str] = field(default_factory=list)
    #: The archetype's own sizing driver, rendered with this workload's
    #: numbers. "40,000 page views/month against 5 GB of assets" says what
    #: the bill rests on in a way "0.01 req/sec" cannot -- and sizing every
    #: shape in requests/sec is what costed a 40-machine estate as one
    #: small instance.
    sizing_note: str = ""
    #: Quantities the description stated that extraction did not read.
    #: Non-empty means pricing was withheld for that reason specifically,
    #: which is a different failure from an unbuilt archetype and has a
    #: different fix -- the reader can resolve it in one sentence.
    unread_quantities: list[dict] = field(default_factory=list)
    #: Whether tiers were priced at all. False means `tiers` is empty by
    #: decision, not by failure -- INV-12's subject.
    priced: bool = True
    withheld_reason: str = ""
    covered_archetypes: list[dict] = field(default_factory=list)
    coverage_summary: dict = field(default_factory=dict)
    clarifying_questions: list[str] = field(default_factory=list)
    #: Priced, but resting on an assumption that would change the answer
    #: if wrong. A number with a named caveat, not a refusal.
    provisional: bool = False
    provisional_reasons: list[str] = field(default_factory=list)
    #: Part 4.1: every required field's confidence, high or low, not just
    #: the low ones in assumed_fields() -- so "what did the model trust"
    #: is answerable without inferring it from what is absent.
    extraction_confidence: dict[str, str] = field(default_factory=dict)
    #: How the Constraints were read. `degraded` means the phrase-table
    #: fallback produced them because no model could be reached -- it
    #: reads far fewer phrasings, so a plan built on it must say so
    #: rather than pass for one built on a full extraction.
    extraction_reader: str = ""
    extraction_model: str = ""
    extraction_cached: bool = False
    degraded: bool = False
    degraded_reason: str = ""
    #: True when a provider other than the pinned primary answered.
    #: Marked for the same reason DEGRADED is: different models read the
    #: same prompt differently, so the published agreement figures --
    #: which are primary-to-primary -- do not cover this plan.
    extraction_failover: bool = False
    extraction_failover_note: str = ""
    #: Why the archetype was believed or refused, in words.
    archetype_evidence_verdict: str = ""
    #: See ExtractionMeta.archetype_guess. Display only.
    archetype_guess: str = ""
    #: When archetype_state is COMPOSITE: the shapes that both cleared
    #: the bar. Costing one and presenting it as the whole would be the
    #: confident wrong answer this engine exists to refuse.
    composite_of: list[str] = field(default_factory=list)
    #: field name -> the substring of the prompt it was drawn from.
    extraction_spans: dict[str, str] = field(default_factory=dict)
    #: DEFECT 7. Set when storage is the largest line AND was derived
    #: rather than stated. An assumption that sets most of the total has
    #: to say so -- the reader otherwise has no way to know the number
    #: turns on a figure nobody supplied.
    storage_dominates: bool = False
    storage_note: str = ""
    #: STEP 1. Assumed sizing inputs ranked by how much moving them moves
    #: the bill -- each priced at 0.5x and 2x, largest dollar swing first.
    #: A flat list of assumptions is honest and useless when one of them
    #: drives 86% of the number; this says which one, and by how much.
    cost_drivers: list[dict] = field(default_factory=list)
    #: The recommended tier's total as a range, not a point: the low end
    #: is every assumption at 0.5x, the high end at 2x. "$X to $Y" is a
    #: more truthful headline than a single figure resting on guesses.
    total_low: float = 0.0
    total_high: float = 0.0
    #: The single biggest lever, phrased as a question, surfaced at the
    #: TOP of the result rather than buried in the assumptions list.
    dominant_driver_note: str = ""
    #: STEP 3. Order-of-magnitude smoke alarms. Each is a warning, never a
    #: build failure -- a genuinely storage-heavy workload is priceable,
    #: it just has to say so loudly. (name, message) per fired guard.
    guards: list[dict] = field(default_factory=list)


class BudgetMisallocationError(AssertionError):
    """A tier bought rung-4 capacity while a rung-1 requirement was unmet.

    Should be unreachable by construction -- rung-4 fields are only ever
    set on a spec that already passed the rung-1 filter -- but Part 2 asks
    for it as a named, explicit assertion rather than an implicit one, so
    a future change to the gating order fails loudly here instead of
    shipping a cache next to a missing cross-region copy.
    """


#: Per-instance widths a catalog actually stocks, smallest first. The
#: planner picks from these instead of inventing a width, because a price
#: exists for a 16 vCPU machine and not for "a 290 vCPU machine".
_INSTANCE_VCPU_LADDER = (2, 4, 8, 16, 32, 64)

#: Scale up before scaling out, until the fleet reaches this many boxes.
#: Past that, hold the width and add boxes instead: wider machines stop
#: paying for themselves, and one failure takes more capacity with it.
_SCALE_OUT_ABOVE = 8


def _total_vcpu_for(peak_rps: float) -> int:
    """Total vCPU the rate needs. Two is the floor, not a default."""
    return max(2, math.ceil(peak_rps / RPS_PER_VCPU))


def _compute_shape_for(
    peak_rps: float, *, high_availability: bool
) -> tuple[int, int]:
    """(instance count, vCPU per instance) for the rate.

    One function returning both, because the two are not independent:
    they are a width and a count that have to multiply out to the
    envelope the rate needs. They used to be two functions that each
    turned peak_rps into the SAME "vCPU needed" figure -- one labelled it
    a per-instance width, the other an instance count -- and the spec
    then multiplied them. That squared the envelope: 1,000 rps needs 25
    vCPU and was provisioned 25 instances x 26 vCPU = 650, and 20,000 rps
    was provisioned 250,000 vCPU for a 500 vCPU workload. The error grew
    with the load, so it was invisible at the rates the tests exercise
    and worst exactly where the bill matters.
    """
    total = _total_vcpu_for(peak_rps)
    width = _INSTANCE_VCPU_LADDER[-1]
    for candidate in _INSTANCE_VCPU_LADDER:
        if math.ceil(total / candidate) <= _SCALE_OUT_ABOVE:
            width = candidate
            break
    count = max(1, math.ceil(total / width))
    # The availability floor buys a second box outright rather than
    # splitting the envelope: two half-width boxes survive a failure with
    # half the capacity, which is not what availability=high asked for.
    return (max(count, 2) if high_availability else count), width


WITHHELD_MESSAGE = (
    "This workload does not match an architecture pattern the engine has "
    "been validated on. Pricing is withheld rather than guessed."
)

#: recognised_unpriced says something more specific than the generic
#: refusal above: the shape IS known, and what is missing is a validated
#: price for it. Estimating one anyway is exactly the failure the
#: coverage map documented.
RECOGNISED_UNPRICED_MESSAGE = (
    "We recognise this shape, but pricing for it has not been validated "
    "yet, so no figure is shown. An estimate produced by pricing it as "
    "the one architecture this engine does model would be wrong in the "
    "components, not merely in the total."
)

#: Fields whose being assumed rather than stated would change the
#: architecture, not merely its size -- so a plan resting on one is
#: PROVISIONAL. Deliberately not every low-confidence field: an assumed
#: egress_gb moves a number, an assumed durability moves whether backups
#: and a cross-region copy exist at all.
_ARCHITECTURE_DECIDING_FIELDS = ("availability", "durability", "public_facing")


def _provisional_reasons(constraints: Constraints) -> list[str]:
    """Named assumptions that would change the shape of the answer, each
    paired with what it currently assumes and what it would become."""
    changes = {
        "availability": "no redundancy is bought; if uptime actually matters, "
                        "every tier gains a second instance, a load balancer "
                        "and a Multi-AZ database",
        "durability": "no backup, cross-region copy or object lock is bought; "
                      "if this data cannot be lost, all three become mandatory",
        "public_facing": "no WAF or CDN is considered; if the public reaches "
                         "this directly, both come back into scope",
    }
    return [
        f"{name} was assumed to be {getattr(constraints, name)!r}, not stated. "
        f"On that assumption {changes[name]}."
        for name in _ARCHITECTURE_DECIDING_FIELDS
        if constraints.confidence(name) == "low"
    ]


#: A stated security/audit need, distinct from a compliance obligation.
#: Narrow on purpose: "secure" appears in almost every prompt and means
#: nothing; these phrases ask specifically for the network to be watched.
_NETWORK_AUDIT_HINTS = (
    "network audit", "audit network", "traffic log", "flow log",
    "network monitoring", "intrusion detection", "detect intrusion",
    "security audit", "forensic", "who accessed what",
)


def _flow_logs_wanted(
    constraints: Constraints, compliance: list[dict], description: str,
) -> tuple[bool, str]:
    """DEFECT 3. Flow logs are an audit control, and audit controls are
    bought because something requires them -- not by default.

    Unconditionally on and sized at half of egress, they were $134/mo and
    17% of a media workload's bill, scaling with traffic nobody had asked
    to have logged. Returns (wanted, reason) so the refusal can be
    explained rather than merely happening.
    """
    obligation = next(
        (str(c["regulation"]) for c in compliance
         if c.get("requires_network_isolation")),
        "",
    )
    if obligation:
        return True, f"required by {obligation}"

    text = description.lower()
    hit = next((h for h in _NETWORK_AUDIT_HINTS if h in text), "")
    if hit and constraints.availability == "high":
        return True, f"availability=high and {hit!r} was stated"

    why = "no compliance obligation requires network audit"
    if hit:
        why = f"{hit!r} was stated, but availability is low"
    return False, why


def _requires_x86(description: str, constraints: Constraints | None = None) -> bool:
    """Whether ARM is ruled out for this workload.

    The EXTRACTED constraint decides, and the phrase table is only a
    second opinion that can add to it. That order is the fix for a real
    defect: `_X86_REQUIRED` needed the literal phrase "windows server",
    so "a mix of Windows and Linux" did not match, and a lift-and-shift
    of legacy Windows VMs was recommended Graviton -- not an expensive
    answer but a non-functional one, since those images do not run on
    ARM at all.

    The table stays because it catches things the OS field cannot: a
    greenfield app that names SQL Server or .NET Framework is not a
    migration and has no `source_os`, but it is still x86.
    """
    if constraints is not None and constraints.requires_x86():
        return True
    text = description.lower()
    return any(hint in text for hint in _X86_REQUIRED)


#: Archetypes whose COMPUTE genuinely stops between periods of work, and
#: is therefore billed for the hours it runs rather than for the month.
#:
#: The distinction this encodes is the one that makes duty cycle safe to
#: apply at all. "Busy during business hours" is a statement about
#: TRAFFIC; "runs for two hours a night and is switched off in between"
#: is a statement about CAPACITY. A web application serving office-hours
#: traffic still needs its servers up at 3am to answer the one request
#: that arrives, so billing it for nine hours would not be a cheaper
#: answer -- it would be an answer to a workload nobody described, and
#: under-billing is no more honest than over-billing.
#:
#: A scheduled batch job is the opposite: nothing runs between runs, and
#: charging it 730 hours for a two-hour nightly job overstates its
#: compute by 12x. That was the recorded defect on PROBE-2.
DUTY_CYCLED_ARCHETYPES = frozenset({"batch_etl", "ml_inference"})

#: Never bill below this, however short the stated window. A job that
#: claims to run for six minutes a night still pays for scheduler
#: overhead, image pulls and a cold start, and a duty cycle rounding
#: towards zero would quote a number nobody can achieve.
MIN_DUTY_CYCLE = 0.01


def _duty_cycle_for(archetype: str, constraints: Constraints) -> float:
    """What fraction of the month this workload's compute actually runs.

    1.0 for anything that has to stay up, which is most things. Only the
    archetypes in DUTY_CYCLED_ARCHETYPES may go below it, and only on a
    STATED active window -- an assumed one would be inventing a saving
    from silence.
    """
    if archetype not in DUTY_CYCLED_ARCHETYPES:
        return 1.0
    hours = float(getattr(constraints, "active_hours_per_day", 24.0) or 24.0)
    if hours >= 24.0:
        return 1.0
    return max(MIN_DUTY_CYCLE, min(1.0, hours / 24.0))


def _database_size_for(load_tier: str) -> tuple[int, float]:
    """vCPU and memory for the database, from the load band -- the same
    "size from the rate, not a default" rule already applied to compute.

    Only trivial gets its own size. Everything at small and above keeps
    the (2, 8.0) sizing every other verified number in this codebase was
    measured against, so this closes the trivial-tier over-provisioning
    (an internal tool with 200 views a day does not need db.t4g.large)
    without touching sizing that already has other tests pinned to it.
    """
    if load_tier == "trivial":
        return 2, 1.0  # smallest managed instance the catalog carries
    return 2, 8.0


def _replica_count(load: Load, database_vcpu: int) -> int:
    """0, 1, or 2 -- never guessed past what the rate demonstrably needs.

    One replica is the default once the gate fires at all. A second is
    added only when the read rate would exceed what a single replica of
    this size carries; Part 3 forbids adding more "just in case".
    """
    if "database_replica" not in load.included:
        return 0
    single_replica_capacity = RPS_PER_VCPU * database_vcpu
    return 2 if load.peak_rps > single_replica_capacity else 1


@dataclass(frozen=True)
class EndpointPlan:
    """What Part 3's endpoint-before-NAT rule actually buys, and why.

    S3 and DynamoDB gateway endpoints are free, so there is no decision to
    make -- add them whenever there is traffic to divert. Interface
    endpoints bill per AZ per hour; five of them is a real monthly cost,
    so they are added only when the NAT data-processing charge they divert
    is larger than that cost, using the catalog's own rates for both sides
    rather than a rule of thumb.
    """

    gateway_endpoints: int
    interface_endpoints: int
    interface_endpoint_gb: float
    diverted_gb: float
    justified: bool
    interface_monthly_cost: float
    nat_savings: float


def _endpoint_plan(
    *, egress_gb: float, az_count: int, aws_region: str, dsn: str | None,
    nat_present: bool,
) -> EndpointPlan:
    """Gateway endpoints always (free); interface endpoints only if they
    pay for themselves against the NAT data-processing charge they avoid
    -- and only when there is a NAT charge to avoid in the first place.
    Under public_simple there is no NAT gateway, so an interface endpoint
    would be pure cost with nothing to divert; gateway endpoints still
    make sense on their own (S3/DynamoDB traffic never needs a route to
    the internet regardless of topology).
    """
    gateway_endpoints = 2 if egress_gb else 0  # S3 + DynamoDB

    # The traffic interface endpoints could plausibly divert: AWS-API-bound
    # calls (image pulls, log export, secret reads) rather than traffic to
    # the public internet, which no endpoint can shortcut. Half of stated
    # egress is the same convention already used for flow-log volume.
    diverted_gb = egress_gb * 0.5

    if not nat_present:
        return EndpointPlan(gateway_endpoints, 0, 0.0, diverted_gb, False, 0.0, 0.0)

    interface_rate = pricing_store.get_price(
        "aws", aws_region, "endpoint", "vpce:interface-hour", dsn
    )
    nat_rate = pricing_store.get_price(
        "aws", aws_region, "nat", "nat:gb-processed", dsn
    )
    if not interface_rate or not nat_rate or not diverted_gb:
        return EndpointPlan(gateway_endpoints, 0, 0.0, diverted_gb, False, 0.0, 0.0)

    endpoint_count = len(_INTERFACE_ENDPOINT_SERVICES) * az_count
    interface_monthly_cost = (
        float(interface_rate.price_usd) * endpoint_count * float(HOURS_PER_MONTH)
    )
    nat_savings = diverted_gb * float(nat_rate.price_usd)
    justified = nat_savings > interface_monthly_cost

    return EndpointPlan(
        gateway_endpoints=gateway_endpoints,
        interface_endpoints=endpoint_count if justified else 0,
        interface_endpoint_gb=diverted_gb if justified else 0.0,
        diverted_gb=diverted_gb,
        justified=justified,
        interface_monthly_cost=interface_monthly_cost,
        nat_savings=nat_savings,
    )


def _fargate_sizing(vcpu: int, instances: int) -> tuple[float, float]:
    """Same total capacity as the EC2 spec it replaces -- a pattern change,
    not a resize. Splitting the same vCPU envelope across the same instance
    count keeps the two tiers comparable on everything except the platform."""
    return float(vcpu), float(vcpu) * 2


def _tag_items(
    items: list[LineItem],
    spec: ArchitectureSpec,
    constraints: Constraints,
    tier_level: int,
) -> list[LineItem]:
    tagged: list[LineItem] = []
    avail_reason = "2-AZ high availability"
    if constraints.availability_class == "business_hours":
        avail_reason = "must not go down during business hours"
    elif constraints.availability_class == "always_on":
        avail_reason = "always-on 24/7 zero-downtime"
    elif constraints.availability_class == "regulated_dr":
        avail_reason = "regulatory compliance & disaster recovery"

    for i in items:
        why = getattr(i, "why", "") or ""
        label = i.label.lower()
        if not why:
            if "standby — second region" in label or "standby" in label:
                why = "Added because: disaster recovery warm standby in Hyderabad (ap-south-2)"
            elif "load balancer" in label or "alb" in label:
                why = f"Added because: {avail_reason} across multiple availability zones"
            elif "multi-az" in label:
                why = f"Added because: automatic database failover for {avail_reason}"
            elif "database" in label:
                why = "Added because: relational transactional data store"
            elif "fargate" in label or "compute" in label:
                why = f"Added because: application compute in 2 AZs for {avail_reason}"
            elif "nat" in label:
                why = "Added because: outbound secure egress for private subnets across 2 AZs"
            elif "monitoring" in label or "cloudwatch" in label:
                why = "Added because: operational metric observability and alarm monitoring"
            elif "threat detection" in label or "guardduty" in label:
                why = "Added because: automated threat detection and anomaly monitoring"
            elif "secrets" in label:
                why = "Added because: secure credentials and API keys in memory"
            elif "kms" in label:
                why = "Added because: customer-managed cryptographic encryption keys"
            elif "cross-region" in label:
                why = "Added because: disaster recovery cross-region copy to secondary region"
            elif "backup" in label or "vault" in label or "archived" in label:
                why = "Added because: automated point-in-time recovery and immutable backup retention"
            elif "object lock" in label:
                why = "Added because: WORM immutability protecting backups from deletion"
            elif "waf" in label:
                why = "Added because: protect application against web exploits and bot traffic"
            elif "authentication" in label or "cognito" in label:
                why = "Added because: user identity and access control"
            elif "dns" in label:
                why = "Added because: high-availability DNS routing and health checks"
            elif "tls" in label:
                why = "Added because: TLS encrypted traffic in transit"
            elif "redis" in label or "cache" in label:
                why = "Added because: in-memory cache to decouple read queries and accelerate response time"
            elif "replica" in label:
                why = "Added because: read replica to offload reporting queries from primary transactional database"
            elif "endpoint" in label:
                why = "Added because: keep private traffic off public NAT and eliminate data transfer costs"
            else:
                why = f"Added because: {avail_reason} baseline infrastructure"

        tagged.append(
            LineItem(
                label=i.label,
                sku=i.sku,
                unit=i.unit,
                unit_price=i.unit_price,
                quantity=i.quantity,
                monthly_usd=i.monthly_usd,
                caveats=i.caveats,
                why=why,
            )
        )
    return tagged


def _compute_tier_modules(
    spec: ArchitectureSpec,
    constraints: Constraints,
    level: int,
    standby_added: bool,
    budget: float,
) -> tuple[list[str], list[dict]]:
    included: list[str] = []
    omitted: list[dict] = []
    avail_cls = constraints.availability_class

    # Step 1: MOD-AVAIL-BH / MOD-AVAIL-AO
    if spec.load_balancer and spec.database_multi_az and (spec.compute_count >= 2 or spec.fargate_task_count >= 2):
        included.append("MOD-AVAIL-BH")
        if spec.nat_gateway_count >= 3 or spec.fargate_task_count >= 3:
            included.append("MOD-AVAIL-AO")
    else:
        if avail_cls in ("business_hours", "always_on", "regulated_dr"):
            omitted.append({
                "module": "MOD-AVAIL-BH",
                "name": "Business Hours Multi-AZ (2 AZs)",
                "reason": f"Omitted to fit budget of ${budget:,.0f}" if budget else "Omitted",
            })

    # Step 2: MOD-SEC-BASE (WAF, KMS, Secrets, GuardDuty)
    if spec.kms_key_count > 0 and (spec.secret_count > 0 or spec.threat_detection or spec.waf_rule_count):
        included.append("MOD-SEC-BASE")
    else:
        if level >= 2 or avail_cls in ("always_on", "regulated_dr"):
            omitted.append({
                "module": "MOD-SEC-BASE",
                "name": "Security Baseline (WAF, KMS, Secrets, GuardDuty)",
                "reason": f"Omitted to fit budget of ${budget:,.0f}" if budget and level >= 2 else "Omitted in Tier 1 entry baseline",
            })

    # Step 3: MOD-BCK-REC (Backup Vault & Cross-Region Copy)
    if bool(spec.backup_gb) and (bool(spec.backup_copy_gb) or spec.object_lock):
        included.append("MOD-BCK-REC")
    elif bool(spec.backup_gb):
        included.append("MOD-BCK-BASE")
        if level >= 3:
            omitted.append({
                "module": "MOD-BCK-REC",
                "name": "Cross-Region Backup Copy & WORM Vault",
                "reason": f"Omitted to fit budget of ${budget:,.0f}" if budget else "Single-region backup retained",
            })

    # Step 4: MOD-OBS-ALERT (CloudWatch Observability & Alerting)
    if spec.monitored_metrics > 0:
        included.append("MOD-OBS-ALERT")
    else:
        omitted.append({
            "module": "MOD-OBS-ALERT",
            "name": "Observability & Alerting (CloudWatch)",
            "reason": f"Omitted to fit budget of ${budget:,.0f}" if budget else "Optional",
        })

    # Step 5: MOD-DR-STANDBY (Disaster Recovery Warm Standby in ap-south-2)
    if standby_added:
        included.append("MOD-DR-STANDBY")
    else:
        if avail_cls in ("business_hours", "always_on", "regulated_dr"):
            omitted.append({
                "module": "MOD-DR-STANDBY",
                "name": "Disaster Recovery Warm Standby (ap-south-2)",
                "reason": f"Omitted to fit budget of ${budget:,.0f}" if budget else "Single-region deployment; secondary region standby reserved for enterprise disaster recovery",
            })

    # Step 6: MOD-GROWTH-HEAD (Performance & Growth Headroom)
    if spec.cache_vcpu is not None or spec.database_read_replicas > 0:
        included.append("MOD-GROWTH-HEAD")
    elif level == 3:
        omitted.append({
            "module": "MOD-GROWTH-HEAD",
            "name": "Performance & Growth Headroom (Redis Cache & Read Replicas)",
            "reason": f"Omitted to fit budget of ${budget:,.0f}" if budget else "Sized for current measured transaction rate",
        })

    return included, omitted


def _spec_for(
    *,
    name: str,
    constraints: Constraints,
    load: Load,
    region: str,
    instances: int,
    vcpu_per_instance: int,
    tier_level: int,
    archetype: str = "web_app",
    requires_x86: bool,
    endpoints: EndpointPlan,
    posture_resource_count: int,
    topology: TopologyDecision,
    flow_logs: bool,
) -> ArchitectureSpec:
    """One tier's spec. Every optional component traces to a filter or a
    gate, and rung 2-4 additions only ever appear at tier_level >= 2 --
    Tier 1's whole point is that it stops after rung 1."""
    high_availability = constraints.availability == "high"
    durable = constraints.durability == "high"
    # Backups are not an availability feature. "If it's down for an hour
    # nobody minds" says nothing about whether losing the data would be
    # survivable, and the previous ladder conflated the two -- suppressing
    # backups entirely whenever durability was merely `normal`. Only an
    # explicitly STATED `ephemeral` removes them now.
    ephemeral = constraints.durability == "ephemeral"
    public_simple = topology.value == PUBLIC_SIMPLE
    managed = tier_level >= 2  # Fargate + the rung 2/3 additions it buys
    #: What tier 3 buys that tier 2 does not -- and ONLY where the
    #: workload has said something matters. Surviving the loss of a whole
    #: region is worth buying for a workload that stated its data cannot
    #: be lost (durable) or that being down costs it (high availability);
    #: it is padding for an internal tool whose own description says
    #: nobody minds an hour of downtime. Being offline and losing the data
    #: are independent axes, so either one earns it.
    resilient = tier_level >= 3 and (durable or high_availability)
    storage = constraints.storage_gb or _default_storage_gb(constraints, load)
    #: Total bytes reaching users, however they get there.
    user_traffic_gb = constraints.egress_gb or _default_egress_gb(constraints, load)
    vcpu = vcpu_per_instance

    db_vcpu, db_memory_gb = _database_size_for(load.tier)

    # Performance capacity (rung 4) is never Tier 1's to buy, however the
    # load gate reads -- Tier 1's cheapness comes from omitting optional
    # things, and a cache or a replica is optional by Part 2's own ranking.
    replicas = _replica_count(load, database_vcpu=db_vcpu) if managed else 0
    cache_wanted = managed and "cache" in load.included
    # DEFECT 1. A CDN is rung 4 -- a performance nicety -- only while the
    # media it would serve is incidental. When serving media IS the
    # product, the origin is otherwise pushing terabytes itself, and the
    # CDN becomes rung 1: present in every tier including the cheapest,
    # exactly like a load balancer under availability=high.
    media_heavy = constraints.static_assets == "heavy"
    cdn_wanted = "network" in load.included and (media_heavy or managed)

    # DEFECT 2, second pair. Route the user traffic to exactly one meter:
    # the edge when a CDN is present, the origin otherwise. `egress` from
    # here on is ORIGIN egress only.
    cdn_gb = user_traffic_gb if cdn_wanted else 0.0
    egress = user_traffic_gb * ORIGIN_FILL_SHARE if cdn_wanted else user_traffic_gb
    #: What the application itself initiates outbound -- package pulls,
    #: third-party APIs, webhooks. A fraction of user traffic, never a
    #: mirror of it, and the only thing NAT actually processes.
    nat_eligible_gb = user_traffic_gb * NAT_SHARE_OF_EGRESS

    fargate_vcpu, fargate_memory = _fargate_sizing(vcpu, instances)

    resources = posture_resource_count

    return ArchitectureSpec(
        name=name,
        region=region,
        # ── compute: the Part 1 pattern change ──
        # Tier 1 is self-managed EC2 + ASG. Tier 2/3 move the same total
        # vCPU envelope onto Fargate -- a deployment-model change, not a
        # resize, which is what Part 4 requires a pattern diff to be.
        compute_count=0 if managed else instances,
        compute_vcpu=vcpu,
        compute_memory_gb=float(vcpu) * 2,
        fargate_task_count=instances if managed else 0,
        fargate_task_vcpu=fargate_vcpu if managed else 0.0,
        fargate_task_memory_gb=fargate_memory if managed else 0.0,
        fargate_arm=not requires_x86,
        arch=None if requires_x86 else "arm64",
        # Billed for the hours it runs, not for the month -- but only
        # for the archetypes whose compute genuinely stops. See
        # DUTY_CYCLED_ARCHETYPES for why a business-hours WEB app is
        # not one of them.
        compute_duty_cycle=_duty_cycle_for(archetype, constraints),
        database_vcpu=db_vcpu,
        database_memory_gb=db_memory_gb,
        # Required by availability=high; not a tier upsell -- present on
        # every tier that has stated it needs to survive a zone failure.
        database_multi_az=high_availability,
        database_arch="arm64",
        database_read_replicas=replicas,
        storage_gb=storage,
        egress_gb=egress,
        load_balancer=high_availability,
        serves_requests=True,
        # rung 4 -- same gate as cache: gated on the load model AND on
        # tier_level >= 2, so a public workload's Tier 1 still omits it.
        cdn_gb=cdn_gb,
        cdn_monthly_requests=(
            float(constraints.requests_per_day) * 30.0 if cdn_wanted else 0.0
        ),
        # rung 4 -- gated on the derived rate AND on tier_level >= 2.
        cache_vcpu=2 if cache_wanted else None,
        # Capped at the database's own memory: a cache larger than what
        # the database could itself buffer buys nothing more, whatever
        # the instance family's default size would suggest.
        cache_memory_gb=min(4.0, db_memory_gb) if cache_wanted else None,
        # DEFECT 5. Priced only where the workload stated the volume.
        emails_per_month=float(constraints.emails_per_month),
        # One enqueue + one dequeue + one delete per unit of async work,
        # which is SQS's own billing shape rather than a round number.
        #
        # Sized from whatever signal exists, and never from request rate
        # ALONE: the coaching prompt states async grading and 30,000
        # notifications but no request figure, and keying off
        # requests_per_day dropped the queue entirely -- turning "we
        # cannot size this" into "this workload has no queue", which is a
        # different and wrong claim. Whether a queue EXISTS is a
        # selection decision; how big it is, is a sizing one.
        queue_requests_per_month=(
            max(
                float(constraints.requests_per_day) * 30.0,
                float(constraints.emails_per_month),
                _QUEUE_FLOOR_UNITS,
            ) * 3.0
            if constraints.async_processing else 0.0
        ),
        notifications_per_month=float(constraints.emails_per_month),
        monitored_metrics=30,
        # WAF is exposure-driven, not a capacity upsell -- present on every
        # tier once the workload is public-facing, including Tier 1.
        waf_rule_count=3 if "waf" in load.included else None,
        # Required by durability=high, on every tier.
        # Every workload is backed up unless it stated its data is
        # disposable. What durability=high adds on top is survival of
        # losing the whole REGION -- a second copy elsewhere and
        # immutability -- not the existence of a backup at all.
        backup_gb=0.0 if ephemeral else storage,
        backup_retention_days=0 if ephemeral else (35 if durable else 7),
        # A copy in a second region is disaster recovery. durability=high
        # requires it on every tier; tier 3 buys it for everyone else,
        # because surviving the loss of a whole region is the thing that
        # actually distinguishes "the architecture to grow into" from a
        # production-ready single-region one.
        backup_copy_gb=storage if (durable or resilient) else 0.0,
        # DEFECT 8: only the changed fraction crosses each month; the
        # full dataset crosses once, at seed, and is reported as a
        # one-off rather than folded into a monthly total.
        backup_transfer_gb=(
            storage * _monthly_change_rate(constraints)
            if (durable or resilient) else 0.0
        ),
        backup_seed_gb=storage if (durable or resilient) else 0.0,
        # WORM retention: the control that makes a backup survive an
        # attacker who holds valid credentials. Required by
        # durability=high; bought at tier 3 regardless, because a backup
        # an intruder can delete is not a backup you can grow into.
        object_lock=durable or resilient,
        # Tiering cold data to archive storage. A COST optimisation, not a
        # capability, so it is always correct to apply and never gated on
        # a requirement being met.
        lifecycle_gb=storage * 0.4 if (durable or resilient) else 0.0,
        # Only a stated residency requirement earns a guardrail. Naming a
        # city tells us where the business is, not that data may never
        # leave the country -- that needs its own trigger phrase.
        region_deny_guardrail=constraints.country_lock,
        # Free gateway endpoints on every tier; interface endpoints only
        # where the NAT savings justify their own cost (see _endpoint_plan).
        gateway_endpoints=endpoints.gateway_endpoints,
        vpc_endpoints=endpoints.interface_endpoints,
        vpc_endpoint_gb=endpoints.interface_endpoint_gb,
        # public_simple: no private application subnet means nothing routes
        # through a NAT gateway to reach it -- not a smaller NAT, none at
        # all. See whichcloud.network_topology.
        nat_gateway_count=0 if public_simple else (2 if high_availability else 1),
        # DEFECT 2: a fraction of egress, not a mirror of it. Endpoints
        # divert part of even that, so the two reductions compose.
        # Endpoints divert a share of the NAT-eligible traffic, not of
        # everything -- diverting a fraction of total egress was how this
        # clamped to zero once egress stopped being NAT's mirror.
        nat_gb_processed=(
            0.0 if public_simple
            else nat_eligible_gb * (0.5 if endpoints.justified else 1.0)
        ),
        audit_logging=True,
        tls_certificate=True,
        dns_hosted_zones=1,
        kms_key_count=1,
        # DEFECT 3: flow logs are an AUDIT control, not infrastructure.
        # Unconditionally on, sized at half of egress, they were 17% of a
        # media workload's bill for a capability nothing had asked for.
        # Now gated on a compliance obligation or a stated security need
        # -- see _flow_logs_wanted.
        flowlog_gb=(egress * 0.5) if flow_logs else 0.0,
        # ── rung 2/3: bought starting Tier 2, not Tier 1 ──
        secret_count=1 if managed else 0,
        tracing_monthly_traces=1_000_000 if managed else 0,
        threat_detection=managed,
        posture_monthly_checks=(
            resources * CHECKS_PER_RESOURCE_PER_MONTH if managed else 0.0
        ),
        # Managed identity: Cognito with MFA replaces static IAM users.
        auth_monthly_active_users=float(constraints.users) if managed and constraints.users else 0.0,
    )


def _architecture_from(spec: ArchitectureSpec, region_code: str) -> Architecture:
    """The spec, in the terms the filter checks. Fargate tasks count as
    compute instances here -- the filter cares how many independent copies
    of the app are running, not which platform runs them."""
    return Architecture(
        compute_instance_count=spec.compute_count or spec.fargate_task_count,
        availability_zones=spec.nat_gateway_count or 1,
        load_balancer=spec.load_balancer,
        database_multi_az=spec.database_multi_az,
        automated_backups=bool(spec.backup_gb),
        cross_region_copy_region=(
            "ap-south-2" if spec.backup_copy_gb and region_code == "ap-south-1" else ""
        ),
        object_lock=spec.object_lock,
        regions=(region_code,) + (("ap-south-2",) if spec.backup_copy_gb else ()),
        region_deny_guardrail=spec.region_deny_guardrail,
        # Availability comes from the SERVICE when nothing is provisioned
        # by the hour. Lambda, API Gateway, SQS, DynamoDB and S3 are
        # regional services already replicated across availability zones,
        # so "how many instances, in how many zones, behind what
        # balancer" has no answer for them -- and failing the design for
        # not answering it would push it towards an always-on fleet that
        # is genuinely less available. Durability is unaffected: every
        # backup and immutability check still applies in full.
        serverless=not (spec.compute_count or spec.fargate_task_count),
    )


def _check_budget_allocation(spec: ArchitectureSpec, filter_valid: bool) -> None:
    """Part 2's hard assertion: rung 4 never ships beside a failed rung 1."""
    rung4_present = bool(spec.cache_vcpu) or spec.database_read_replicas > 0
    if rung4_present and not filter_valid:
        raise BudgetMisallocationError(
            "BUDGET_MISALLOCATION: cache/read-replica present while a "
            "rung-1 requirement is unmet "
            f"(cache={bool(spec.cache_vcpu)}, replicas={spec.database_read_replicas})"
        )


def _nat_warning(tier_name: str, est: Estimate) -> str | None:
    """WARNING, not a build failure: at trivial load a single NAT gateway
    can legitimately cost more than the compute it serves, because NAT is
    priced by the hour and compute this small is priced by the same hour
    at a lower rate. The re-check this performs is the one Part 3 actually
    wants -- confirming endpoints were added first -- rather than shrinking
    NAT gateway count, which would also drop the AZ count the availability
    filter is reading it as a proxy for."""
    nat_total = sum(
        i.monthly_usd for i in est.items
        if i.label.startswith("NAT gateway") or i.label.startswith("NAT data")
    )
    compute_total = sum(
        i.monthly_usd for i in est.items
        if i.label.startswith("Compute") or i.label.startswith("Fargate")
    )
    if nat_total and compute_total and nat_total > compute_total:
        return (
            f"NAT_DISPROPORTIONATE ({tier_name}): NAT costs "
            f"${nat_total:.2f}/mo against ${compute_total:.2f}/mo of compute. "
            "Endpoints are already in place; at this traffic level a single "
            "NAT gateway is genuinely pricier than the trivial compute it "
            "serves, which is a fact about small workloads, not a sizing bug."
        )
    return None


def _standby_spec(
    *, region: str, constraints: Constraints, requires_x86: bool,
) -> ArchitectureSpec:
    """Tier 3's multi-region pattern change: a small, always-on footprint
    in the second in-country region, kept warm enough to promote quickly.
    Deliberately minimal -- this is the "still worth running in three
    years" tier buying survival, not a second copy of Tier 2's capacity."""
    return ArchitectureSpec(
        name="tier_3_standby",
        region=region,
        compute_count=0,  # Fargate only -- ArchitectureSpec defaults this to 1.
        fargate_task_count=1,
        fargate_task_vcpu=1.0,
        fargate_task_memory_gb=2.0,
        fargate_arm=not requires_x86,
        database_vcpu=2,
        database_memory_gb=8.0,
        database_multi_az=False,
        database_arch="arm64",
        storage_gb=0.0,
        egress_gb=0.0,
        serves_requests=False,
        tls_certificate=True,
        kms_key_count=1,
        audit_logging=True,
    )


def _merge_standby(primary: Estimate, standby: Estimate) -> Estimate:
    """Fold the standby region's line items into the tier's own bill,
    labelled so they read as the second region they are, not a doubled
    primary. total_monthly is a property over items, so concatenating the
    lists is the whole merge."""
    from whichcloud.estimator import LineItem

    relabelled = [
        LineItem(
            label=f"{i.label} (standby — second region)",
            sku=i.sku, unit=i.unit, unit_price=i.unit_price,
            quantity=i.quantity, monthly_usd=i.monthly_usd,
        )
        for i in standby.items
    ]
    return Estimate(
        provider=primary.provider,
        region=primary.region,
        spec=primary.spec,
        items=[*primary.items, *relabelled],
        missing=[*primary.missing, *standby.missing],
    )


def _pattern_diff(
    prev: ArchitectureSpec | None, curr: ArchitectureSpec, *, standby_added: bool,
    capacity_before: int, capacity_after: int, capacity_rps: float,
) -> list[str]:
    """What changed vs. the tier below, each line naming the risk removed.
    Diffs the specs directly rather than re-deciding from scratch, so this
    can never claim a change that the specs themselves do not show."""
    diffs: list[str] = []
    if prev is None:
        return diffs

    if prev.compute_count and not curr.compute_count and curr.fargate_task_count:
        diffs.append(
            "Compute: self-managed EC2 + Auto Scaling → ECS on Fargate — "
            "removes unpatched-host compromise and manual patch-window "
            "downtime as risks."
        )
    if not prev.auth_monthly_active_users and curr.auth_monthly_active_users:
        diffs.append(
            "Identity: static IAM users → Cognito with MFA — removes a "
            "shared or unrotated credential as a risk."
        )
    if not prev.secret_count and curr.secret_count:
        diffs.append(
            "Secrets: environment variables → Secrets Manager with "
            "rotation — removes a credential leaking through logs as a risk."
        )
    if not prev.threat_detection and curr.threat_detection:
        diffs.append(
            "Security: GuardDuty + Security Hub switched on — removes an "
            "intrusion or misconfiguration going unnoticed as a risk."
        )
    if not prev.tracing_monthly_traces and curr.tracing_monthly_traces:
        diffs.append(
            "Observability: X-Ray tracing switched on — removes "
            "diagnosis-by-guesswork as the only option when something "
            "is slow."
        )
    if not prev.object_lock and curr.object_lock:
        diffs.append(
            "Backups: mutable → Object Lock (WORM) — removes an intruder "
            "with valid credentials deleting the backups as a risk."
        )
    if not prev.backup_copy_gb and curr.backup_copy_gb:
        diffs.append(
            "Recovery: backups in one region → a copy in a second region — "
            "removes losing the backups with the region as a risk."
        )
    if not prev.lifecycle_gb and curr.lifecycle_gb:
        diffs.append(
            "Storage: one hot class → lifecycle tiering to archive — "
            "removes paying hot rates for cold data, at the cost of "
            "slower retrieval on the archived portion."
        )
    if standby_added:
        diffs.append(
            "Topology: single-region Multi-AZ → warm standby in a second "
            "in-country region — removes a whole-region outage as a risk."
        )
    # Capacity is deliberately NOT a pattern diff any more: tiers differ by
    # architecture, and every tier is sized for the same stated peak. The
    # parameters are kept so callers need not change, and so this stays
    # able to report a capacity change if one is ever reintroduced.
    if capacity_after > capacity_before:
        diffs.append(
            f"Capacity: {capacity_before} → {capacity_after} compute units, "
            f"sized for {capacity_rps:.2f} req/sec."
        )
    return diffs


def _attach_extraction_meta(plan: Plan, meta: llm_extract.ExtractionMeta) -> None:
    """Record how the Constraints were read, on whichever plan resulted."""
    plan.extraction_reader = meta.reader
    plan.extraction_model = meta.model
    plan.extraction_cached = meta.cached
    plan.degraded = meta.degraded
    plan.degraded_reason = meta.degraded_reason
    plan.extraction_failover = meta.failover
    plan.extraction_failover_note = meta.failover_note
    plan.archetype_evidence_verdict = meta.evidence_verdict
    plan.archetype_guess = getattr(meta, "archetype_guess", "") or ""
    plan.composite_of = list(meta.composite_of)
    plan.extraction_spans = dict(meta.spans)


class IncompatibleRequirements(Exception):
    """The archetype cannot satisfy a stated requirement by construction.

    Not a defect. It is the engine noticing that two things the description
    asked for cannot both be true of the same design, which is a finding
    worth reporting rather than a crash to swallow.
    """

    def __init__(self, archetype: str, tier: str, violations: list[str]) -> None:
        self.archetype = archetype
        self.tier = tier
        self.violations = violations
        super().__init__(
            f"{archetype} {tier} was generated non-compliant: {violations}"
        )


def _conflict_plan(
    constraints: Constraints, load: Load, detected: str, evidence: str,
    violations: list[str],
) -> Plan:
    """A refusal that names the two requirements that cannot both hold.

    Shared by the two generators, because the user-visible answer should not
    depend on which one built the design. Every shape with its own service
    graph raised IncompatibleRequirements and got this; web_app, which
    predates the archetypes package and is still built by _spec_for, hit a
    bare AssertionError in the tier loop instead -- so the same unsatisfiable
    description answered 400 with the conflict named for four shapes and 500
    "Internal Server Error" for the fifth.
    """
    plan = _withheld_plan(constraints, load, detected, evidence)
    plan.archetype_note = (
        f"Recognised as {detected!r}, but two of your requirements "
        "cannot both hold in one design."
    )
    plan.withheld_reason = (
        f"A {detected} design of this estate "
        + "; ".join(violations)
        + ". Pricing is withheld rather than shown for a design that "
        "fails something you asked for. Relax one of the two -- allow "
        "the parts that must stay up to be re-architected, or accept "
        "the downtime a like-for-like move implies."
    )
    return plan


def _withheld_plan(
    constraints: Constraints, load: Load, detected: str, evidence: str,
    composite_of: list[str] | None = None,
) -> Plan:
    """Everything the engine did work out, and no price. The extraction
    and the sizing are still returned -- they are real findings, and a
    reader who can see them can tell whether the refusal is reasonable.
    What is withheld is only the number nothing has validated."""
    composite = detected == archetype_module.COMPOSITE
    state = (
        archetype_module.COMPOSITE if composite
        else archetype_module.state_for(detected)
    )
    recognised = state == archetype_module.RECOGNISED_UNPRICED
    if composite:
        note = archetype_module.composite_message(composite_of or [])
    elif recognised:
        note = (
            f"Recognised as {detected!r} ({evidence}), which this engine can "
            "name but has not yet been taught to build."
        )
    else:
        note = f"Could not classify the workload: {evidence}."
    return Plan(
        constraints=constraints,
        load=load,
        compliance=compliance_notes(constraints.country, constraints.sector),
        archetype=detected,
        archetype_state=state,
        archetype_note=note,
        archetype_requirements=archetype_module.requirements_for(detected),
        # A named shape with no way forward is a dead end. These are the
        # figures that would let it be priced, which is a more useful
        # answer than the shape's name on its own.
        pricing_questions=archetype_module.pricing_questions_for(detected),
        priced=False,
        withheld_reason=(
            archetype_module.composite_message(composite_of or []) if composite
            else RECOGNISED_UNPRICED_MESSAGE if recognised
            else WITHHELD_MESSAGE
        ),
        covered_archetypes=archetype_module.coverage(),
        coverage_summary=archetype_module.coverage_summary(),
        # Only useful when nothing was recognised. Asking a user to
        # clarify a shape we have already named correctly would be
        # busywork -- what they need there is the shape's requirements.
        # A composite prompt does not need the "what shape is this"
        # questions -- both shapes were identified. What it needs is a
        # decision about which to cost, which the message asks for.
        clarifying_questions=(
            [] if (recognised or composite)
            else list(archetype_module.CLARIFYING_QUESTIONS)
        ),
        extraction_confidence=constraints.confidence_map(),
    )


def _unread_quantity_plan(
    constraints: Constraints, load: Load, detected: str, evidence: str,
) -> Plan:
    """The answer when the description stated a figure nothing read.

    A separate state from the archetype refusals, because it is a
    different claim and has a different fix. "We have not built your
    shape" is ours to solve; "we could not read your number" is
    answerable in one sentence by the person who wrote it, and telling
    them which number is the whole of the help they need.
    """
    unparsed = list(constraints.unparsed_quantities)
    state = (
        archetype_module.state_for(detected)
        if detected != archetype_module.COMPOSITE
        else archetype_module.COMPOSITE
    )
    return Plan(
        constraints=constraints,
        load=load,
        compliance=compliance_notes(constraints.country, constraints.sector),
        archetype=detected,
        archetype_state=state,
        archetype_note=(
            f"Classified as {detected!r} ({evidence}), but not priced: a "
            "quantity in the description was not read."
        ),
        archetype_requirements=archetype_module.requirements_for(detected),
        priced=False,
        withheld_reason=quantity_audit.describe(unparsed),
        unread_quantities=unparsed,
        # The questions are the figures themselves, phrased back. Nothing
        # generic: the reader stated something specific and needs to know
        # which specific thing did not land.
        pricing_questions=[u["question"] for u in unparsed],
        covered_archetypes=archetype_module.coverage(),
        coverage_summary=archetype_module.coverage_summary(),
        clarifying_questions=[],
        extraction_confidence=constraints.confidence_map(),
    )


def _graph_plan(
    graph, constraints: Constraints, load: Load, detected: str, evidence: str,
    *, description: str, provider: str, dsn: str | None,
) -> Plan:
    """Price a shape that declares its own service graph.

    Deliberately much shorter than the web_app path, and that is the
    point rather than an omission. The web_app path decides a network
    topology, an endpoint plan and an instance count from a request rate
    -- none of which mean anything for a static site, which has no VPC,
    no private subnet and no origin fleet. Applying them anyway is how a
    brochure site acquired a NAT gateway.

    The forbidden list is enforced HERE, before anything is priced,
    rather than checked afterwards: a spec that contains what its own
    archetype forbids is a bug in the archetype, and it must fail loudly
    at the point of construction instead of reaching a user as a bill.
    """
    regions = COUNTRY_REGIONS.get(constraints.country, ("india",))
    region = regions[0]
    compliance = compliance_notes(constraints.country, constraints.sector)

    # The topology is decided per TIER (a shape can be serverless at
    # tier 1 and have instances at tier 3), so it is read off the first
    # spec below rather than guessed here.
    plan = Plan(
        constraints=constraints, load=load, compliance=compliance,
        archetype=detected,
        archetype_state=archetype_module.PRICED,
        archetype_note=f"{detected}: {evidence}",
        priced=True,
        covered_archetypes=archetype_module.coverage(),
        coverage_summary=archetype_module.coverage_summary(),
        provisional=bool(_provisional_reasons(constraints)),
        provisional_reasons=_provisional_reasons(constraints),
        extraction_confidence=constraints.confidence_map(),
        # The shape's own sizing driver, in its own terms. "40,000 page
        # views/month against 5 GB of assets" says what the bill rests on
        # in a way "0.01 req/sec" cannot.
        sizing_note=graph.sizing.describe(constraints, load),
    )

    tier_meta = [
        ("tier_1", "Cheapest that meets your requirements", 1),
        ("tier_2", "Balanced — production-ready", 2),
        ("tier_3", "The architecture to grow into", 3),
    ]

    prev_fingerprint: frozenset[str] | None = None
    for name, label, level in tier_meta:
        spec = graph.build(
            tier_level=level, constraints=constraints, load=load,
            region=region, description=description,
        )
        violations = graph.violations(spec)
        if violations:
            raise AssertionError(
                f"{detected} {name} contains components its own archetype "
                f"forbids: {violations}"
            )

        # FILTER BEFORE PRICE, exactly as the web_app path does. A design
        # that fails a STATED requirement is not a cheaper version of the
        # same thing; it is a different thing, and offering it beside two
        # compliant tiers invites picking it on price.
        verdict = check(
            _architecture_from(spec, _aws_region(region)),
            availability=constraints.availability,
            durability=constraints.durability,
            country=_country_name(constraints.country),
            country_regions=_aws_regions(
                in_country_regions(_country_name(constraints.country))
                if constraints.country_lock else ()
            ),
        )
        if not verdict.valid:
            # WAS AN AssertionError, WHICH REACHED USERS AS A BARE HTTP 500.
            #
            # The invariant is right -- a tier must never be offered beside
            # compliant ones while failing a stated requirement. What was
            # wrong is treating every way of reaching it as a programming
            # error. Some are a genuine conflict between two things the
            # DESCRIPTION asked for, and the archetype is correct to refuse:
            #
            #   "move it to the cloud before modernising anything" and "it
            #   cannot be down during working hours" is a lift-and-shift that
            #   also survives a zone failure. A 1:1 copy of the estate has one
            #   instance per source machine and no load balancer BY DESIGN --
            #   that is what lift-and-shift means -- so the compliance check
            #   reports single instance, no balancer, single-AZ database, and
            #   it is right. Silently adding a balancer would be the
            #   re-architecture the user ruled out in the same sentence.
            #
            # Raised as a typed exception so plan_from can answer with the
            # conflict named, which is a usable answer. The message keeps the
            # full diagnostic for the harness and the logs.
            raise IncompatibleRequirements(detected, name, list(verdict.violations))

        est = estimate(spec, provider, dsn=dsn)
        obj = objectives(
            multi_instance=spec.compute_count >= 2 or spec.fargate_task_count >= 2,
            multi_az_database=spec.database_multi_az,
            cross_region_copy=bool(spec.backup_copy_gb),
            warm_standby=False,
        )
        tier = Tier(
            name=name, label=label, philosophy=PHILOSOPHY[level],
            spec=spec, estimate=est,
            rto=obj["rto"], rpo=obj["rpo"],
            region_rto=obj["region_rto"], region_rpo=obj["region_rpo"],
        )
        note = graph.tier_notes.get(level, "")
        tier.pattern_diff = [note] if note else []

        # The spread is measured, not asserted. A tier that genuinely has
        # nothing more to buy says so; one that merely forgot does not get
        # to look the same.
        current = frozenset(_fingerprint_kinds(est))
        if prev_fingerprint is not None:
            spread = len(
                (current - prev_fingerprint) | (prev_fingerprint - current)
            )
            if spread < 3 and not tier.pattern_diff:
                tier.no_further_improvement = (
                    "At this workload size there is no further improvement "
                    "worth buying."
                )
        prev_fingerprint = current

        plan.tiers.append(tier)

    # Reported from what was actually built. A design made entirely of
    # regional managed services has no VPC to describe, and saying
    # `public_simple` would claim a public subnet that does not exist.
    first = plan.tiers[0].spec
    if first.compute_count or first.fargate_task_count:
        private = first.private_subnets
        plan.network_topology = PRIVATE_STANDARD if private else PUBLIC_SIMPLE
        plan.network_topology_reason = (
            "instances run in private subnets, reaching AWS services "
            + ("through a NAT gateway" if first.nat_gateway_count
               else "through VPC endpoints — no NAT gateway, because "
                    "nothing here needs general internet egress")
            if private else
            "instances run in a public subnet; nothing about this "
            "workload requires network isolation"
        )
    else:
        plan.network_topology = NO_VPC
        plan.network_topology_reason = (
            "nothing runs in a network you own — this design is regional "
            "managed services throughout, so isolation is IAM and resource "
            "policy rather than subnets, and there is no NAT gateway to buy"
        )

    # THE BIGGEST LINE, AND WHETHER ANYBODY SAID IT.
    #
    # A derived figure that sets most of the bill has to say so. The
    # batch archetype is the case that forced this: "500 GB a night" is
    # stated, but "retained for a month" is the engine's own assumption,
    # and it turns 500 GB into 15 TB -- two thirds of the total. A reader
    # who cannot see that has no way to know the number turns on a
    # retention nobody supplied.
    plan.dominant_driver_note = _graph_dominant_driver(graph, plan, constraints)

    budget = constraints.budget_monthly_usd
    if budget and plan.tiers[0].monthly_total > budget:
        plan.over_budget_note = (
            "Your requirements set a floor above your budget. Cheapest "
            "compliant design shown."
        )
    return plan


def _graph_dominant_driver(graph, plan: Plan, constraints: Constraints) -> str:
    """Name the largest line item when the figure behind it was derived.

    Silent when the biggest line rests on something the user actually
    stated -- there the number is already theirs to check.
    """
    if not plan.tiers:
        return ""
    items = plan.tiers[0].estimate.items
    if not items:
        return ""
    largest = max(items, key=lambda i: float(i.monthly_usd))
    total = float(plan.tiers[0].monthly_total) or 1.0
    share = float(largest.monthly_usd) / total
    if share < 0.35:
        return ""

    derived = [
        f for f in graph.sizing.fields if f not in constraints.stated
    ]
    # Deliberately does NOT claim which input drives which line. The
    # engine knows the sizing basis and knows what was assumed; it does
    # not know the derivative of one line item with respect to one field,
    # and asserting a link it cannot compute would be a confident wrong
    # answer about its own confidence. Naming the basis and the
    # assumptions separately is what it can actually defend.
    basis = graph.sizing.describe(constraints, plan.load)
    if derived:
        return (
            f"{largest.label} is {share:.0%} of this bill. It was sized "
            f"from: {basis}. Of that basis, "
            f"{', '.join(derived)} came from the engine's defaults rather "
            f"than from your description — confirm them before trusting "
            f"the total."
        )
    return (
        f"{largest.label} is {share:.0%} of this bill. It was sized from: "
        f"{basis} — all of it from figures you gave."
    )


def _fingerprint_kinds(est) -> set[str]:
    """Service kinds in one estimate. Imported lazily to keep
    whichcloud.fingerprint free to import plan-side types."""
    from whichcloud.fingerprint import fingerprint
    from types import SimpleNamespace

    return set(fingerprint(SimpleNamespace(estimate=est)))


def build(
    description: str,
    provider: str = "aws",
    dsn: str | None = None,
    *,
    archetype: str | None = None,
) -> Plan:
    """The whole contract, in the order the modules are meant to run.

    EXTRACTION is the only step that reads free text, and the only step
    that is not deterministic. Everything below `constraints` is pure
    computation over the object it produces -- which is why `plan_from`
    exists and why the decision layer can be tested without a model.

    `archetype` overrides classification, and exists because the composite
    refusal ends "or tell us which to cost first". Without a way to say
    which, that sentence asked the reader for something the API had no
    field for. Supplied, the named shape is costed from the constraints the
    whole description yields -- which is what picking one half of a
    two-workload description means, and is why it has to be the reader's
    choice rather than ours.
    """
    constraints, meta = llm_extract.extract(description, dsn=dsn)
    return plan_from(
        constraints, description, meta,
        archetype=archetype, provider=provider, dsn=dsn,
    )


def plan_from(
    constraints: Constraints,
    description: str = "",
    meta: llm_extract.ExtractionMeta | None = None,
    *,
    archetype: str | None = None,
    provider: str = "aws",
    dsn: str | None = None,
    _analyse: bool = True,
) -> Plan:
    """The deterministic half: Constraints in, priced tiers out.

    Split out from build() so it can be driven directly, with no model
    call and no text parsing. Given the same Constraints this returns the
    same components and the same totals, every time -- asserted at 100
    iterations in tests/test_determinism.py. `description` is still
    accepted because a handful of gates (x86, network isolation) read raw
    text; passing "" simply means those signals are absent.

    `archetype` must be supplied when calling this directly: feeding
    Constraints in bypasses classification, and defaulting the shape here
    would reintroduce exactly the silent default that classification
    exists to prevent. Omitting it yields a withheld plan, which is the
    correct answer to "price this, I won't say what it is".
    """
    meta = meta or llm_extract.ExtractionMeta(
        reader="direct", model="none",
        archetype=archetype or llm_extract.UNKNOWN,
    )
    if archetype is not None:
        meta.archetype = archetype
    if constraints.availability_class == "standard" and description:
        from whichcloud.availability import classify_availability
        cls, ev = classify_availability(description)
        if cls != "standard":
            constraints.availability_class = cls
            if cls in ("business_hours", "always_on", "regulated_dr"):
                constraints.availability = "high"
                constraints.stated.add("availability")
                constraints.evidence["availability"] = ev or f"class:{cls}"
            if cls == "regulated_dr":
                constraints.durability = "high"
                constraints.stated.add("durability")
                constraints.evidence["durability"] = "regulated_dr"
    load = build_load(constraints, description)

    # CLASSIFY BEFORE PRICING, AND REFUSE TO PRICE WHAT IS NOT COVERED.
    # The same discipline as filter-before-price one layer up: an engine
    # that only knows how to build one shape must not answer questions
    # about the other six by building that shape anyway. A refusal is a
    # usable answer; a confident bill for the wrong architecture is not.
    detected = meta.archetype
    evidence = (
        f"confidence {meta.archetype_confidence:.2f}, "
        f"{len(meta.archetype_spans)} supporting span(s)"
    )

    # A STATED QUANTITY THAT WAS NOT READ WITHHOLDS, WHATEVER THE SHAPE.
    # Checked before the archetype gate because it outranks it: knowing
    # the shape is no help when the figure that sizes it was dropped on
    # the way in. "40 virtual machines" priced as one small instance is
    # not a cheaper answer to the same question, it is an answer to a
    # different one.
    if constraints.unparsed_quantities:
        plan = _unread_quantity_plan(constraints, load, detected, evidence)
        _attach_extraction_meta(plan, meta)
        return plan

    if not archetype_module.is_priceable(detected):
        plan = _withheld_plan(
            constraints, load, detected, evidence, meta.composite_of,
        )
        _attach_extraction_meta(plan, meta)
        return plan

    # SHAPES WITH THEIR OWN SERVICE GRAPH BUILD THEMSELVES.
    #
    # web_app is still built by _spec_for below -- it predates the
    # archetypes package and moving it is a separate change with its own
    # golden totals to re-approve. Everything else declares its own
    # candidate set, sizing driver and forbidden list, and gets none of
    # the web_app-shaped decisions (topology, endpoint plan, instance
    # count from request rate) that do not apply to it. A static site has
    # no VPC to decide a topology for.
    graph = archetype_graphs.graph_for(detected)
    if graph is not None:
        try:
            plan = _graph_plan(
                graph, constraints, load, detected, evidence,
                description=description, provider=provider, dsn=dsn,
            )
        except IncompatibleRequirements as conflict:
            # Answer with the conflict named rather than a 500. Which
            # requirement to relax is the user's call, not ours -- offering a
            # design that quietly drops one is how a stated requirement
            # becomes a surprise in production.
            plan = _conflict_plan(
                constraints, load, detected, evidence, conflict.violations,
            )
        _attach_extraction_meta(plan, meta)
        return plan

    regions = COUNTRY_REGIONS.get(constraints.country, ("india",))
    region = regions[0]
    # Only enforced when the text actually locked the country -- see
    # Constraints.country_lock. A bare place name does not restrict regions.
    in_country = (
        in_country_regions(_country_name(constraints.country))
        if constraints.country_lock else ()
    )

    high_availability = constraints.availability == "high"
    durable = constraints.durability == "high"
    instances, vcpu_per_instance = _compute_shape_for(
        load.peak_rps, high_availability=high_availability
    )
    requires_x86 = _requires_x86(description, constraints)
    aws_region = _aws_region(region)
    az_count = 2 if high_availability else 1

    # Computed early because the topology decision needs it: a sector
    # obligation tagged requires_network_isolation overrides everything
    # else public_simple would otherwise qualify for.
    compliance = compliance_notes(constraints.country, constraints.sector)
    topology = decide_topology(constraints, load, description, compliance)

    endpoints = _endpoint_plan(
        egress_gb=constraints.egress_gb or _default_egress_gb(constraints, load),
        az_count=az_count, aws_region=aws_region, dsn=dsn,
        nat_present=topology.value != PUBLIC_SIMPLE,
    )
    resource_count = instances + 1  # +1 for the database instance
    flow_logs, flow_logs_why = _flow_logs_wanted(constraints, compliance, description)
    if not flow_logs:
        load.excluded_with_reason.append(
            f"VPC flow logs: not added, {flow_logs_why} — they are an audit "
            "control billed per GB of traffic, not baseline infrastructure"
        )
    provisional_reasons = _provisional_reasons(constraints)

    plan = Plan(
        constraints=constraints, load=load, compliance=compliance,
        network_topology=topology.value, network_topology_reason=topology.reason,
        archetype=detected,
        archetype_state=archetype_module.PRICED,
        archetype_note=f"{detected}: {evidence}",
        priced=True,
        covered_archetypes=archetype_module.coverage(),
        coverage_summary=archetype_module.coverage_summary(),
        # Priced, but resting on an assumption that would change the
        # architecture rather than just its size -- so the number is
        # given with the caveat attached, not withheld and not implied
        # to be firmer than it is.
        provisional=bool(provisional_reasons),
        provisional_reasons=provisional_reasons,
        extraction_confidence=constraints.confidence_map(),
    )

    tier_meta = [
        ("tier_1", "Cheapest that meets your requirements", 1),
        ("tier_2", "Balanced — production-ready", 2),
        ("tier_3", "The architecture to grow into", 3),
    ]

    prev_spec: ArchitectureSpec | None = None

    for name, label, level in tier_meta:
        # CAPACITY IS NOT A TIER. Every tier is sized for the SAME stated
        # peak, because sizing follows the requirement and the tier
        # follows the design.
        #
        # Tier 3 used to provision 3x the stated peak, and on
        # ecommerce-scale that was the ONLY thing distinguishing it from
        # tier 2: same services, same shape, +93% on the bill
        # ($1,787.54 -> $3,444.72) for three times as much of the
        # identical architecture. That is a size decision sold as a
        # design, and it is what makes three tiers one design shown
        # thrice. What tier 3 buys now is architecture the others do not
        # have -- immutable backups, a cross-region copy, archive
        # tiering, and a warm standby where the geography allows one --
        # each of which stays correct at 10x load rather than being 3x of
        # it.
        count = instances
        spec = _spec_for(
            name=name, constraints=constraints, load=load, region=region,
            instances=count, vcpu_per_instance=vcpu_per_instance,
            tier_level=level, archetype=detected,
            requires_x86=requires_x86,
            endpoints=endpoints, posture_resource_count=resource_count,
            topology=topology, flow_logs=flow_logs,
        )
        # FILTER BEFORE PRICE. A spec that fails here is never given a
        # number, because a cheap number attached to a rejected design is
        # the thing this module exists to stop producing.
        verdict = check(
            _architecture_from(spec, aws_region),
            availability=constraints.availability,
            durability=constraints.durability,
            country=_country_name(constraints.country),
            country_regions=_aws_regions(in_country),
        )
        _check_budget_allocation(spec, verdict.valid)
        if not verdict.valid:
            # Not necessarily a defect. "EU data must never leave the EU"
            # and "we cannot lose a single document edit, ever" are both
            # readable, and no single-region design satisfies the pair -- so
            # this fires on a description the engine understood perfectly.
            #
            # It was a bare AssertionError, which left plan_from with no
            # answer and reached the API as a 500 and the words "Internal
            # Server Error". The same unsatisfiable description got a 400
            # naming the conflict under every shape that has its own service
            # graph, because those raise IncompatibleRequirements and are
            # caught. Only web_app, still built by _spec_for, crashed.
            #
            # The cost of refusing here rather than asserting is that a
            # genuine generator defect now reads as a conflict instead of
            # halting. That trade is worth taking: the golden totals in
            # tests/ fail loudly on a generator that stops producing
            # compliant tiers, and no defect of ours justifies answering a
            # user with "Internal Server Error".
            plan = _conflict_plan(
                constraints, load, detected, evidence, list(verdict.violations),
            )
            _attach_extraction_meta(plan, meta)
            return plan

        est = estimate(spec, provider, dsn=dsn)

        budget = constraints.budget_monthly_usd
        avail_cls = constraints.availability_class
        dr_justified = (
            avail_cls in ("business_hours", "always_on", "regulated_dr")
            or durable
            or high_availability
        )
        standby_added = False
        if level == 3 and dr_justified and len(regions) > 1:
            standby_region = regions[1]
            standby_spec = _standby_spec(
                region=standby_region, constraints=constraints,
                requires_x86=requires_x86,
            )
            standby_est = estimate(standby_spec, provider, dsn=dsn)
            if standby_est.is_complete:
                candidate_total = float(est.total_monthly + standby_est.total_monthly)
                can_afford_standby = (
                    (candidate_total <= budget or budget == 0)
                    if (avail_cls == "regulated_dr" or (durable and constraints.sector in ("healthcare", "fintech", "banking")))
                    else (budget == 0 or (budget >= 1500 and candidate_total <= budget))
                )
                if can_afford_standby:
                    est = _merge_standby(est, standby_est)
                    standby_added = True

        est.items = _tag_items(est.items, spec, constraints, level)

        included_modules, omitted_modules = _compute_tier_modules(
            spec, constraints, level, standby_added, budget
        )

        obj = objectives(
            multi_instance=spec.compute_count >= 2 or spec.fargate_task_count >= 2,
            multi_az_database=spec.database_multi_az,
            cross_region_copy=bool(spec.backup_copy_gb),
            warm_standby=standby_added,
        )
        total_monthly_flt = float(est.total_monthly)
        tier = Tier(
            name=name, label=label, philosophy=PHILOSOPHY[level],
            spec=spec, estimate=est,
            rto=obj["rto"], rpo=obj["rpo"],
            region_rto=obj["region_rto"], region_rpo=obj["region_rpo"],
            modules_included=included_modules,
            modules_omitted=omitted_modules,
            budget_used_pct=round((total_monthly_flt / budget) * 100, 1) if budget > 0 else 0.0,
            budget_left_usd=round(max(0.0, budget - total_monthly_flt), 2) if budget > 0 else 0.0,
        )
        tier.gives_up = _gives_up(spec, load, tier_level=level, topology=topology)
        tier.committed_use_note = _committed_use_note(spec)
        if level >= 2:
            tier.justifications.update(_tier_two_justifications(constraints))

        tier.pattern_diff = _pattern_diff(
            prev_spec, spec, standby_added=standby_added,
            capacity_before=instances, capacity_after=count,
            capacity_rps=load.peak_rps * 3,
        )
        if level > 1 and not tier.pattern_diff:
            tier.no_further_improvement = (
                "At this workload size there is no further improvement "
                "worth buying."
            )

        nat_warning = _nat_warning(name, est)
        if nat_warning:
            tier.warnings.append(nat_warning)

        plan.tiers.append(tier)
        prev_spec = spec

    plan.below_requirements = _below_panel(constraints, load, region, dsn, provider)

    budget = constraints.budget_monthly_usd
    cheapest = plan.tiers[0]
    if budget and cheapest.monthly_total > budget:
        plan.over_budget_note = (
            "Your requirements set a floor above your budget. Cheapest "
            "compliant design shown."
        )
    elif budget:
        reference = plan.tiers[-1]  # Tier 3 may spend up to 100% of budget
        spare = budget - reference.monthly_total
        used_pct = (reference.monthly_total / budget) * 100
        if used_pct < 50:
            note = f"Well within budget (${spare:,.2f}/mo unallocated). You can add resilience or reserve this for growth. That is a correct result, not an error: sized for {load.peak_rps:.2f} req/sec peak."
        elif used_pct > 90:
            note = f"Uses most of your budget (${spare:,.2f}/mo left). Designed for your stated uptime needs. That is a correct result, not an error."
        else:
            note = f"Fits the budget with room to spare (${spare:,.2f}/mo left), and handles the expected peak. That is a correct result, not an error."

        if spare > 0:
            plan.unspent_budget = {
                "amount_usd": round(spare, 2),
                "used_pct": round(used_pct, 1),
                "note": note,
            }
        else:
            plan.over_budget_note = (
                f"{reference.label} is over budget by "
                f"${-spare:,.2f}. It is shown anyway, flagged, rather than "
                "quietly downgraded to fit the number."
            )
    if plan.tiers:
        plan.storage_dominates, plan.storage_note = _storage_disclosure(
            constraints, plan.tiers[0]
        )
    # The two analyses below re-price the plan, so they run only on the
    # outer call -- _analyse=False on the recursions they spawn stops the
    # obvious infinite loop, and keeps them off the determinism hot path.
    if _analyse and plan.tiers:
        # `detected`, not `archetype`. The parameter is the CALLER's optional
        # hint and build() does not use it -- it carries the classification on
        # `meta` instead -- so this passed None into every re-pricing run.
        # With no archetype and _analyse=False there is no classification step
        # to recover it, so each run hit the "not a validated pattern" refusal,
        # came back unpriced, and _reprice_total's `else 0.0` turned that into
        # a number. The result was a table headed "What moves this estimate"
        # in which every figure was $0.00, under two assumptions it was asking
        # the reader to check.
        _rank_cost_drivers(plan, constraints, load, description, detected,
                           provider, dsn)
        _run_guards(plan, constraints)
    _attach_extraction_meta(plan, meta)
    return plan


def _reprice_total(
    constraints: Constraints, overrides: dict, description: str,
    archetype: str | None, provider: str, dsn: str | None, tier_name: str,
) -> float | None:
    """The named tier's total with some constraint fields overridden.

    A whole re-run of the deterministic layer, which is the point: a
    sensitivity figure computed by scaling a line item in isolation would
    miss that a bigger dataset also grows its backup, its transfer and
    its cold tier. Only re-pricing the plan captures the knock-on.

    None when the re-run did not price that tier, NOT 0.0. It returned 0.0,
    and a plan that refused to price came back through this as a dollar
    figure -- which is how "What moves this estimate" came to show $0.00 in
    every cell. A sensitivity figure that could not be computed is missing,
    not zero; zero is a claim that the input does not affect the bill."""
    perturbed = copy.deepcopy(constraints)
    for field_name, value in overrides.items():
        setattr(perturbed, field_name, value)
    plan = plan_from(
        perturbed, description, archetype=archetype, provider=provider,
        dsn=dsn, _analyse=False,
    )
    tier = next((t for t in plan.tiers if t.name == tier_name), None)
    return tier.monthly_total if tier else None


def _rank_cost_drivers(
    plan: Plan, constraints: Constraints, load: Load, description: str,
    archetype: str | None, provider: str, dsn: str | None,
) -> None:
    """STEP 1. Each assumed sizing input, re-priced at 0.5x and 2x, ranked
    by the dollar swing between them. The recommended tier (tier_2) is
    the reference, since that is the number a reader acts on."""
    ref = next((t for t in plan.tiers if t.name == "tier_2"), plan.tiers[0])
    ref_name = ref.name
    base_total = ref.monthly_total

    # The assumed sizing knobs, with the value the engine assumed and the
    # override that scales it. Storage is perturbed as a single figure
    # (content collapsed onto content_storage_gb) so both its halves and
    # everything derived from it move together.
    targets: list[tuple[str, str, float, callable]] = []
    if constraints.storage_gb == 0:
        assumed = _default_storage_gb(constraints, load)
        targets.append((
            "storage", "shared library + per-user records", assumed,
            lambda v: {"content_storage_gb": v, "user_data_gb": 0.0},
        ))
    if constraints.egress_gb == 0:
        assumed = _default_egress_gb(constraints, load)
        targets.append((
            "egress", "monthly data served to users", assumed,
            lambda v: {"egress_gb": v},
        ))

    drivers = []
    for name, label, assumed, override in targets:
        if assumed <= 0:
            continue
        low = _reprice_total(constraints, override(assumed * 0.5), description,
                             archetype, provider, dsn, ref_name)
        high = _reprice_total(constraints, override(assumed * 2.0), description,
                              archetype, provider, dsn, ref_name)
        if low is None or high is None:
            # Omitted rather than shown as zero. A row of $0.00 under "what
            # moves this estimate" reads as "this input is free", which is a
            # stronger claim than the engine can make here.
            continue
        drivers.append({
            "field": name,
            "label": label,
            "assumed": round(assumed, 1),
            "low_total": round(low, 2),
            "high_total": round(high, 2),
            "swing": round(high - low, 2),
            "question": _QUESTIONS.get(f"{name}_gb", f"What is the {label}?"),
        })

    drivers.sort(key=lambda d: d["swing"], reverse=True)
    plan.cost_drivers = drivers

    if not drivers:
        return

    # The total as a range: everything cheap vs everything expensive.
    plan.total_low = round(
        _reprice_total(
            constraints,
            {k: v for _n, _l, a, ov in targets for k, v in ov(a * 0.5).items()},
            description, archetype, provider, dsn, ref_name,
        ), 2,
    )
    plan.total_high = round(
        _reprice_total(
            constraints,
            {k: v for _n, _l, a, ov in targets for k, v in ov(a * 2.0).items()},
            description, archetype, provider, dsn, ref_name,
        ), 2,
    )

    top = drivers[0]
    # Only shout when the driver actually dominates -- storage being the
    # top of two small assumptions is not worth a headline.
    storage_cost = sum(
        float(i.monthly_usd) for i in ref.estimate.items
        if any(i.label.startswith(p) for p in _STORAGE_LABELS)
    ) if top["field"] == "storage" else top["swing"]
    if top["field"] == "storage" and base_total > 0 and storage_cost / base_total >= 0.4:
        plan.dominant_driver_note = (
            f"Storage is ${storage_cost:,.0f} of this ${base_total:,.0f} "
            "estimate and we assumed it. Your library size changes this "
            "number more than any architecture choice here. What is it?"
        )
    elif top["swing"] > 0.2 * base_total:
        plan.dominant_driver_note = (
            f"The {top['label']} is the assumption that moves this estimate "
            f"most: from ${top['low_total']:,.0f} to ${top['high_total']:,.0f} "
            "depending on the figure. We assumed it — what is it?"
        )


def _run_guards(plan: Plan, constraints: Constraints) -> None:
    """STEP 3. Order-of-magnitude smoke alarms. Warnings, never failures:
    a genuinely storage-heavy or high-traffic workload is priceable, it
    just has to say plainly that it is unusual. Each guard names the
    quantity, the threshold, and what it actually saw."""
    guards: list[dict] = []
    ref = next((t for t in plan.tiers if t.name == "tier_2"), plan.tiers[0])
    spec = ref.spec
    total = ref.monthly_total

    # 1. No line item may quietly be most of the bill.
    for item in ref.estimate.items:
        cost = float(item.monthly_usd)
        if total > 0 and cost / total > 0.60:
            guards.append({
                "name": "LOW_CONFIDENCE_DOMINANT",
                "message": (
                    f"'{item.label}' is {100*cost/total:.0f}% of the "
                    f"${total:,.0f} total (${cost:,.0f}). One line this large "
                    "means the estimate turns on a single figure -- confirm it."
                ),
            })

    # 2. Storage from headcount alone must stay under 1 TB.
    user_derived = _user_data_gb(constraints)
    if user_derived > MAX_USER_DERIVED_GB:
        guards.append({
            "name": "USER_STORAGE_IMPLAUSIBLE",
            "message": (
                f"{user_derived:,.0f} GB derived from {constraints.users:,} "
                f"users alone exceeds the {MAX_USER_DERIVED_GB:,.0f} GB ceiling."
            ),
        })

    # 3 & 4. Backup transfer vs source storage, NAT vs egress -- the two
    # invariants defects 8 and 2 were about, restated as live smoke alarms
    # rather than test-only assertions.
    storage_cost = sum(
        float(i.monthly_usd) for i in ref.estimate.items
        if i.label.startswith("Object storage")
    )
    transfer_cost = sum(
        float(i.monthly_usd) for i in ref.estimate.items
        if i.label.startswith("Cross-region backup transfer")
    )
    if transfer_cost > storage_cost and storage_cost > 0:
        guards.append({
            "name": "TRANSFER_EXCEEDS_STORAGE",
            "message": (
                f"Monthly cross-region transfer (${transfer_cost:,.0f}) exceeds "
                f"the source storage it protects (${storage_cost:,.0f}) -- that "
                "implies copying the whole dataset every month."
            ),
        })
    if spec.egress_gb > 0 and spec.nat_gb_processed >= spec.egress_gb:
        guards.append({
            "name": "NAT_EXCEEDS_EGRESS",
            "message": (
                f"NAT-processed {spec.nat_gb_processed:,.0f} GB >= internet "
                f"egress {spec.egress_gb:,.0f} GB; NAT should carry a fraction "
                "of outbound, not a mirror of it."
            ),
        })

    # 5. Per-user egress sanity. Both meters, since a CDN moves the bytes
    # from origin egress to CDN transfer without changing the volume.
    egress_gb = spec.egress_gb + spec.cdn_gb
    if constraints.users and egress_gb / constraints.users > 100.0:
        guards.append({
            "name": "EGRESS_PER_USER_IMPLAUSIBLE",
            "message": (
                f"{egress_gb / constraints.users:,.0f} GB of egress per user "
                "per month is implausibly high; check the traffic assumption."
            ),
        })

    # 6. Cost per user, flagged for a consumer-scale workload.
    if constraints.public_facing and constraints.users >= 1000:
        per_user_cost = total / constraints.users
        if per_user_cost > 1.0:
            guards.append({
                "name": "COST_PER_USER_HIGH",
                "message": (
                    f"${per_user_cost:.2f} per user per month across "
                    f"{constraints.users:,} users. Above $1 for a consumer "
                    "workload usually means an over-sized component."
                ),
            })
        plan.guards.append({
            "name": "COST_PER_USER",
            "message": f"${per_user_cost:.2f} per user per month "
                       f"({constraints.users:,} users).",
        })

    plan.guards = guards + plan.guards


def _below_panel(constraints, load, region, dsn, provider) -> dict | None:
    """The design that fails the filter, shown apart and never priced as a tier."""
    if constraints.availability != "high" and constraints.durability != "high":
        return None

    naive = Architecture(
        compute_instance_count=1, availability_zones=1, load_balancer=False,
        database_multi_az=False, automated_backups=False, object_lock=False,
        regions=(_aws_region(region),), region_deny_guardrail=False,
    )
    in_country = (
        in_country_regions(_country_name(constraints.country))
        if constraints.country_lock else ()
    )
    verdict = check(
        naive,
        availability=constraints.availability,
        durability=constraints.durability,
        country=_country_name(constraints.country),
        country_regions=_aws_regions(in_country),
    )
    return {
        "label": "Below your stated requirements",
        "violations": verdict.violations,
        "note": (
            "Shown for comparison only. It is cheaper because it does less, "
            "not because it is better value, and it is not one of the three "
            "options above."
        ),
    }


#: Storage lines, for working out whether storage is what sets the bill.
_STORAGE_LABELS = (
    "Object storage", "Backup storage", "Cross-region backup copy",
    "Archived retention", "Database storage",
)


def _storage_disclosure(
    constraints: Constraints, tier: Tier,
) -> tuple[bool, str]:
    """Whether storage sets this bill, and whether anybody said so.

    The point is not the percentage. It is that a derived storage figure
    which happens to dominate deserves to be challenged, and a reader
    cannot challenge what the output never mentions.
    """
    total = float(tier.estimate.total_monthly)
    if total <= 0:
        return False, ""
    storage_cost = sum(
        float(i.monthly_usd) for i in tier.estimate.items
        if any(i.label.startswith(p) for p in _STORAGE_LABELS)
    )
    if storage_cost / total < 0.35:
        return False, ""

    stated = bool(
        constraints.storage_gb or constraints.content_storage_gb
        or constraints.user_data_gb
    )
    if stated:
        return False, ""
    share = 100.0 * storage_cost / total
    return True, (
        f"Storage is the largest line ({share:.0f}% of the total) and it was "
        "assumed, not stated. Tell us your library size and this number "
        f"changes. Current assumption: {_content_storage_gb(constraints):,.0f} GB "
        f"of shared content plus {_user_data_gb(constraints):,.0f} GB across "
        f"{constraints.users:,} users."
    )


def _committed_use_note(spec: ArchitectureSpec) -> str:
    """Advisory, not priced: the catalog carries on-demand rates only, so
    this is a labelled published-range caveat, never a figure looked up per
    SKU -- and it must never be added into monthly_total."""
    components = ["compute", "database"]
    if spec.cache_vcpu:
        components.append("cache")
    return (
        "available after usage stabilises: ~20-30% on "
        f"{', '.join(components)} with a 1-year AWS Savings Plan or "
        "Reserved Instance commitment (published list-price range, not "
        "looked up per SKU — not included in the total above)"
    )


def _gives_up(
    spec: ArchitectureSpec, load: Load, *, tier_level: int, topology: TopologyDecision,
) -> list[str]:
    gaps = []
    if tier_level == 1:
        gaps.append(
            "Patching, OS updates and dependency upgrades are manual — "
            "nothing here applies them for you."
        )
    if topology.value == PUBLIC_SIMPLE:
        gaps.append(
            "Application compute has a public IP. Access is controlled by "
            "security group rules rather than by network isolation. The "
            "database remains private."
        )
    if spec.database_read_replicas == 0:
        gaps.append(
            f"Reads and writes share one database; at {load.peak_rps:.2f} "
            "req/sec that is ample, but a reporting workload would contend."
        )
    if tier_level < 3:
        gaps.append(
            "Nothing here protects against a bad deployment — that needs a "
            "release process, not infrastructure."
        )
    return gaps


def _tier_two_justifications(constraints: Constraints) -> dict[str, str]:
    out = {
        "compute": (
            "moved to Fargate so patching a host is no longer a step "
            "someone has to remember"
        ),
        "secrets": (
            "credentials in environment variables leak through logs; you said "
            "the data is regulated"
        ),
        "tracing": "a slow lookup is otherwise diagnosed by guesswork",
    }
    if constraints.sector in ("healthcare", "fintech"):
        out["threat"] = (
            f"a {constraints.sector} record store is a target; detection bills "
            "per vCPU so it scales with the footprint"
        )
    return out


def _country_name(code: str) -> str:
    return {"IN": "India", "SG": "Singapore", "US": "United States",
            "IE": "Ireland", "GB": "United Kingdom"}.get(code, "")


def _aws_region(neutral: str) -> str:
    return provider_region(neutral, "aws")


def _aws_regions(neutral_keys: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(neutral_keys)
