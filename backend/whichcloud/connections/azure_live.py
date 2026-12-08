"""A connected Azure subscription, read for real.

Three reads, all within what `Reader` + `Cost Management Reader` allow:

    bill        Cost Management, daily by service for six months, plus
                the last 30 days by resource id
    inventory   Resource Graph, one KQL query for every resource in the
                subscription -- including VM power state, which the plain
                resources list does not carry
    findings    derived from the two: waste is only reported against
                something the inventory shows exists, and priced at what
                the bill says that resource actually cost

Until this existed every `/api/finops/*` route answered 501 for Azure, so
a subscription could be connected and then showed nothing at all.

Waste detected here, and why each one is waste:

    VM stopped but not deallocated
        "Stopped" from inside the guest OS keeps the compute allocated and
        billed at the full hourly rate. Only "Stop (deallocate)" ends it.
        The single most expensive misunderstanding in Azure billing.
    unattached managed disk
        Billed by provisioned size whether or not anything mounts it.
    unassociated public IP
        A Standard public IP bills hourly from creation, attached or not.
    disks of a deallocated VM
        Deallocating stops compute; the OS and data disks keep billing.
        Reported as an opportunity, not waste: the VM may be parked on
        purpose.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional

import httpx

from . import azure
from .finops_payload import (
    BASIS_BILLED,
    BASIS_LIST_PRICE,
    BASIS_UNKNOWN,
    Account,
    Finding,
    Resource,
    live_payload,
    planning_payload,
    issues_payload,
    resources_payload,
    summarize,
)

logger = logging.getLogger(__name__)

RESOURCE_GRAPH = f"{azure.MANAGEMENT}/providers/Microsoft.ResourceGraph/resources"

#: Months of daily history read for the planning chart.
HISTORY_MONTHS = 6

#: Cost Management throttles hard (a handful of queries a minute per
#: subscription) and four tabs of the FinOps page each ask for this scan.
#: Ten minutes keeps one page visit to one scan; `sync=true` skips it.
_CACHE_TTL_SECONDS = 600.0
_CACHE: Dict[tuple[str, str, str], tuple[float, Dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()

#: A Standard SKU public IP's list price, $0.005/hour. Used only when the
#: bill does not itemise the address (it was created after the last
#: billed day), and labelled as an estimate wherever it is shown.
_PUBLIC_IP_MONTHLY_LIST_USD = 3.65

#: Only what the findings and the inventory table read. `properties` in
#: full can be megabytes for a large subscription.
_INVENTORY_KQL = """
Resources
| where type !endswith '/extensions'
| project id, name, type, location, resourceGroup, tags, managedBy,
    skuName = tostring(sku.name),
    diskState = tostring(properties.diskState),
    diskSizeGB = toint(properties.diskSizeGB),
    ipConfiguration = tostring(properties.ipConfiguration.id),
    natGateway = tostring(properties.natGateway.id),
    powerState = tostring(properties.extended.instanceView.powerState.code),
    vmSize = tostring(properties.hardwareProfile.vmSize)
"""

#: Resource type -> the name a person would use. Types not listed are
#: shown by their provider namespace, which is still accurate.
_SERVICE_NAMES = {
    "microsoft.compute/virtualmachines": ("Virtual Machines", "compute"),
    "microsoft.compute/virtualmachinescalesets": ("VM Scale Sets", "compute"),
    "microsoft.compute/disks": ("Managed Disks", "storage"),
    "microsoft.compute/snapshots": ("Disk Snapshots", "storage"),
    "microsoft.storage/storageaccounts": ("Storage Accounts", "storage"),
    "microsoft.network/publicipaddresses": ("Public IP Addresses", "networking"),
    "microsoft.network/loadbalancers": ("Load Balancers", "networking"),
    "microsoft.network/applicationgateways": ("Application Gateway", "networking"),
    "microsoft.network/virtualnetworks": ("Virtual Network", "networking"),
    "microsoft.network/natgateways": ("NAT Gateway", "networking"),
    "microsoft.network/networkinterfaces": ("Network Interfaces", "networking"),
    "microsoft.network/networksecuritygroups": ("Network Security Groups", "networking"),
    "microsoft.sql/servers/databases": ("Azure SQL Database", "database"),
    "microsoft.sql/servers": ("Azure SQL Server", "database"),
    "microsoft.dbforpostgresql/flexibleservers": ("PostgreSQL Flexible Server", "database"),
    "microsoft.dbformysql/flexibleservers": ("MySQL Flexible Server", "database"),
    "microsoft.documentdb/databaseaccounts": ("Cosmos DB", "database"),
    "microsoft.cache/redis": ("Azure Cache for Redis", "cache"),
    "microsoft.containerservice/managedclusters": ("Azure Kubernetes Service", "compute"),
    "microsoft.web/sites": ("App Service", "compute"),
    "microsoft.web/serverfarms": ("App Service Plan", "compute"),
    "microsoft.containerregistry/registries": ("Container Registry", "compute"),
    "microsoft.app/containerapps": ("Container Apps", "compute"),
    "microsoft.keyvault/vaults": ("Key Vault", "security"),
    "microsoft.operationalinsights/workspaces": ("Log Analytics", "monitoring"),
    "microsoft.insights/components": ("Application Insights", "monitoring"),
}


def _service_for(resource_type: str) -> tuple[str, str]:
    known = _SERVICE_NAMES.get(resource_type.lower())
    if known:
        return known
    namespace, _, kind = resource_type.partition("/")
    return f"{namespace.replace('Microsoft.', '').replace('microsoft.', '')} {kind}".strip(), ""


# ── reads ────────────────────────────────────────────────────────────────


def _inventory(token: str, subscription: str) -> List[Dict[str, Any]]:
    """Every resource in the subscription, through Resource Graph's pages."""
    rows: List[Dict[str, Any]] = []
    skip_token: Optional[str] = None
    for _ in range(50):
        options: Dict[str, Any] = {"$top": 1000, "resultFormat": "objectArray"}
        if skip_token:
            options["$skipToken"] = skip_token
        response = httpx.post(
            RESOURCE_GRAPH,
            headers={"Authorization": f"Bearer {token}"},
            params={"api-version": "2022-10-01"},
            json={"subscriptions": [subscription], "query": _INVENTORY_KQL, "options": options},
            timeout=azure._TIMEOUT,
        )
        if response.status_code >= 400:
            raise PermissionError(azure._explain(response, subscription))
        body = response.json()
        data = body.get("data") or []
        if isinstance(data, dict):  # the "table" format, if a proxy rewrote it
            columns = [c.get("name") for c in data.get("columns") or []]
            data = [dict(zip(columns, r)) for r in data.get("rows") or []]
        rows.extend(data)
        skip_token = body.get("$skipToken")
        if not skip_token:
            break
    return rows


def _money(value: Optional[Decimal]) -> Optional[float]:
    return None if value is None else round(float(value), 2)


# ── findings ─────────────────────────────────────────────────────────────


def _findings(
    rows: List[Dict[str, Any]],
    costs: Dict[str, Decimal],
    subscription: str,
) -> List[Finding]:
    findings: List[Finding] = []

    def billed(resource_id: str) -> Optional[Decimal]:
        return costs.get(resource_id.lower())

    vms = {r["id"].lower(): r for r in rows if str(r.get("type", "")).lower() == "microsoft.compute/virtualmachines"}
    disks = [r for r in rows if str(r.get("type", "")).lower() == "microsoft.compute/disks"]

    # 1. Stopped, not deallocated: still paying for the compute.
    stopped = [vm for vm in vms.values() if (vm.get("powerState") or "").lower() == "powerstate/stopped"]
    for vm in stopped:
        cost = billed(vm["id"])
        findings.append(Finding(
            id=f"azure-vm-stopped-{vm['name']}",
            title=f"VM {vm['name']} is stopped but not deallocated, so its compute is still billed",
            bill_service="Virtual Machines",
            service="Virtual Machines",
            category="Compute",
            severity="critical",
            waste_monthly_usd=_money(cost) or 0.0,
            waste_basis=BASIS_BILLED if cost is not None else BASIS_UNKNOWN,
            resource_ids=[vm["id"]],
            region=vm.get("location", ""),
            description=(
                f"{vm['name']} ({vm.get('vmSize') or 'unknown size'}) was shut down from inside "
                "the guest OS. Azure keeps the hardware allocated and bills the full hourly "
                "rate until the VM is deallocated."
                + (f" It cost ${float(cost):,.2f} over the last 30 days." if cost is not None else "")
            ),
            remediation=f"Deallocate {vm['name']} (Stop in the portal, or the command below)",
            fix=(
                f"az vm deallocate --resource-group {vm.get('resourceGroup', '<rg>')} "
                f"--name {vm['name']} --subscription {subscription}"
            ),
        ))

    # 2. Unattached managed disks.
    for disk in disks:
        if (disk.get("diskState") or "").lower() != "unattached":
            continue
        cost = billed(disk["id"])
        findings.append(Finding(
            id=f"azure-disk-unattached-{disk['name']}",
            title=f"Managed disk {disk['name']} is not attached to anything",
            bill_service="Storage",
            service="Managed Disks",
            category="Storage",
            severity="critical" if (cost or 0) >= 5 else "warning",
            waste_monthly_usd=_money(cost) or 0.0,
            waste_basis=BASIS_BILLED if cost is not None else BASIS_UNKNOWN,
            resource_ids=[disk["id"]],
            region=disk.get("location", ""),
            description=(
                f"{disk['name']} ({disk.get('diskSizeGB') or '?'} GB, {disk.get('skuName') or 'unknown tier'}) "
                "is billed by provisioned size whether or not a VM uses it."
                + (f" It cost ${float(cost):,.2f} over the last 30 days." if cost is not None else "")
            ),
            remediation=f"Snapshot {disk['name']} if it is needed, then delete the disk",
            fix=(
                f"az snapshot create --resource-group {disk.get('resourceGroup', '<rg>')} "
                f"--name {disk['name']}-final --source {disk['id']}\n"
                f"az disk delete --ids {disk['id']} --yes"
            ),
        ))

    # 3. Public IPs that point at nothing.
    for ip in rows:
        if str(ip.get("type", "")).lower() != "microsoft.network/publicipaddresses":
            continue
        if ip.get("ipConfiguration") or ip.get("natGateway"):
            continue
        cost = billed(ip["id"])
        standard = (ip.get("skuName") or "").lower() == "standard"
        if cost is None and not standard:
            continue  # a Basic dynamic IP with no address bills nothing
        waste = _money(cost) if cost is not None else _PUBLIC_IP_MONTHLY_LIST_USD
        findings.append(Finding(
            id=f"azure-ip-unassociated-{ip['name']}",
            title=f"Public IP {ip['name']} is not associated with any resource",
            bill_service="Virtual Network",
            service="Public IP Addresses",
            category="Networking",
            severity="warning",
            waste_monthly_usd=waste or 0.0,
            waste_basis=BASIS_BILLED if cost is not None else BASIS_LIST_PRICE,
            resource_ids=[ip["id"]],
            region=ip.get("location", ""),
            description=(
                f"{ip['name']} is a {ip.get('skuName') or 'Standard'} public IP with no network "
                "interface, load balancer or NAT gateway behind it. Standard IPs bill hourly "
                "from the moment they are created."
            ),
            remediation=f"Delete the unused public IP {ip['name']}",
            fix=f"az network public-ip delete --ids {ip['id']}",
        ))

    # 4. Disks still billing for a VM that has been deallocated.
    parked: Dict[str, List[Dict[str, Any]]] = {}
    for disk in disks:
        owner = (disk.get("managedBy") or "").lower()
        vm = vms.get(owner)
        if vm and (vm.get("powerState") or "").lower() == "powerstate/deallocated":
            parked.setdefault(owner, []).append(disk)
    for owner, owned in parked.items():
        vm = vms[owner]
        known = [billed(d["id"]) for d in owned]
        cost = sum((c for c in known if c is not None), Decimal(0)) if any(c is not None for c in known) else None
        findings.append(Finding(
            id=f"azure-vm-parked-{vm['name']}",
            title=f"Deallocated VM {vm['name']} still pays for {len(owned)} disk(s)",
            bill_service="Storage",
            service="Managed Disks",
            category="Storage",
            severity="opportunity",
            waste_monthly_usd=_money(cost) or 0.0,
            waste_basis=BASIS_BILLED if cost is not None else BASIS_UNKNOWN,
            resource_ids=[d["id"] for d in owned],
            region=vm.get("location", ""),
            description=(
                f"{vm['name']} is deallocated, so its compute is free, but "
                f"{', '.join(d['name'] for d in owned)} keep billing. If the VM is parked for "
                "good, delete it with its disks; if it is parked for a while, a snapshot is "
                "cheaper than a Premium disk."
            ),
            remediation=f"Delete {vm['name']} and its disks if it is no longer needed",
            fix=(
                f"az vm delete --ids {vm['id']} --yes\n"
                + "\n".join(f"az disk delete --ids {d['id']} --yes" for d in owned)
            ),
        ))

    return findings


def _resources(rows: List[Dict[str, Any]], costs: Dict[str, Decimal]) -> List[Resource]:
    out: List[Resource] = []
    for r in rows:
        resource_type = str(r.get("type") or "")
        service, category = _service_for(resource_type)
        power = (r.get("powerState") or "").lower()
        status = "healthy"
        if power in ("powerstate/stopped", "powerstate/deallocated"):
            status = "idle"
        elif (r.get("diskState") or "").lower() == "unattached":
            status = "idle"
        elif resource_type.lower() == "microsoft.network/publicipaddresses" and not (
            r.get("ipConfiguration") or r.get("natGateway")
        ):
            status = "idle"

        detail = r.get("vmSize") or r.get("skuName") or ""
        if r.get("diskSizeGB"):
            detail = f"{detail} {r['diskSizeGB']} GB".strip()
        if power:
            detail = f"{detail} ({power.replace('powerstate/', '')})".strip()

        tags = {str(k): str(v) for k, v in (r.get("tags") or {}).items()}
        tags.setdefault("resource_group", str(r.get("resourceGroup") or ""))
        if r.get("managedBy"):
            tags["attached_to"] = str(r["managedBy"]).rsplit("/", 1)[-1]

        out.append(Resource(
            id=str(r.get("id") or ""),
            name=str(r.get("name") or ""),
            service=service,
            type=detail or resource_type,
            region=str(r.get("location") or ""),
            category=category,
            monthly_usd=_money(costs.get(str(r.get("id") or "").lower())),
            status=status,
            tags=tags,
        ))
    return out


# ── the scan, cached ─────────────────────────────────────────────────────


def invalidate_cache(subscription: Optional[str] = None) -> None:
    with _CACHE_LOCK:
        if subscription is None:
            _CACHE.clear()
        else:
            for key in [k for k in _CACHE if k[0] == subscription]:
                _CACHE.pop(key, None)


def scan(config: Dict[str, Any], secret: str, today: Optional[date] = None) -> Dict[str, Any]:
    """Everything the four FinOps routes need, from one pass.

    Keyed by (subscription, client id) so two people who connected the same
    subscription through different service principals never share a
    result -- each sees what their own principal is allowed to see.
    """
    credentials = dict(config)
    if secret:
        credentials["client_secret"] = secret
    tenant, client_id, client_secret, subscription = azure._credentials(credentials)
    if not all((tenant, client_id, client_secret, subscription)):
        raise ValueError("This Azure connection is missing credentials; reconnect it.")

    # The secret's digest too: a cached result is served before Azure is
    # asked anything, so without it a rotated or revoked secret would keep
    # reading for the life of the cache entry.
    key = (subscription, client_id, hashlib.sha256(client_secret.encode()).hexdigest()[:16])
    now = time.time()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and now - cached[0] < _CACHE_TTL_SECONDS:
            return cached[1]

    today = today or date.today()
    token = azure._token(tenant, client_id, client_secret)

    history_start = (today.replace(day=1) - timedelta(days=31 * (HISTORY_MONTHS - 1))).replace(day=1)
    # Amortised is skipped here: the live page shows what was billed, and
    # the second query would double the calls against a tight throttle.
    facts, currency = azure.query_costs(token, subscription, history_start, today, amortised=False)

    try:
        costs, cost_currency = azure.resource_costs(token, subscription, today - timedelta(days=29), today)
        if cost_currency != currency:
            costs = {}
    except PermissionError as exc:
        logger.warning("Azure per-resource costs unavailable for %s: %s", subscription, exc)
        costs = {}

    try:
        rows = _inventory(token, subscription)
        inventory_error = ""
    except PermissionError as exc:
        # The bill is still worth showing without an inventory: the cost
        # breakdown is real, only the waste detection is missing.
        logger.warning("Azure inventory unavailable for %s: %s", subscription, exc)
        rows, inventory_error = [], str(exc)

    spend = summarize(facts, today)
    findings = _findings(rows, costs, subscription)
    resources = _resources(rows, costs)
    region = Counter(r.region for r in resources if r.region).most_common(1)
    display_name = str(config.get("subscription_name") or "") or f"Azure subscription {subscription}"

    account = Account(
        id=subscription,
        name=display_name,
        provider="azure",
        cloud_label="Microsoft Azure",
        cloud_logo="logos:microsoft-azure",
        region=region[0][0] if region else "",
        identity=f"service principal {client_id}",
        currency=currency,
    )
    synced = f"Cost Management, as of {spend.latest_day:%b %d}" if spend.latest_day else "Cost Management"

    live = live_payload(account, spend, resources, findings, synced_at=synced)
    if inventory_error:
        live["account"]["inventory_error"] = inventory_error

    result = {
        "live": live,
        "resources": resources_payload(resources),
        "issues": issues_payload(findings),
        "planning": planning_payload(
            subscription, spend, len(resources), live["summary"]["realizable_savings_usd"], today
        ),
        "facts": facts,
        "currency": currency,
    }
    with _CACHE_LOCK:
        _CACHE[key] = (now, result)
    return result
