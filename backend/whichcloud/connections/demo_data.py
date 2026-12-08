"""Sample FinOps datasets for `?account_id=demo`, one per provider.

Why this exists, and why it is not the same thing as the invented numbers
removed elsewhere in this codebase:

`/api/finops/*` refuses every provider but AWS with a 501, on the grounds
that "a cost report made of invented money is worse than no cost report".
That rule is about a **connected account** -- a page that claims to be
reading your bill and is not. Demo mode makes the opposite promise: the
account is literally named "demo", every dataset here says Sample in the
account name and the sync field, and nothing in it is reached unless the
caller asked for `account_id=demo` by name.

The 501 for a real account is untouched. Connecting Azure, GCP or GitHub
still reports honestly that live billing for them is not wired up.

Shapes match `connections/aws_live.demo_aws_account()` exactly, because
the frontend types (`FinOpsLiveResponse`, `FinOpsNode`, `FinOpsTechnique`
in lib/api.ts) are shared across providers -- a demo that drifts from
that shape renders as a blank panel rather than an error, which is the
failure mode hardest to notice.

Numbers are internally consistent on purpose: `nodes[].monthly_usd` sums
to `summary.total_monthly_usd`, `share` is that node's fraction of the
total, and `nodes[].waste_usd` sums to `realizable_savings_usd`. A demo
whose own totals disagree teaches a reader to distrust the real view,
and `tests/test_finops_demo_providers.py` asserts all three.
"""

from __future__ import annotations

from typing import Any, Dict, List

#: Providers with a demo dataset. AWS is served from `aws_live` so the
#: existing dataset stays the single source for it.
DEMO_PROVIDERS = ("aws", "azure", "gcp", "github")


def _finish(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Derive the fields that must agree with the node list.

    Computed rather than typed in, so a later edit to a node price cannot
    leave `share` or the totals quietly describing the old numbers.
    """
    nodes: List[Dict[str, Any]] = payload["nodes"]
    total = round(sum(n["monthly_usd"] for n in nodes), 2)
    waste = round(sum(n["waste_usd"] for n in nodes), 2)

    for node in nodes:
        node["share"] = round(node["monthly_usd"] / total, 4) if total else 0.0

    summary = payload["summary"]
    summary["total_monthly_usd"] = total
    summary["realizable_savings_usd"] = waste
    summary["projected_monthly_usd"] = round(total - waste, 2)
    summary["savings_percentage"] = round((waste / total) * 100, 1) if total else 0.0

    payload["account"]["resource_count"] = len(nodes)
    payload["ce_services"] = [
        {"name": n["label"], "monthly_usd": n["monthly_usd"]} for n in nodes
    ]
    payload.setdefault("raw", {})
    return payload


# ── Azure ────────────────────────────────────────────────────────────────


def _azure() -> Dict[str, Any]:
    return _finish({
        "account": {
            "id": "demo",
            "name": "Demo Azure Subscription (Sample Data)",
            "provider": "azure",
            "cloud_label": "Microsoft Azure (Demo)",
            "cloud_logo": "logos:microsoft-azure",
            "region": "eastus",
            "synced_at": "Sample Demo Dataset",
            "status": "connected",
            "resource_count": 0,
            "iam_user": "demo-reader",
        },
        "summary": {
            "total_monthly_usd": 0.0,
            "previous_monthly_usd": 1032.40,
            "projected_monthly_usd": 0.0,
            "realizable_savings_usd": 0.0,
            "savings_percentage": 0.0,
            "health_grade": "C+",
            "efficiency_score": 64,
        },
        "nodes": [
            {
                "id": "aks-prod",
                "kind": "compute",
                "label": "Azure Kubernetes Service (4x Standard_D4ds_v5)",
                "monthly_usd": 420.80,
                "share": 0.0,
                "utilization": "28% avg CPU",
                "waste_usd": 148.00,
                "status": "action_needed",
                "alert": "Node pool sized for a peak that has not occurred in 90 days ($148.00/mo)",
            },
            {
                "id": "sql-prod",
                "kind": "database",
                "label": "Azure SQL Database (Business Critical, 4 vCore)",
                "monthly_usd": 318.60,
                "share": 0.0,
                "utilization": "38% DTU",
                "waste_usd": 96.00,
                "status": "warning",
                "alert": "Business Critical tier buys zone redundancy this workload does not use ($96.00/mo)",
            },
            {
                "id": "blob-storage",
                "kind": "storage",
                "label": "Azure Blob Storage (Hot tier, 1.4 TB)",
                "monthly_usd": 112.40,
                "share": 0.0,
                "utilization": "Hot tier, 61% cold objects",
                "waste_usd": 38.50,
                "status": "action_needed",
                "alert": "No lifecycle rule; 61% of objects untouched for 30+ days ($38.50/mo)",
            },
            {
                "id": "app-gateway",
                "kind": "network",
                "label": "Application Gateway v2 (WAF enabled)",
                "monthly_usd": 96.20,
                "share": 0.0,
                "utilization": "12% capacity units",
                "waste_usd": 0.0,
                "status": "healthy",
            },
            {
                "id": "monitor",
                "kind": "observability",
                "label": "Azure Monitor + Log Analytics (180 GB ingest)",
                "monthly_usd": 64.30,
                "share": 0.0,
                "utilization": "180 GB/mo ingest",
                "waste_usd": 21.00,
                "status": "warning",
                "alert": "Verbose diagnostic settings on non-prod resources ($21.00/mo)",
            },
        ],
        "techniques": [
            {
                "id": "azure-aks-rightsize",
                "name": "Right-size the AKS node pool and enable the cluster autoscaler",
                "category": "Compute Optimization",
                "monthly_saving": 148.00,
                "confidence": "High",
                "description": (
                    "Four D4ds_v5 nodes hold a steady 28% CPU. Drop to two and let the "
                    "autoscaler add capacity on demand instead of paying for it idle."
                ),
                "terraform_diff": (
                    'resource "azurerm_kubernetes_cluster_node_pool" "prod" {\n'
                    '-  node_count            = 4\n'
                    '+  enable_auto_scaling   = true\n'
                    '+  min_count             = 2\n'
                    '+  max_count             = 4\n'
                    '}'
                ),
            },
            {
                "id": "azure-sql-tier",
                "name": "Move Azure SQL from Business Critical to General Purpose",
                "category": "Database Tiering",
                "monthly_saving": 96.00,
                "confidence": "Medium",
                "description": (
                    "Business Critical buys local SSD and zone redundancy. At 38% DTU with "
                    "no zone-failover requirement recorded, General Purpose covers it."
                ),
                "terraform_diff": (
                    'resource "azurerm_mssql_database" "core" {\n'
                    '-  sku_name = "BC_Gen5_4"\n'
                    '+  sku_name = "GP_Gen5_4"\n'
                    '}'
                ),
            },
            {
                "id": "azure-blob-lifecycle",
                "name": "Add a Blob Storage lifecycle rule to Cool and Archive",
                "category": "Storage Tiering",
                "monthly_saving": 38.50,
                "confidence": "High",
                "description": (
                    "61% of blobs have not been read in 30 days and are billed at Hot "
                    "rates. Tier them to Cool at 30 days and Archive at 120."
                ),
                "terraform_diff": (
                    'resource "azurerm_storage_management_policy" "lifecycle" {\n'
                    '+  rule {\n'
                    '+    name = "tier-cold-objects"\n'
                    '+    actions { base_blob { tier_to_cool_after_days_since_modification_greater_than = 30 } }\n'
                    '+  }\n'
                    '}'
                ),
            },
            {
                "id": "azure-monitor-scope",
                "name": "Scope diagnostic settings to production only",
                "category": "Observability",
                "monthly_saving": 21.00,
                "confidence": "High",
                "description": (
                    "Dev and staging resources ship verbose logs into the same Log "
                    "Analytics workspace at $2.30/GB ingested."
                ),
                "terraform_diff": (
                    'resource "azurerm_monitor_diagnostic_setting" "staging" {\n'
                    '-  enabled_log { category_group = "allLogs" }\n'
                    '+  enabled_log { category_group = "audit" }\n'
                    '}'
                ),
            },
        ],
    })


# ── Google Cloud ─────────────────────────────────────────────────────────


def _gcp() -> Dict[str, Any]:
    return _finish({
        "account": {
            "id": "demo",
            "name": "Demo GCP Project (Sample Data)",
            "provider": "gcp",
            "cloud_label": "Google Cloud (Demo)",
            "cloud_logo": "logos:google-cloud",
            "region": "us-central1",
            "synced_at": "Sample Demo Dataset",
            "status": "connected",
            "resource_count": 0,
            "iam_user": "demo-viewer@demo.iam.gserviceaccount.com",
        },
        "summary": {
            "total_monthly_usd": 0.0,
            "previous_monthly_usd": 731.80,
            "projected_monthly_usd": 0.0,
            "realizable_savings_usd": 0.0,
            "savings_percentage": 0.0,
            "health_grade": "B",
            "efficiency_score": 71,
        },
        "nodes": [
            {
                "id": "gke-prod",
                "kind": "compute",
                "label": "GKE Standard (3x n2-standard-4)",
                "monthly_usd": 294.60,
                "share": 0.0,
                "utilization": "33% avg CPU",
                "waste_usd": 88.00,
                "status": "action_needed",
                "alert": "No committed-use discount on a fleet that has run 11 months ($88.00/mo)",
            },
            {
                "id": "cloudsql",
                "kind": "database",
                "label": "Cloud SQL for PostgreSQL (db-custom-4-16384, HA)",
                "monthly_usd": 211.40,
                "share": 0.0,
                "utilization": "44% CPU",
                "waste_usd": 0.0,
                "status": "healthy",
            },
            {
                "id": "gcs",
                "kind": "storage",
                "label": "Cloud Storage (Standard, 2.1 TB)",
                "monthly_usd": 84.20,
                "share": 0.0,
                "utilization": "Standard class",
                "waste_usd": 31.00,
                "status": "warning",
                "alert": "No Autoclass; archival objects billed at Standard rates ($31.00/mo)",
            },
            {
                "id": "bigquery",
                "kind": "analytics",
                "label": "BigQuery (on-demand, 14 TB scanned)",
                "monthly_usd": 70.00,
                "share": 0.0,
                "utilization": "14 TB/mo scanned",
                "waste_usd": 26.50,
                "status": "action_needed",
                "alert": "Three scheduled queries re-scan unpartitioned tables daily ($26.50/mo)",
            },
            {
                "id": "nat",
                "kind": "network",
                "label": "Cloud NAT + egress (us-central1)",
                "monthly_usd": 48.90,
                "share": 0.0,
                "utilization": "310 GB egress",
                "waste_usd": 0.0,
                "status": "healthy",
            },
        ],
        "techniques": [
            {
                "id": "gcp-cud",
                "name": "Buy a 1-year committed use discount for the GKE fleet",
                "category": "Commitment",
                "monthly_saving": 88.00,
                "confidence": "High",
                "description": (
                    "The node pool has run continuously for 11 months at a steady size. "
                    "A 1-year CUD on n2 vCPU and memory cuts the rate roughly 37%."
                ),
                "terraform_diff": (
                    'resource "google_compute_region_commitment" "n2_1yr" {\n'
                    '+  plan = "TWELVE_MONTH"\n'
                    '+  resources { type = "VCPU"   amount = "12" }\n'
                    '+  resources { type = "MEMORY" amount = "48" }\n'
                    '}'
                ),
            },
            {
                "id": "gcp-bq-partition",
                "name": "Partition and cluster the tables the scheduled queries scan",
                "category": "Analytics",
                "monthly_saving": 26.50,
                "confidence": "High",
                "description": (
                    "Three daily queries scan whole unpartitioned tables. Partitioning on "
                    "event date cuts the bytes billed to the days actually requested."
                ),
                "terraform_diff": (
                    'resource "google_bigquery_table" "events" {\n'
                    '+  time_partitioning { type = "DAY" field = "event_date" }\n'
                    '+  clustering = ["customer_id"]\n'
                    '}'
                ),
            },
            {
                "id": "gcp-autoclass",
                "name": "Enable Autoclass on the Cloud Storage bucket",
                "category": "Storage Tiering",
                "monthly_saving": 31.00,
                "confidence": "High",
                "description": (
                    "Autoclass moves objects between Standard, Nearline, Coldline and "
                    "Archive on access patterns, with no early-deletion charges."
                ),
                "terraform_diff": (
                    'resource "google_storage_bucket" "assets" {\n'
                    '+  autoclass { enabled = true }\n'
                    '}'
                ),
            },
        ],
    })


# ── GitHub ───────────────────────────────────────────────────────────────


def _github() -> Dict[str, Any]:
    """GitHub's dataset is priced infrastructure-as-code, not a cloud bill.

    The GitHub connector reads Terraform from a repository and prices what
    it declares, so "demo" here is a sample repository's declared stack --
    what that code WOULD cost once applied -- plus the CI spend GitHub
    itself bills. Labelled that way in `account.name` so it cannot be read
    as a invoice from GitHub.
    """
    return _finish({
        "account": {
            "id": "demo",
            "name": "Demo Repository: acme-corp/infra (Sample Data)",
            "provider": "github",
            "cloud_label": "GitHub IaC Scan (Demo)",
            "cloud_logo": "logos:github-icon",
            "region": "us-east-1",
            "synced_at": "Sample Demo Dataset",
            "status": "connected",
            "resource_count": 0,
            "iam_user": "demo-readonly",
        },
        "summary": {
            "total_monthly_usd": 0.0,
            # Left at 0.0 first time round, which made the "vs prev month"
            # tile read -$889 -- the whole bill presented as this month's
            # saving. A demo whose headline delta is nonsense is worse than
            # no demo. Nodes total 889.35; last month ran slightly higher.
            "previous_monthly_usd": 934.60,
            "projected_monthly_usd": 0.0,
            "realizable_savings_usd": 0.0,
            "savings_percentage": 0.0,
            "health_grade": "B-",
            "efficiency_score": 68,
        },
        "nodes": [
            {
                "id": "tf-eks",
                "kind": "compute",
                "label": "terraform/eks.tf — EKS node group (3x m5.2xlarge)",
                "monthly_usd": 336.00,
                "share": 0.0,
                "utilization": "Declared desired_size = 3",
                "waste_usd": 112.00,
                "status": "action_needed",
                "alert": "desired_size is pinned to 3 with no autoscaler declared ($112.00/mo)",
            },
            {
                "id": "tf-rds",
                "kind": "database",
                "label": "terraform/rds.tf — RDS PostgreSQL (db.r6g.xlarge, Multi-AZ)",
                "monthly_usd": 262.80,
                "share": 0.0,
                "utilization": "multi_az = true",
                "waste_usd": 0.0,
                "status": "healthy",
            },
            {
                "id": "tf-nat",
                "kind": "network",
                "label": "terraform/vpc.tf — NAT Gateways (3, one per AZ)",
                "monthly_usd": 98.55,
                "share": 0.0,
                "utilization": "3 AZs",
                "waste_usd": 65.70,
                "status": "warning",
                "alert": "Three NAT Gateways for a workload with no cross-AZ egress requirement ($65.70/mo)",
            },
            {
                "id": "gh-actions",
                "kind": "ci",
                "label": "GitHub Actions (ubuntu-latest, 24,000 min/mo)",
                "monthly_usd": 192.00,
                "share": 0.0,
                "utilization": "24,000 minutes/mo",
                "waste_usd": 54.00,
                "status": "action_needed",
                "alert": "No dependency cache; 41% of minutes are repeated installs ($54.00/mo)",
            },
        ],
        "techniques": [
            {
                "id": "gh-tf-autoscale",
                "name": "Declare an autoscaler instead of a pinned desired_size",
                "category": "Compute Optimization",
                "monthly_saving": 112.00,
                "confidence": "High",
                "description": (
                    "eks.tf pins desired_size = 3 with no scaling policy, so the fleet is "
                    "paid for at peak size permanently."
                ),
                "terraform_diff": (
                    'resource "aws_eks_node_group" "workers" {\n'
                    '   scaling_config {\n'
                    '-    desired_size = 3\n'
                    '-    min_size     = 3\n'
                    '+    desired_size = 1\n'
                    '+    min_size     = 1\n'
                    '     max_size     = 3\n'
                    '   }\n'
                    '}'
                ),
            },
            {
                "id": "gh-tf-nat",
                "name": "Collapse three NAT Gateways to one",
                "category": "Network",
                "monthly_saving": 65.70,
                "confidence": "Medium",
                "description": (
                    "vpc.tf creates a NAT Gateway per availability zone at $32.85/mo each. "
                    "One shared gateway costs a cross-AZ data charge instead, which is "
                    "far smaller at this egress volume -- at the cost of AZ isolation."
                ),
                "terraform_diff": (
                    'module "vpc" {\n'
                    '-  one_nat_gateway_per_az = true\n'
                    '+  single_nat_gateway     = true\n'
                    '}'
                ),
            },
            {
                "id": "gh-actions-cache",
                "name": "Cache dependencies between Actions runs",
                "category": "CI/CD",
                "monthly_saving": 54.00,
                "confidence": "High",
                "description": (
                    "41% of billed minutes are dependency installation repeated on every "
                    "run. actions/cache keyed on the lockfile removes most of it."
                ),
                "terraform_diff": (
                    '# .github/workflows/ci.yml\n'
                    '+ - uses: actions/cache@v4\n'
                    '+   with:\n'
                    "+     path: ~/.npm\n"
                    "+     key: ${{ runner.os }}-npm-${{ hashFiles('**/package-lock.json') }}"
                ),
            },
        ],
    })


_BUILDERS = {"azure": _azure, "gcp": _gcp, "github": _github}


def demo_account(provider: str) -> Dict[str, Any]:
    """The `/api/finops/live` payload for a demo provider.

    AWS is delegated to `aws_live.demo_aws_account` so that dataset stays
    the one definition for it.
    """
    p = (provider or "").strip().lower()
    if p == "aws":
        from whichcloud.connections.aws_live import demo_aws_account

        return demo_aws_account()
    builder = _BUILDERS.get(p)
    if builder is None:
        raise KeyError(p)
    return builder()


def demo_resources(provider: str) -> List[Dict[str, Any]]:
    """The `/api/finops/resources` rows, derived from the same nodes.

    Derived rather than written out separately so the inventory can never
    disagree with the cost breakdown shown beside it.
    """
    payload = demo_account(provider)
    account = payload["account"]
    rows: List[Dict[str, Any]] = []
    for idx, node in enumerate(payload["nodes"]):
        util = node.get("utilization", "")
        pct = 0
        for token in util.replace("%", "% ").split():
            if token.endswith("%"):
                try:
                    pct = int(float(token.rstrip("%")))
                except ValueError:
                    pct = 0
                break
        rows.append({
            "id": f"demo-{account['provider']}-{idx + 1}",
            "name": node["label"],
            "service": node["label"].split("(")[0].strip(" —-"),
            "type": "Demo Sample Service",
            "category": node.get("kind", "compute"),
            "region": account.get("region", ""),
            "monthly_usd": node["monthly_usd"],
            "utilization_pct": pct,
            "status": "overprovisioned" if node["waste_usd"] else "healthy",
            "tags": {"mode": "demo"},
        })
    return rows


def demo_issues(provider: str) -> List[Dict[str, Any]]:
    """The `/api/finops/issues` findings, one per node carrying waste.

    Every finding is backed by a node with a non-zero `waste_usd`, so the
    issue list and the savings figure on the summary cannot drift apart.
    """
    payload = demo_account(provider)
    account = payload["account"]
    techniques = {t["monthly_saving"]: t for t in payload["techniques"]}
    issues: List[Dict[str, Any]] = []
    for node in payload["nodes"]:
        if not node.get("waste_usd"):
            continue
        technique = techniques.get(node["waste_usd"])
        issues.append({
            "id": f"demo-{account['provider']}-{node['id']}",
            "title": node.get("alert") or f"{node['label']} is over-provisioned",
            "service": node["label"].split("(")[0].strip(" —-"),
            "category": node.get("kind", "compute").title(),
            "severity": "warning" if node["status"] == "warning" else "critical",
            "waste_monthly_usd": node["waste_usd"],
            "detected_at": "Demo Sample",
            "resource_id": node["id"],
            "region": account.get("region", ""),
            "description": (
                "Sample finding shown in Demo mode. Connect your own account to "
                "scan for real waste."
            ),
            "remediation_summary": technique["name"] if technique else "Review and right-size.",
            "terraform_fix": technique["terraform_diff"] if technique else "",
        })
    return issues


def month_labels(today: "date | None" = None) -> List[str]:
    """Twelve `%b` labels: five months back, this month, then six ahead.

    Pulled out of `demo_planning` and given an injectable `today` so it can
    be tested in a month that is not the one the suite happens to run in.
    The labels used to be the literals Jul..Dec for history and Jan..Jun for
    the forecast, which read correctly only in December -- by March the
    "last six months" would still have ended in December and half the
    "forecast" would have been months already past. A test written against
    the real clock could not have caught that in December either, which is
    the reason this takes an argument.
    """
    from datetime import date as _date

    current = today or _date.today()
    base = current.year * 12 + current.month - 1
    return [
        f"{_date((base + offset) // 12, (base + offset) % 12 + 1, 1):%b}"
        for offset in range(-5, 7)
    ]


def demo_planning(provider: str) -> Dict[str, Any]:
    """The `/api/finops/planning` payload: budget, 6 actual + 6 forecast.

    The forecast bends toward `projected_monthly_usd` -- the total minus
    the savings the techniques above claim -- so the chart agrees with the
    recommendations rather than being a second, unrelated story.
    """
    payload = demo_account(provider)
    summary = payload["summary"]
    total = summary["total_monthly_usd"]
    projected = summary["projected_monthly_usd"]
    resource_count = payload["account"]["resource_count"]
    budget = round(total * 1.2, -1) or 100.0

    labels = month_labels()
    history = [0.93, 0.97, 1.08, 1.03, 0.99, 1.0]
    monthly_data: List[Dict[str, Any]] = [
        {"month": label, "spend": round(total * factor, 2), "isForecast": False}
        for label, factor in zip(labels[:6], history)
    ]
    for i, label in enumerate(labels[6:], start=1):
        # Straight line from today's total to the projected total, so the
        # forecast is the savings plan rather than an invented downtrend.
        spend = round(total + (projected - total) * (i / 6), 2)
        monthly_data.append({
            "month": label,
            "spend": spend,
            "isForecast": True,
            "low": round(spend * 0.92, 2),
            "high": round(spend * 1.09, 2),
        })

    return {
        "budget_usd": budget,
        "current_accrued": total,
        "forecasted_total": projected,
        "budget_utilization": round((total / budget) * 100) if budget else 0,
        "forecasted_utilization": round((projected / budget) * 100) if budget else 0,
        "monthly_data": monthly_data,
        "unit_economics": [
            {
                "label": "Cost per Active Resource",
                "value": f"${round(total / max(1, resource_count), 2)}",
                "subtext": f"{resource_count} tracked resources",
                "trend": "down",
            },
            {
                "label": "Cloud Waste Ratio",
                "value": f"{summary['savings_percentage']}%",
                "subtext": f"${summary['realizable_savings_usd']}/mo realizable savings",
                "trend": "alert",
            },
            {
                "label": "Projected After Fixes",
                "value": f"${projected}",
                "subtext": "If every recommendation above is applied",
                "trend": "down",
            },
        ],
        "account_id": "demo",
        "resource_count": resource_count,
    }


#: Same palette the live report uses, duplicated here rather than imported
#: so this module stays free of an `api` import (which would be circular).
_REPORT_PALETTE = ["#38bdf8", "#f97316", "#10b981", "#eab308", "#9333ea", "#2dd4bf", "#64748b"]


def demo_reports(provider: str, bin: str = "cumulative") -> Dict[str, Any]:
    """The `/api/finops/reports` payload for a demo provider.

    `/api/finops/reports` had no demo branch at all: it went straight to
    `store.get_connection` and answered 409 "Connect your own AWS account
    first" even when the caller asked for `account_id=demo`. So the Reports
    tab was a dead end in demo mode for every provider -- AWS included.

    The figure reported is a real period-to-date amount, not the monthly
    total relabelled. First attempt reported a whole month's spend as the
    month-to-date accrual, so the page's own straight-line projection --
    spend so far over the fraction of the month elapsed -- turned $1,012
    seven days in into a $4,483 month-end forecast, up 334%. A demo that
    makes the product's own forecasting look broken is worse than no demo.

    So: month-to-date bins accrue `monthly_total x elapsed/days_in_month`,
    which projects back to the monthly total; the trailing-six-month bin
    accrues six months of it. Either way the series sums to the headline.
    """
    from datetime import date, timedelta

    payload = demo_account(provider)
    nodes = payload["nodes"]
    account = payload["account"]
    monthly = payload["summary"]["total_monthly_usd"]

    today = date.today()
    month_start = today.replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    days_in_month = (next_month - month_start).days
    elapsed = today.day
    b = (bin or "cumulative").lower()

    if b == "monthly":
        labels = []
        cursor = month_start
        for _ in range(6):
            labels.append(f"{cursor:%b %Y}")
            cursor = (cursor - timedelta(days=1)).replace(day=1)
        labels.reverse()
        # Six whole months, with the mild variation a real bill has.
        weights = [0.93, 0.97, 1.08, 1.03, 0.99, 1.0]
        timeframe = "Trailing 6 months"
        date_range = f"{labels[0]} - {labels[-1]}"
        comparing_label = f"Demo dataset, trailing 6 months, {labels[0]} to {labels[-1]}"
        previous = round(monthly * 6 * 1.04, 2)
    else:
        if b == "daily":
            labels = [
                f"{month_start + timedelta(days=i):%b %d}"
                for i in range(elapsed)
            ]
        else:
            labels = []
            cursor = month_start
            while cursor <= today:
                labels.append(f"{cursor:%b %d}")
                cursor += timedelta(days=7)
            labels = labels or [f"{month_start:%b %d}"]
        # Month to date: only the part of the month that has happened.
        share_of_month = elapsed / days_in_month
        weights = [share_of_month / max(1, len(labels))] * len(labels)
        timeframe = "Month to Date"
        date_range = f"{month_start:%b %d} - {today:%b %d, %Y}"
        comparing_label = (
            f"Demo dataset, {month_start:%b %d} - {today:%b %d, %Y} "
            f"({elapsed} of {days_in_month} days)"
        )
        # Same span of the previous month, so the delta is like-for-like.
        previous = round(monthly * share_of_month * 1.04, 2)

    node_share = [n["monthly_usd"] / monthly if monthly else 0.0 for n in nodes]
    legend = [
        {
            "id": f"svc-{i}",
            "name": n["label"],
            "color": _REPORT_PALETTE[i % len(_REPORT_PALETTE)],
            "accrued": round(monthly * node_share[i] * sum(weights), 2),
        }
        for i, n in enumerate(nodes[:6])
    ]

    series: List[Dict[str, Any]] = []
    running = 0.0
    for label, weight in zip(labels, weights):
        breakdown = {
            item["id"]: round(monthly * node_share[i] * weight, 2)
            for i, item in enumerate(legend)
        }
        bucket_total = round(sum(breakdown.values()), 2)
        running = round(running + bucket_total, 2)
        series.append({
            "date": label,
            "total": bucket_total,
            "cumulative": running,
            "breakdown": breakdown,
        })

    total_accrued = round(sum(point["total"] for point in series), 2)

    table_items = [
        {
            "id": f"row-{i}",
            "service": n["label"].split("(")[0].strip(" \u2014-"),
            "resource": n["id"],
            "category": n.get("kind", "compute").title(),
            "subcategory": "",
            "account": f"{account['provider'].upper()} (demo)",
            "region": account.get("region", ""),
            "accrued_usd": round(monthly * (n["monthly_usd"] / monthly) * sum(weights), 2),
            "prev_usd": round(monthly * (n["monthly_usd"] / monthly) * sum(weights) * 1.04, 2),
            "change_pct": -3.85,
            "has_network_costs": n.get("kind") == "network",
            "tag_team": "",
        }
        for i, n in enumerate(sorted(nodes, key=lambda x: x["monthly_usd"], reverse=True))
    ]

    return {
        "report_name": f"All Resources ({account['name']})",
        "timeframe": timeframe,
        "date_range": date_range,
        "comparing_label": comparing_label,
        "date_bin": bin,
        "total_accrued_usd": total_accrued,
        "previous_accrued_usd": previous,
        "change_pct": round(((total_accrued - previous) / previous) * 100, 2) if previous else 0.0,
        "group_by": ["service", "category"],
        "legend": legend,
        "series": series,
        "table_items": table_items,
    }
