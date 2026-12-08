"""A connected GCP billing export, read for real.

    bill        the BigQuery billing export, daily by service for six
                months (in USD, by Google's own per-row rate), and -- on the
                detailed export -- the last 30 days by resource
    inventory   Compute Engine's aggregated lists of instances, disks and
                addresses, for each project on the bill that the customer
                granted Viewer on
    findings    unattached persistent disks, reserved static IPs in use by
                nothing, and stopped VMs whose disks keep billing

Until this existed every `/api/finops/*` route answered 501 for GCP.

Inventory is optional by design. The connection only requires read on the
billing dataset; a project the customer did not grant Viewer on is
skipped and named in `inventory_skipped`, not treated as a failure -- the
bill is still real without it.

Every query runs as a BigQuery job in the CUSTOMER's project and is billed
to them. So each one filters on the export's partition column first, and
reads six months, not the whole table.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional

import httpx

from . import gcp
from .finops_payload import (
    BASIS_BILLED,
    BASIS_LIST_PRICE,
    Account,
    Finding,
    Resource,
    issues_payload,
    live_payload,
    planning_payload,
    resources_payload,
    summarize,
)
from .models import BillingFact

logger = logging.getLogger(__name__)

COMPUTE = "https://compute.googleapis.com/compute/v1"
HISTORY_MONTHS = 6

#: Projects scanned for inventory. The bill can name hundreds under one
#: billing account; the ones that cost the most are where waste matters.
MAX_PROJECTS = 10

_CACHE_TTL_SECONDS = 600.0
_CACHE: Dict[tuple[str, str], tuple[float, Dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()

#: us-central1 list prices, per GB-month, used ONLY when the export does not
#: itemise the disk (the standard export never does) and labelled as an
#: estimate wherever shown. Other regions run 10-40% higher, so these err
#: low -- an understated saving is the safe direction to be wrong in.
_DISK_LIST_USD_PER_GB = {
    "pd-standard": 0.04,
    "pd-balanced": 0.10,
    "pd-ssd": 0.17,
    "pd-extreme": 0.125,
    "hyperdisk-balanced": 0.06,
}
#: An external static IP reserved and not in use: $0.01/hour.
_IDLE_IP_MONTHLY_LIST_USD = 7.30

_DAILY_SQL = """
SELECT
  DATE(usage_start_time) AS usage_date,
  service.description AS service,
  IFNULL(project.id, '') AS project_id,
  SUM(cost / IFNULL(NULLIF(currency_conversion_rate, 0), 1)) AS cost,
  SUM(IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) c), 0)
      / IFNULL(NULLIF(currency_conversion_rate, 0), 1)) AS credits
FROM {table}
WHERE {partition}DATE(usage_start_time) >= @start
  AND DATE(usage_start_time) < @end
GROUP BY usage_date, service, project_id
"""

#: Detailed export only: `resource.global_name` does not exist on the
#: standard table, and the query is skipped (not failed) there.
_RESOURCE_SQL = """
SELECT
  resource.global_name AS global_name,
  SUM(cost / IFNULL(NULLIF(currency_conversion_rate, 0), 1)) AS cost,
  SUM(IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) c), 0)
      / IFNULL(NULLIF(currency_conversion_rate, 0), 1)) AS credits
FROM {table}
WHERE {partition}DATE(usage_start_time) >= @start
  AND DATE(usage_start_time) < @end
  AND resource.global_name IS NOT NULL
GROUP BY global_name
"""

#: Export tables are partitioned by ingestion day. A row is never exported
#: before the usage it records, so filtering partitions from the window's
#: start loses nothing -- and stops each query scanning years of export.
_PARTITION = "DATE(_PARTITIONTIME) >= @start AND "


def _date_params(start: date, end: date) -> list:
    return [
        {"name": "start", "parameterType": {"type": "DATE"}, "parameterValue": {"value": start.isoformat()}},
        {"name": "end", "parameterType": {"type": "DATE"}, "parameterValue": {"value": end.isoformat()}},
    ]


def _run(config: dict, template: str, start: date, end: date) -> List[dict]:
    """The query with the partition filter, or without it on a table that
    is not ingestion-partitioned (a copy someone made, say)."""
    table = gcp._table(config)
    params = _date_params(start, end)
    try:
        return gcp._query(config, template.format(table=table, partition=_PARTITION), params)
    except ValueError as exc:
        if "_PARTITIONTIME" not in str(exc):
            raise
        return gcp._query(config, template.format(table=table, partition=""), params)


def _float(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


# ── the bill ─────────────────────────────────────────────────────────────


def _facts(config: dict, start: date, end: date) -> List[BillingFact]:
    facts: List[BillingFact] = []
    for row in _run(config, _DAILY_SQL, start, end):
        cost = Decimal(str(_float(row.get("cost"))))
        credits = Decimal(str(_float(row.get("credits"))))
        if not cost and not credits:
            continue
        facts.append(BillingFact(
            usage_date=date.fromisoformat(str(row["usage_date"])),
            service=str(row.get("service") or ""),
            account_id=str(row.get("project_id") or ""),
            unblended_usd=cost,
            amortized_usd=cost + credits,
            blended_usd=cost,
            # Negative from Google; stored positive, as in gcp.fetch.
            credit_usd=-credits,
        ))
    return facts


def _resource_costs(config: dict, start: date, end: date) -> Dict[tuple[str, str, str], float]:
    """(project, kind, name-or-id) -> net USD, from the detailed export.

    `global_name` looks like
        //compute.googleapis.com/projects/p/zones/z/disks/1234567890
    -- with the numeric id, or sometimes the name, as the last segment --
    so both are indexed and the inventory can match on either.
    """
    if not str(config.get("table") or "").startswith("gcp_billing_export_resource_v1_"):
        return {}
    try:
        rows = _run(config, _RESOURCE_SQL, start, end)
    except ValueError as exc:
        logger.warning("GCP per-resource costs unavailable: %s", exc)
        return {}
    costs: Dict[tuple[str, str, str], float] = {}
    for row in rows:
        parts = str(row.get("global_name") or "").strip("/").split("/")
        if "projects" not in parts or len(parts) < 3:
            continue
        project = parts[parts.index("projects") + 1]
        kind, ident = parts[-2], parts[-1]
        amount = _float(row.get("cost")) + _float(row.get("credits"))
        key = (project, kind, ident)
        costs[key] = costs.get(key, 0.0) + amount
    return costs


# ── inventory ────────────────────────────────────────────────────────────


def _aggregated(token: str, project: str, collection: str) -> List[dict]:
    """Every item in one aggregated list, across zones/regions and pages."""
    items: List[dict] = []
    page_token = None
    for _ in range(20):
        params: Dict[str, Any] = {"maxResults": 500, "returnPartialSuccess": "true"}
        if page_token:
            params["pageToken"] = page_token
        response = httpx.get(
            f"{COMPUTE}/projects/{project}/aggregated/{collection}",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            timeout=30,
        )
        if response.status_code >= 400:
            try:
                message = response.json().get("error", {}).get("message", "")
            except Exception:
                message = response.text[:200]
            raise PermissionError(message or f"HTTP {response.status_code}")
        body = response.json()
        for scope, bucket in (body.get("items") or {}).items():
            for item in bucket.get(collection) or []:
                item["_scope"] = scope.split("/", 1)[-1]
                items.append(item)
        page_token = body.get("nextPageToken")
        if not page_token:
            break
    return items


def _tail(url: str) -> str:
    return str(url or "").rsplit("/", 1)[-1]


def _inventory(projects: List[str]) -> tuple[Dict[str, Dict[str, List[dict]]], Dict[str, str]]:
    token = gcp._access_token()
    found: Dict[str, Dict[str, List[dict]]] = {}
    skipped: Dict[str, str] = {}
    for project in projects:
        try:
            found[project] = {
                kind: _aggregated(token, project, kind)
                for kind in ("instances", "disks", "addresses")
            }
        except PermissionError as exc:
            skipped[project] = str(exc)
    return found, skipped


# ── findings and resources ───────────────────────────────────────────────


def _cost_of(costs, project: str, kind: str, item: dict) -> Optional[float]:
    for ident in (str(item.get("id") or ""), str(item.get("name") or "")):
        value = costs.get((project, kind, ident))
        if value is not None:
            return round(value, 2)
    return None


def _disk_list_price(disk: dict) -> float:
    rate = _DISK_LIST_USD_PER_GB.get(_tail(disk.get("type", "")), 0.04)
    return round(rate * _float(disk.get("sizeGb")), 2)


def _analyse(
    inventory: Dict[str, Dict[str, List[dict]]],
    costs: Dict[tuple[str, str, str], float],
) -> tuple[List[Resource], List[Finding]]:
    resources: List[Resource] = []
    findings: List[Finding] = []

    for project, kinds in inventory.items():
        instances = kinds.get("instances", [])
        disks = kinds.get("disks", [])
        addresses = kinds.get("addresses", [])
        stopped = {i.get("selfLink"): i for i in instances if i.get("status") in ("TERMINATED", "SUSPENDED")}

        for inst in instances:
            status = inst.get("status", "")
            resources.append(Resource(
                id=str(inst.get("selfLink") or inst.get("id") or ""),
                name=str(inst.get("name") or ""),
                service="Compute Engine",
                type=f"{_tail(inst.get('machineType', ''))} ({status.lower()})",
                region=inst.get("_scope", ""),
                category="compute",
                monthly_usd=_cost_of(costs, project, "instances", inst),
                status="idle" if status in ("TERMINATED", "SUSPENDED") else "healthy",
                tags={"project": project, **{str(k): str(v) for k, v in (inst.get("labels") or {}).items()}},
            ))

        for disk in disks:
            users = disk.get("users") or []
            billed = _cost_of(costs, project, "disks", disk)
            resources.append(Resource(
                id=str(disk.get("selfLink") or disk.get("id") or ""),
                name=str(disk.get("name") or ""),
                service="Persistent Disk",
                type=f"{_tail(disk.get('type', ''))} {disk.get('sizeGb', '?')} GB",
                region=disk.get("_scope", ""),
                category="storage",
                monthly_usd=billed,
                status="idle" if not users else "healthy",
                tags={
                    "project": project,
                    **({"attached_to": _tail(users[0])} if users else {}),
                },
            ))
            if users:
                continue
            waste = billed if billed is not None else _disk_list_price(disk)
            zone = disk.get("_scope", "").replace("zones/", "")
            findings.append(Finding(
                id=f"gcp-disk-unattached-{project}-{disk.get('name')}",
                title=f"Persistent disk {disk.get('name')} is not attached to any VM",
                bill_service="Compute Engine",
                service="Persistent Disk",
                category="Storage",
                severity="critical" if waste >= 5 else "warning",
                waste_monthly_usd=waste,
                waste_basis=BASIS_BILLED if billed is not None else BASIS_LIST_PRICE,
                resource_ids=[str(disk.get("selfLink") or disk.get("name"))],
                region=zone,
                description=(
                    f"{disk.get('name')} ({_tail(disk.get('type', ''))}, {disk.get('sizeGb', '?')} GB) in "
                    f"{project} is billed by provisioned size and has no VM using it."
                ),
                remediation=f"Snapshot {disk.get('name')} if needed, then delete it",
                fix=(
                    f"gcloud compute snapshots create {disk.get('name')}-final "
                    f"--source-disk={disk.get('name')} --source-disk-zone={zone} --project={project}\n"
                    f"gcloud compute disks delete {disk.get('name')} --zone={zone} --project={project}"
                ),
            ))

        for addr in addresses:
            in_use = addr.get("status") == "IN_USE"
            external = addr.get("addressType", "EXTERNAL") == "EXTERNAL"
            resources.append(Resource(
                id=str(addr.get("selfLink") or addr.get("id") or ""),
                name=str(addr.get("name") or ""),
                service="Static IP Address",
                type=f"{addr.get('addressType', 'EXTERNAL').lower()} {addr.get('address', '')}".strip(),
                region=addr.get("_scope", ""),
                category="networking",
                monthly_usd=_cost_of(costs, project, "addresses", addr),
                status="idle" if not in_use else "healthy",
                tags={"project": project},
            ))
            if in_use or not external:
                continue
            region = addr.get("_scope", "").replace("regions/", "")
            scope_flag = "--global" if region == "global" else f"--region={region}"
            findings.append(Finding(
                id=f"gcp-ip-reserved-{project}-{addr.get('name')}",
                title=f"Static IP {addr.get('name')} ({addr.get('address', '')}) is reserved but unused",
                bill_service="Compute Engine",
                service="Static IP Address",
                category="Networking",
                severity="warning",
                waste_monthly_usd=_IDLE_IP_MONTHLY_LIST_USD,
                waste_basis=BASIS_LIST_PRICE,
                resource_ids=[str(addr.get("selfLink") or addr.get("name"))],
                region=region,
                description=(
                    f"An external static IP that is reserved and attached to nothing bills "
                    f"$0.01/hour in {project}."
                ),
                remediation=f"Release the static IP {addr.get('name')}",
                fix=f"gcloud compute addresses delete {addr.get('name')} {scope_flag} --project={project}",
            ))

        for link, inst in stopped.items():
            owned = [d for d in disks if link in (d.get("users") or [])]
            if not owned:
                continue
            billed = [_cost_of(costs, project, "disks", d) for d in owned]
            known = all(b is not None for b in billed)
            waste = round(sum(b for b in billed if b is not None), 2) if known else round(
                sum(_disk_list_price(d) for d in owned), 2
            )
            zone = inst.get("_scope", "").replace("zones/", "")
            findings.append(Finding(
                id=f"gcp-vm-stopped-{project}-{inst.get('name')}",
                title=f"Stopped VM {inst.get('name')} still pays for {len(owned)} disk(s)",
                bill_service="Compute Engine",
                service="Compute Engine",
                category="Storage",
                severity="opportunity",
                waste_monthly_usd=waste,
                waste_basis=BASIS_BILLED if known else BASIS_LIST_PRICE,
                resource_ids=[str(d.get("selfLink") or d.get("name")) for d in owned],
                region=zone,
                description=(
                    f"{inst.get('name')} in {project} is stopped, so its vCPUs and memory are free, "
                    f"but {', '.join(str(d.get('name')) for d in owned)} keep billing. If it is "
                    "stopped for good, delete it with its disks."
                ),
                remediation=f"Delete {inst.get('name')} and its disks if it is no longer needed",
                fix=(
                    f"gcloud compute instances delete {inst.get('name')} --zone={zone} "
                    f"--delete-disks=all --project={project}"
                ),
            ))

    return resources, findings


# ── the scan, cached ─────────────────────────────────────────────────────


def invalidate_cache(project: Optional[str] = None) -> None:
    with _CACHE_LOCK:
        if project is None:
            _CACHE.clear()
        else:
            for key in [k for k in _CACHE if k[0] == project]:
                _CACHE.pop(key, None)


def scan(config: Dict[str, Any], today: Optional[date] = None) -> Dict[str, Any]:
    gcp._table(config)  # validate before spending a query on it
    key = (str(config.get("project_id") or ""), str(config.get("table") or ""))
    now = time.time()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and now - cached[0] < _CACHE_TTL_SECONDS:
            return cached[1]

    today = today or date.today()
    tomorrow = today + timedelta(days=1)
    history_start = (today.replace(day=1) - timedelta(days=31 * (HISTORY_MONTHS - 1))).replace(day=1)

    facts = _facts(config, history_start, tomorrow)
    spend = summarize(facts, today)
    costs = _resource_costs(config, today - timedelta(days=29), tomorrow)

    # The projects worth scanning are the ones on the bill, most expensive
    # first -- plus the export project itself, which is always reachable.
    by_project: Counter = Counter()
    for f in facts:
        if f.usage_date >= today - timedelta(days=29) and f.account_id:
            by_project[f.account_id] += float(f.unblended_usd)
    projects = [p for p, _ in by_project.most_common(MAX_PROJECTS)]
    export_project = str(config.get("project_id") or "")
    if export_project and export_project not in projects:
        projects = (projects + [export_project])[:MAX_PROJECTS]

    inventory, skipped = _inventory(projects) if projects else ({}, {})
    resources, findings = _analyse(inventory, costs)

    region = Counter(r.region for r in resources if r.region).most_common(1)
    account = Account(
        id=export_project,
        name=f"GCP billing export ({export_project})",
        provider="gcp",
        cloud_label="Google Cloud",
        cloud_logo="logos:google-cloud",
        region=region[0][0].split("/", 1)[-1] if region else "",
        identity=gcp.our_service_account_email(),
    )
    synced = f"BigQuery export, as of {spend.latest_day:%b %d}" if spend.latest_day else "BigQuery export"
    live = live_payload(account, spend, resources, findings, synced_at=synced)
    live["account"]["projects_scanned"] = sorted(inventory)
    if skipped:
        # Not an error: Viewer is optional. Named so the page can say which
        # projects to grant it on if the reader wants waste detection there.
        live["account"]["inventory_skipped"] = skipped

    result = {
        "live": live,
        "resources": resources_payload(resources),
        "issues": issues_payload(findings),
        "planning": planning_payload(
            export_project, spend, len(resources), live["summary"]["realizable_savings_usd"], today
        ),
        "facts": facts,
    }
    with _CACHE_LOCK:
        _CACHE[key] = (now, result)
    return result
