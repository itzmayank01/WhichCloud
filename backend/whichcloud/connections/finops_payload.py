"""The FinOps payloads, built once from what a provider actually reported.

Every provider used to build its own `/api/finops/*` responses, and the
one that existed (AWS) mixed two kinds of number on one page: a headline
total from Cost Explorer, and a breakdown underneath it priced at fixed
guesses -- $8.50 per running instance, $18 per database, $0.20 per
bucket. The nodes did not sum to the total above them, and a planning
tab showed five months of history that were literal constants.

This module takes three things an adapter can honestly produce --

    facts      daily billing lines (`BillingFact`), straight off the bill
    resources  what exists, as the provider's own inventory API lists it
    findings   waste detected from that inventory, each with the basis
               its dollar figure rests on

-- and derives the live summary, the resource list, the issues and the
plan from them. So every figure on the page is either read off the bill,
or labelled as the list-price estimate it is.

The response shapes match `FinOpsLiveResponse`, `FinOpsPlanningResponse`
and the issue/resource types in the frontend exactly; the demo datasets
in `demo_data.py` are the reference for them.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional

from .models import BillingFact

#: Days in the trailing window the headline figure covers. A full month's
#: run rate rather than month-to-date: on the 2nd of the month a
#: month-to-date total is two days of spend, and set beside a monthly
#: waste figure it reads as savings worth 1,500% of the bill.
RUN_RATE_DAYS = 30

#: Past this many services, the rest are one node. Twelve nodes is the
#: most the topology panel lays out legibly.
MAX_NODES = 12

#: What a waste figure rests on. Shown on the issue, because "$40/mo" read
#: off the bill and "$40/mo" at list price are different claims.
BASIS_BILLED = "billed"
BASIS_LIST_PRICE = "list-price estimate"
BASIS_UNKNOWN = "not itemised"

_CATEGORY_KEYWORDS: list[tuple[tuple[str, ...], str]] = [
    (("database", "sql", "rds", "dynamo", "cosmos", "spanner", "bigtable",
      "firestore", "datastore", "redshift", "aurora", "postgres", "mysql",
      "documentdb", "neptune", "bigquery"), "database"),
    (("cache", "redis", "memcache", "memorystore"), "cache"),
    (("storage", "s3", "ebs", "blob", "disk", "glacier", "backup", "efs",
      "fsx", "filestore", "archive"), "storage"),
    (("network", "vpc", "bandwidth", "load balanc", "gateway", "cdn",
      "cloudfront", "dns", "route 53", "ip address", "nat", "front door",
      "egress", "interconnect", "transfer"), "networking"),
    (("monitor", "watch", "logging", "log analytics", "trail", "insights",
      "operations", "x-ray"), "monitoring"),
    (("key vault", "kms", "secret", "security", "guardduty", "defender",
      "waf", "shield", "identity", "certificate", "sentinel"), "security"),
]


def categorize(service: str) -> str:
    """One of the kinds the topology panel knows how to draw.

    A label for a figure that came off the bill, never a figure itself --
    a service this list has not heard of reads "compute", which is what
    most unrecognised line items are.
    """
    lowered = (service or "").lower()
    for keywords, kind in _CATEGORY_KEYWORDS:
        if any(k in lowered for k in keywords):
            return kind
    return "compute"


# ── what an adapter hands in ────────────────────────────────────────────


@dataclass
class Resource:
    """One thing the provider's inventory says exists.

    `monthly_usd` is None when the bill does not itemise this resource --
    which is the honest value, and different from zero. The frontend
    renders None as a dash rather than "$0.00".
    """

    id: str
    name: str
    service: str
    type: str
    region: str
    category: str = ""
    monthly_usd: Optional[float] = None
    #: idle / healthy / warning / overprovisioned -- the frontend's set.
    status: str = "healthy"
    #: None unless a metric was actually read. Nothing here reads metrics
    #: yet, so this is None everywhere -- see the module docstring.
    utilization_pct: Optional[float] = None
    tags: Dict[str, str] = field(default_factory=dict)


@dataclass
class Finding:
    """One piece of waste, and what its dollar figure rests on."""

    id: str
    title: str
    #: The service name as it appears ON THE BILL. This is what attaches
    #: the waste to a cost node, so it must match the bill's own wording
    #: ("Storage" on Azure, "Compute Engine" on GCP, "EC2 - Other" on AWS).
    bill_service: str
    #: The service as a person would name it, for the issue card.
    service: str
    category: str
    #: critical | warning | opportunity
    severity: str
    waste_monthly_usd: float
    waste_basis: str
    resource_ids: List[str]
    region: str
    description: str
    remediation: str
    #: A CLI command or Terraform change that removes the waste.
    fix: str


@dataclass
class Account:
    id: str
    name: str
    provider: str
    cloud_label: str
    cloud_logo: str
    region: str
    identity: str = ""
    #: The currency the figures are in. USD unless a provider could not
    #: give a USD figure, in which case this says what they are instead.
    currency: str = "USD"


# ── the bill, summarised ────────────────────────────────────────────────


@dataclass
class SpendSummary:
    """Everything the payloads need from the bill, in one pass over it."""

    #: Trailing `RUN_RATE_DAYS`, by service, ranked by spend.
    by_service: List[tuple[str, float]]
    run_rate: float
    #: The `RUN_RATE_DAYS` before that, or None if the bill does not reach
    #: back that far -- not zero, which would read as "spend rose from
    #: nothing".
    previous: Optional[float]
    month_to_date: float
    #: (first of month, total), oldest first, ending with the current
    #: (partial) month.
    monthly: List[tuple[date, float]]
    #: The latest day with any billed cost. Bills lag by up to a day or
    #: two; the run rate is anchored here so that lag does not read as a
    #: drop in spend.
    latest_day: Optional[date]


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _add_months(d: date, months: int) -> date:
    zero_based = d.month - 1 + months
    return date(d.year + zero_based // 12, zero_based % 12 + 1, 1)


def summarize(facts: Iterable[BillingFact], today: Optional[date] = None) -> SpendSummary:
    """Run rate, previous period, month to date and monthly history.

    Net of credits: `unblended - credit` is what the customer pays, and a
    GCP committed-use customer's whole discount arrives as a credit.
    """
    today = today or date.today()
    rows = list(facts)

    def net(f: BillingFact) -> float:
        return float(f.unblended_usd - f.credit_usd)

    latest = max((f.usage_date for f in rows if f.unblended_usd), default=None)
    anchor = min(latest or today, today)
    window_start = anchor - timedelta(days=RUN_RATE_DAYS - 1)
    previous_start = window_start - timedelta(days=RUN_RATE_DAYS)
    earliest = min((f.usage_date for f in rows), default=None)

    by_service: Dict[str, float] = defaultdict(float)
    previous_total = 0.0
    month_to_date = 0.0
    monthly: Dict[date, float] = defaultdict(float)
    this_month = _month_start(today)

    for f in rows:
        amount = net(f)
        if window_start <= f.usage_date <= anchor:
            by_service[f.service or "Other"] += amount
        elif previous_start <= f.usage_date < window_start:
            previous_total += amount
        if f.usage_date >= this_month:
            month_to_date += amount
        monthly[_month_start(f.usage_date)] += amount

    ranked = sorted(
        ((name, round(amount, 2)) for name, amount in by_service.items() if abs(amount) >= 0.005),
        key=lambda kv: kv[1],
        reverse=True,
    )

    # Months with no rows between the first and this one are real zeros
    # (the account was idle), so they are filled; months before the bill
    # starts are not, since nothing is known about them.
    history: List[tuple[date, float]] = []
    if monthly:
        cursor = min(monthly)
        while cursor <= this_month:
            history.append((cursor, round(monthly.get(cursor, 0.0), 2)))
            cursor = _add_months(cursor, 1)

    return SpendSummary(
        by_service=ranked,
        run_rate=round(sum(amount for _, amount in ranked), 2),
        previous=(
            round(previous_total, 2)
            if earliest is not None and earliest <= previous_start
            else None
        ),
        month_to_date=round(month_to_date, 2),
        monthly=history,
        latest_day=latest,
    )


# ── /api/finops/live ────────────────────────────────────────────────────


def _matches(bill_service: str, node_service: str) -> bool:
    a, b = bill_service.lower().strip(), node_service.lower().strip()
    return bool(a) and bool(b) and (a == b or a in b or b in a)


def _grade(score: int) -> str:
    for floor, grade in ((93, "A"), (85, "A-"), (78, "B+"), (70, "B"), (62, "B-"),
                         (55, "C+"), (45, "C"), (0, "D")):
        if score >= floor:
            return grade
    return "D"


def live_payload(
    account: Account,
    spend: SpendSummary,
    resources: List[Resource],
    findings: List[Finding],
    synced_at: str = "",
) -> Dict[str, Any]:
    """The `/api/finops/live` response.

    Nodes are the services on the bill, so they sum to the headline by
    construction. Waste is attached to the node whose bill service it was
    found under, and capped at that node's own spend: a finding cannot
    save more than the service it belongs to costs.
    """
    total = spend.run_rate
    shown = spend.by_service[:MAX_NODES]
    rest = spend.by_service[MAX_NODES:]

    nodes: List[Dict[str, Any]] = []
    for idx, (service, amount) in enumerate(shown):
        nodes.append({
            "id": f"svc-{idx}",
            "kind": categorize(service),
            "label": service,
            "monthly_usd": amount,
            "share": round(amount / total, 4) if total > 0 else 0.0,
            "utilization": f"Billed, last {RUN_RATE_DAYS} days",
            "waste_usd": 0.0,
            "status": "healthy",
        })
    if rest:
        other = round(sum(amount for _, amount in rest), 2)
        nodes.append({
            "id": "svc-other",
            "kind": "compute",
            "label": f"{len(rest)} other services",
            "monthly_usd": other,
            "share": round(other / total, 4) if total > 0 else 0.0,
            "utilization": f"Billed, last {RUN_RATE_DAYS} days",
            "waste_usd": 0.0,
            "status": "healthy",
        })

    for finding in findings:
        if finding.waste_monthly_usd <= 0:
            continue
        node = next(
            (n for n in nodes if _matches(finding.bill_service, n["label"])),
            None,
        )
        if node is None:
            continue
        headroom = max(0.0, node["monthly_usd"] - node["waste_usd"])
        node["waste_usd"] = round(node["waste_usd"] + min(finding.waste_monthly_usd, headroom), 2)
        node["status"] = "action_needed" if finding.severity == "critical" else (
            "warning" if node["status"] == "healthy" else node["status"]
        )
        titles = [node["alert"]] if node.get("alert") else []
        titles.append(finding.title)
        node["alert"] = "; ".join(titles)

    if not nodes:
        nodes.append({
            "id": f"{account.provider}-account-connected",
            "kind": "monitoring",
            "label": f"{account.name} (connected, no billed spend in the last {RUN_RATE_DAYS} days)",
            "monthly_usd": 0.0,
            "share": 0.0,
            "utilization": "Connected",
            "waste_usd": 0.0,
            "status": "healthy",
        })

    realizable = round(sum(n["waste_usd"] for n in nodes), 2)
    savings_pct = round((realizable / total) * 100, 1) if total > 0 else 0.0
    score = max(0, min(100, round(100 - savings_pct)))

    techniques = [
        {
            "id": f.id,
            "name": f.remediation,
            "category": f.category,
            "monthly_saving": round(f.waste_monthly_usd, 2),
            "confidence": "High" if f.waste_basis == BASIS_BILLED else "Medium",
            "description": f"{f.description} (Saving basis: {f.waste_basis}.)",
            "terraform_diff": f.fix,
        }
        for f in sorted(findings, key=lambda f: f.waste_monthly_usd, reverse=True)
    ]

    return {
        "account": {
            "id": account.id,
            "name": account.name,
            "provider": account.provider,
            "cloud_label": account.cloud_label,
            "cloud_logo": account.cloud_logo,
            "region": account.region,
            "synced_at": synced_at or "Live",
            "status": "connected",
            "resource_count": len(resources),
            "iam_user": account.identity,
            "currency": account.currency,
        },
        "summary": {
            "total_monthly_usd": total,
            # The frontend types this as a number; when the bill does not
            # reach back a full previous period, the current figure is the
            # only honest comparison (0% change) -- and `previous_known`
            # says so for anything that wants to tell the difference.
            "previous_monthly_usd": spend.previous if spend.previous is not None else total,
            "previous_known": spend.previous is not None,
            "projected_monthly_usd": round(max(0.0, total - realizable), 2),
            "realizable_savings_usd": realizable,
            "savings_percentage": savings_pct,
            "health_grade": _grade(score),
            "efficiency_score": score,
            "window_days": RUN_RATE_DAYS,
            "month_to_date_usd": spend.month_to_date,
        },
        "nodes": nodes,
        "techniques": techniques,
        "ce_services": [{"name": name, "monthly_usd": amount} for name, amount in spend.by_service],
        "raw": {},
    }


# ── /api/finops/resources and /issues ───────────────────────────────────

#: The frontend's resource categories. Anything else is drawn as compute.
_RESOURCE_CATEGORIES = {"compute", "database", "storage", "networking", "cache"}


def resources_payload(resources: List[Resource]) -> List[Dict[str, Any]]:
    out = []
    for r in resources:
        category = r.category or categorize(r.service)
        out.append({
            "id": r.id,
            "name": r.name,
            "service": r.service,
            "type": r.type,
            "category": category if category in _RESOURCE_CATEGORIES else "compute",
            "region": r.region,
            "monthly_usd": None if r.monthly_usd is None else round(r.monthly_usd, 2),
            "utilization_pct": r.utilization_pct,
            "status": r.status,
            "tags": dict(r.tags),
        })
    out.sort(key=lambda row: row["monthly_usd"] or 0.0, reverse=True)
    return out


def issues_payload(findings: List[Finding], detected_at: str = "Latest scan") -> List[Dict[str, Any]]:
    return [
        {
            "id": f.id,
            "title": f.title,
            "service": f.service,
            "category": f.category,
            "severity": f.severity,
            "waste_monthly_usd": round(f.waste_monthly_usd, 2),
            "waste_basis": f.waste_basis,
            "detected_at": detected_at,
            "resource_id": ", ".join(f.resource_ids),
            "region": f.region,
            "description": f.description,
            "remediation_summary": f.remediation,
            "terraform_fix": f.fix,
        }
        for f in sorted(findings, key=lambda f: f.waste_monthly_usd, reverse=True)
    ]


# ── /api/finops/planning ────────────────────────────────────────────────


def _nice_ceiling(value: float) -> float:
    """Round up to 1, 2 or 5 times a power of ten -- a budget someone
    would actually set, not $1,237.18."""
    if value <= 0:
        return 0.0
    magnitude = 10 ** math.floor(math.log10(value))
    for step in (1, 2, 2.5, 5, 10):
        if value <= step * magnitude:
            return float(step * magnitude)
    return float(10 * magnitude)


def planning_payload(
    account_id: str,
    spend: SpendSummary,
    resource_count: int,
    realizable_savings: float,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """Budget, month-end projection and a 12-month series, off the bill.

    History is the bill's own monthly totals -- up to the last six
    complete months. The forecast is the current run rate held flat, with
    a band as wide as the history actually varied. It deliberately does
    not bend toward "projected after fixes": that would forecast savings
    nobody has made yet.

    The budget is a suggestion (the run rate plus 20%, rounded), and says
    so in `budget_source`; the page lets the reader set their own.
    """
    today = today or date.today()
    this_month = _month_start(today)
    days_in_month = (_add_months(this_month, 1) - this_month).days
    elapsed = today.day

    complete = [(m, v) for m, v in spend.monthly if m < this_month][-6:]
    run_rate = spend.run_rate
    daily = run_rate / RUN_RATE_DAYS if RUN_RATE_DAYS else 0.0
    month_end = round(spend.month_to_date + daily * (days_in_month - elapsed), 2)

    budget = _nice_ceiling(max(run_rate, *(v for _, v in complete), 1.0) * 1.2)

    if len(complete) >= 3:
        spread = statistics.pstdev(v for _, v in complete)
    else:
        # Too little history to measure variation; a ±10% band says "about
        # this" without pretending to a precision there is no basis for.
        spread = run_rate * 0.10

    monthly_data: List[Dict[str, Any]] = [
        {"month": f"{m:%b}", "spend": v, "isForecast": False} for m, v in complete
    ]
    for i in range(12 - len(monthly_data)):
        month = _add_months(this_month, i)
        point = run_rate if i else month_end
        monthly_data.append({
            "month": f"{month:%b}",
            "spend": round(point, 2),
            "isForecast": True,
            "low": round(max(0.0, point - spread), 2),
            "high": round(point + spread, 2),
        })

    unit_economics: List[Dict[str, Any]] = [
        {
            "label": "Cost per Resource",
            "value": f"${run_rate / max(1, resource_count):,.2f}",
            "subtext": f"{resource_count} resources in the inventory",
            "trend": "neutral",
        },
        {
            "label": "Cloud Waste Ratio",
            "value": f"{(realizable_savings / run_rate * 100) if run_rate else 0:.1f}%",
            "subtext": f"${realizable_savings:,.2f}/mo found in this scan",
            "trend": "alert" if realizable_savings > 0 else "neutral",
        },
    ]
    if spend.by_service and run_rate > 0:
        top_name, top_amount = spend.by_service[0]
        unit_economics.append({
            "label": "Largest Service",
            "value": f"{top_amount / run_rate * 100:.0f}%",
            "subtext": top_name,
            "trend": "neutral",
        })
    if spend.previous:
        change = (run_rate - spend.previous) / spend.previous * 100
        unit_economics.append({
            "label": f"Change vs Previous {RUN_RATE_DAYS} Days",
            "value": f"{change:+.1f}%",
            "subtext": f"${spend.previous:,.2f} → ${run_rate:,.2f}",
            "trend": "up" if change > 0 else "down",
        })

    return {
        "budget_usd": budget,
        "budget_source": "suggested",
        "current_accrued": spend.month_to_date,
        "forecasted_total": month_end,
        "budget_utilization": round(spend.month_to_date / budget * 100) if budget else 0,
        "forecasted_utilization": round(month_end / budget * 100) if budget else 0,
        "monthly_data": monthly_data,
        "unit_economics": unit_economics,
        "account_id": account_id,
        "resource_count": resource_count,
    }
