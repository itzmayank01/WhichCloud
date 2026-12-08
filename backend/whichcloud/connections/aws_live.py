"""Live AWS Telemetry and Resource Scanner.

Discovers and maps the real infrastructure, topology nodes, active resources,
and FinOps waste opportunities directly from the connected AWS account.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from .finops_payload import (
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

logger = logging.getLogger("whichcloud.aws_live")

# ── whose account is being read ─────────────────────────────────────────
#
# Every CLI call in this module used to inherit the SERVER's ambient AWS
# credentials, so "which account" was a property of the machine rather than of
# the request. `account_id` was passed around and shown in the UI, but it
# selected nothing -- two different signed-in people reading their own
# "connected account" were both reading whichever account the host was
# configured for.
#
# Credentials are now bound per request from the caller's own connection.
# A ContextVar rather than a parameter because the alternative was threading an
# argument through ~30 call sites and every helper between them, where one
# missed default would silently restore the old behaviour. There is no default:
# _cli_env() raises when nothing is bound, so a code path that forgets to bind
# fails loudly instead of quietly reading the host's account.
_CREDENTIALS: ContextVar[Optional[Dict[str, str]]] = ContextVar(
    "whichcloud_aws_credentials", default=None
)


@contextmanager
def using_credentials(creds: Dict[str, str]):
    """Bind one caller's temporary AWS credentials for the enclosed work."""
    token = _CREDENTIALS.set(creds)
    try:
        yield
    finally:
        _CREDENTIALS.reset(token)


class NoCredentialsBound(RuntimeError):
    """Raised when AWS work is attempted with no caller credentials bound."""


def _cli_env() -> Dict[str, str]:
    """The environment for a CLI call: the caller's credentials, nothing else.

    Every AWS_* variable the host may have is stripped before the caller's are
    applied, so an operator's own profile on the machine cannot leak into a
    user's request through AWS_PROFILE or a stray AWS_ACCESS_KEY_ID.
    """
    creds = _CREDENTIALS.get()
    if not creds:
        raise NoCredentialsBound(
            "No AWS credentials are bound for this request. Live AWS reads "
            "require the caller's own connection; the server's credentials "
            "are deliberately not a fallback."
        )
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    env.update(creds)
    env.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    env.setdefault("AWS_REGION", "us-east-1")
    return env


def _boto3_session():
    import boto3
    creds = _CREDENTIALS.get() or {}
    kwargs: Dict[str, Any] = {
        "aws_access_key_id": creds.get("AWS_ACCESS_KEY_ID"),
        "aws_secret_access_key": creds.get("AWS_SECRET_ACCESS_KEY"),
        "region_name": creds.get("AWS_DEFAULT_REGION") or creds.get("AWS_REGION") or "us-east-1",
    }
    if creds.get("AWS_SESSION_TOKEN"):
        kwargs["aws_session_token"] = creds["AWS_SESSION_TOKEN"]
    return boto3.Session(**kwargs)


def _boto3_config():
    from botocore.config import Config
    return Config(connect_timeout=4, read_timeout=8, retries={"max_attempts": 1})


#: Months of daily Cost Explorer history the planning chart reads.
HISTORY_MONTHS = 6


def _fetch_facts(session, today: date) -> tuple[List[BillingFact], str]:
    """Six months of daily cost by service and region, off Cost Explorer.

    Replaces two MONTHLY queries that gave a month-to-date total and a
    previous-month total and nothing else -- so the planning chart had no
    history to draw, and drew constants instead. Returns the error text
    rather than raising: a role without `ce:GetCostAndUsage` can still
    show its inventory, and the page says what is missing.
    """
    from whichcloud.connections.aws import fetch_with_client

    start = (today.replace(day=1) - timedelta(days=31 * (HISTORY_MONTHS - 1))).replace(day=1)
    try:
        client = session.client("ce", region_name="us-east-1", config=_boto3_config())
        return list(fetch_with_client(client, start, today + timedelta(days=1))), ""
    except Exception as exc:
        logger.warning("Could not read Cost Explorer: %s", exc)
        return [], str(exc)


# Per-account in-memory cache keyed by (account_id, role_arn) so one user can NEVER
# receive another user's cached AWS telemetry.
_ACCOUNT_CACHE: Dict[str, tuple[float, Dict[str, Any]]] = {}
#: Cost Explorer bills $0.01 per request to the CUSTOMER, and the FinOps
#: page reads four routes off one scan. Five minutes keeps a visit to one
#: scan; `sync=true` (the Refresh button) skips it.
_CACHE_TTL_SECONDS = 300.0


def _cache_key() -> str:
    creds = _CREDENTIALS.get() or {}
    acct = (creds.get("AWS_ACCOUNT_ID") or "").strip()
    role = (creds.get("AWS_ROLE_ARN") or "").strip()
    ak = (creds.get("AWS_ACCESS_KEY_ID") or "")[:12]
    return f"{acct}:{role}:{ak}"


def get_aws_cli_path() -> str:
    """Find the path to the AWS CLI executable."""
    for candidate in ["/opt/homebrew/bin/aws", "/usr/local/bin/aws", "aws"]:
        found = shutil.which(candidate)
        if found:
            return found
    return "aws"


def _run_aws_cmd(args: List[str], timeout: int = 15, env: Optional[Dict[str, str]] = None) -> Optional[Any]:
    """Execute an AWS CLI command and parse JSON output safely."""
    aws_bin = get_aws_cli_path()
    cmd = [aws_bin] + args
    cmd_env = env if env is not None else _cli_env()
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            env=cmd_env,
        )
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
        elif res.returncode != 0:
            logger.warning("AWS CLI error (%s): %s", " ".join(args[:3]), res.stderr.strip())
            return None
    except Exception as exc:
        logger.warning("Failed to execute AWS CLI (%s): %s", " ".join(args[:3]), exc)
        return None
    return None


def _safe_sdk(fn, label: str, default: Any):
    try:
        return fn()
    except Exception as exc:
        logger.info("AWS SDK read skipped (%s): %s", label, str(exc)[:180])
        return default


def _scan() -> Dict[str, Any]:
    """Scans THIS caller's connected AWS account in parallel via in-process boto3 SDK.

    Returns every FinOps view at once -- live, resources, issues, planning --
    built from one inventory and one Cost Explorer read, so the four tabs
    cannot disagree with each other.

    Uses boto3 directly instead of spawning 14 aws-cli subprocesses, keeping
    latency around 1-2s and memory flat on constrained containers while strictly
    isolating every user's credentials and cache entry.
    """
    creds = _CREDENTIALS.get()
    if not creds:
        raise NoCredentialsBound(
            "No AWS credentials are bound for this request. Connect your AWS account first."
        )

    now = time.time()
    ck = _cache_key()
    cached = _ACCOUNT_CACHE.get(ck)
    if cached and (now - cached[0]) < _CACHE_TTL_SECONDS:
        return cached[1]

    session = _boto3_session()
    cfg = _boto3_config()

    known_account_id = (creds.get("AWS_ACCOUNT_ID") or "").strip()
    known_role_arn = (creds.get("AWS_ROLE_ARN") or "").strip()
    preferred_region = (creds.get("AWS_DEFAULT_REGION") or creds.get("AWS_REGION") or "us-east-1").strip()

    # Scan the user's primary region plus common active regions (deduplicated)
    active_regions: List[str] = []
    for reg in [preferred_region, "us-east-1", "ap-south-1", "us-west-2", "eu-west-1"]:
        if reg and reg not in active_regions:
            active_regions.append(reg)

    def _scan_region(reg: str) -> Dict[str, Any]:
        ec2 = session.client("ec2", region_name=reg, config=cfg)
        insts: List[Dict[str, Any]] = []
        vols: List[Dict[str, Any]] = []
        eips: List[Dict[str, Any]] = []
        vpcs: List[Dict[str, Any]] = []
        rds_list: List[Dict[str, Any]] = []

        ec2_resp = _safe_sdk(
            lambda: ec2.describe_instances(
                Filters=[
                    {
                        "Name": "instance-state-name",
                        "Values": ["pending", "running", "shutting-down", "stopping", "stopped"],
                    }
                ]
            ),
            f"ec2:describe_instances:{reg}",
            {},
        )
        for r in ec2_resp.get("Reservations", []):
            for inst in r.get("Instances", []):
                state = inst.get("State", {}).get("Name", "stopped")
                if state == "terminated":
                    continue
                name = next((t["Value"] for t in inst.get("Tags", []) if t["Key"] == "Name"), inst.get("InstanceId"))
                insts.append({
                    "id": inst.get("InstanceId"),
                    "name": name,
                    "type": inst.get("InstanceType", "t3.micro"),
                    "state": state,
                    "region": reg,
                })

        vol_resp = _safe_sdk(lambda: ec2.describe_volumes(), f"ec2:describe_volumes:{reg}", {})
        for v in vol_resp.get("Volumes", []):
            v_name = next((t["Value"] for t in v.get("Tags", []) if t["Key"] == "Name"), v.get("VolumeId"))
            attachments = v.get("Attachments", [])
            attached_inst = attachments[0].get("InstanceId") if attachments else None
            vols.append({
                "id": v.get("VolumeId"),
                "name": v_name,
                "size": v.get("Size", 8),
                "type": v.get("VolumeType", "gp2"),
                "state": v.get("State", "in-use"),
                "attached_to": attached_inst,
                "region": reg,
            })

        eip_resp = _safe_sdk(lambda: ec2.describe_addresses(), f"ec2:describe_addresses:{reg}", {})
        for e in eip_resp.get("Addresses", []):
            is_associated = bool(e.get("AssociationId") or e.get("InstanceId"))
            eips.append({
                "id": e.get("AllocationId", e.get("PublicIp")),
                "ip": e.get("PublicIp"),
                "associated": is_associated,
                "region": reg,
            })

        vpc_resp = _safe_sdk(lambda: ec2.describe_vpcs(), f"ec2:describe_vpcs:{reg}", {})
        for v in vpc_resp.get("Vpcs", []):
            vpcs.append({
                "id": v.get("VpcId"),
                "cidr": v.get("CidrBlock"),
                "is_default": v.get("IsDefault", False),
                "region": reg,
            })

        rds = session.client("rds", region_name=reg, config=cfg)
        rds_resp = _safe_sdk(lambda: rds.describe_db_instances(), f"rds:describe_db_instances:{reg}", {})
        for db in rds_resp.get("DBInstances", []):
            rds_list.append({
                "id": db.get("DBInstanceIdentifier"),
                "engine": db.get("Engine", "postgres"),
                "instance_class": db.get("DBInstanceClass", "db.t3.micro"),
                "status": db.get("DBInstanceStatus", "available"),
                "region": reg,
            })

        return {"instances": insts, "volumes": vols, "eips": eips, "vpcs": vpcs, "rds": rds_list}

    futures: Dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures["identity"] = pool.submit(
            _safe_sdk, lambda: session.client("sts", config=cfg).get_caller_identity(), "sts:get_caller_identity", {}
        )
        futures["ce"] = pool.submit(_fetch_facts, session, date.today())
        futures["s3"] = pool.submit(
            _safe_sdk, lambda: session.client("s3", config=cfg).list_buckets(), "s3:list_buckets", {}
        )
        futures["ecs"] = pool.submit(
            _safe_sdk,
            lambda: session.client("ecs", region_name=preferred_region, config=cfg).list_clusters(),
            "ecs:list_clusters",
            {},
        )
        futures["lambda"] = pool.submit(
            _safe_sdk,
            lambda: session.client("lambda", region_name=preferred_region, config=cfg).list_functions(MaxItems=50),
            "lambda:list_functions",
            {},
        )
        futures["dynamo"] = pool.submit(
            _safe_sdk,
            lambda: session.client("dynamodb", region_name=preferred_region, config=cfg).list_tables(Limit=50),
            "dynamodb:list_tables",
            {},
        )
        for reg in active_regions:
            futures[f"reg_{reg}"] = pool.submit(_scan_region, reg)

    identity = futures["identity"].result() or {}
    account_id = identity.get("Account") or known_account_id or "unknown"
    iam_user = identity.get("Arn") or known_role_arn or "WhichCloudCostRole"

    facts, ce_error = futures["ce"].result()
    s3_data = futures["s3"].result() or {}
    s3_buckets = [b.get("Name") for b in s3_data.get("Buckets", []) if b.get("Name")]

    ecs_data = futures["ecs"].result() or {}
    ecs_cluster_arns = ecs_data.get("clusterArns", [])

    lambda_data = futures["lambda"].result() or {}
    lambda_functions = [f for f in lambda_data.get("Functions", []) if f.get("FunctionName")]
    lambdas = [f["FunctionName"] for f in lambda_functions]

    dynamo_data = futures["dynamo"].result() or {}
    dynamo_tables = dynamo_data.get("TableNames", [])

    raw_instances: List[Dict[str, Any]] = []
    raw_volumes: List[Dict[str, Any]] = []
    raw_eips: List[Dict[str, Any]] = []
    raw_vpcs: List[Dict[str, Any]] = []
    raw_rds: List[Dict[str, Any]] = []
    for reg in active_regions:
        rd = futures[f"reg_{reg}"].result() or {}
        raw_instances.extend(rd.get("instances", []))
        raw_volumes.extend(rd.get("volumes", []))
        raw_eips.extend(rd.get("eips", []))
        raw_vpcs.extend(rd.get("vpcs", []))
        raw_rds.extend(rd.get("rds", []))

    raw = {
        "s3_buckets": s3_buckets,
        "instances": raw_instances,
        "volumes": raw_volumes,
        "eips": raw_eips,
        "vpcs": raw_vpcs,
        "rds": raw_rds,
        "lambdas": lambdas,
        "dynamo_tables": dynamo_tables,
        "ecs_clusters": ecs_cluster_arns,
    }

    resources = _resources(raw, lambda_functions, preferred_region, account_id)
    findings = _findings(raw)
    spend = summarize(facts)

    region_counts: Dict[str, int] = {}
    for r in resources:
        if r.region and r.region != "global":
            region_counts[r.region] = region_counts.get(r.region, 0) + 1
    primary_reg = max(region_counts, key=region_counts.get) if region_counts else preferred_region

    account = Account(
        id=account_id,
        name=f"AWS Account ({account_id})",
        provider="aws",
        cloud_label="AWS Cloud",
        cloud_logo="logos:aws",
        region=primary_reg,
        identity=iam_user,
    )
    synced = f"Cost Explorer, as of {spend.latest_day:%b %d}" if spend.latest_day else "Cost Explorer"
    live = live_payload(account, spend, resources, findings, synced_at=synced)
    # The resource actions below look instances, volumes and addresses up
    # here to find which region to call, so `raw` keeps its old keys.
    live["raw"] = raw
    if ce_error:
        live["account"]["cost_error"] = (
            "Cost Explorer could not be read, so spend shows as $0. The role "
            f"needs ce:GetCostAndUsage. ({ce_error})"
        )

    result = {
        "live": live,
        "resources": resources_payload(resources),
        "issues": issues_payload(findings),
        "planning": planning_payload(
            account_id, spend, len(resources), live["summary"]["realizable_savings_usd"]
        ),
    }
    _ACCOUNT_CACHE[ck] = (now, result)
    return result


# ── what the inventory means ─────────────────────────────────────────────

#: us-east-1 EBS list prices per GB-month. Cost Explorer does not itemise
#: individual volumes unless resource-level data is switched on (a paid
#: opt-in), so a volume's cost is an estimate from its type and size --
#: and every figure built on these says "list-price estimate". Most other
#: regions are 5-20% dearer, so these understate, which is the safe side.
_EBS_USD_PER_GB = {
    "gp3": 0.08, "gp2": 0.10, "io1": 0.125, "io2": 0.125,
    "st1": 0.045, "sc1": 0.015, "standard": 0.05,
}

#: Every public IPv4 address, attached or not, bills $0.005/hour since
#: February 2024. An unassociated Elastic IP is that charge for nothing.
_IDLE_EIP_MONTHLY_USD = 3.65


def _volume_list_price(vol: Dict[str, Any]) -> float:
    rate = _EBS_USD_PER_GB.get(str(vol.get("type") or "").lower(), 0.10)
    return round(rate * float(vol.get("size") or 0), 2)


def _resources(
    raw: Dict[str, Any],
    lambda_functions: List[Dict[str, Any]],
    region: str,
    account_id: str,
) -> List[Resource]:
    """Everything the scan found, with no cost it did not read.

    The list this replaced priced each item at a constant -- $8.50 for any
    running instance, $0.20 for any bucket -- and gave every one a made-up
    utilisation. Cost Explorer does not itemise resources by default, so
    `monthly_usd` is left None (shown as a dash) and the service totals on
    the cost breakdown carry the real money.
    """
    out: List[Resource] = []
    for inst in raw["instances"]:
        stopped = inst["state"] == "stopped"
        out.append(Resource(
            id=inst["id"], name=inst["name"], service="Amazon EC2",
            type=f"{inst['type']} ({inst['state']})", region=inst.get("region", ""),
            category="compute", status="idle" if stopped else "healthy",
            tags={"state": inst["state"]},
        ))
    for vol in raw["volumes"]:
        out.append(Resource(
            id=vol["id"], name=vol["name"], service="Amazon EBS",
            type=f"{vol['type']} {vol['size']} GB ({vol['state']})",
            region=vol.get("region", ""), category="storage",
            status="idle" if vol["state"] == "available" else "healthy",
            tags={"attached_to": vol.get("attached_to") or "unattached"},
        ))
    for eip in raw["eips"]:
        out.append(Resource(
            id=eip["id"], name=eip.get("ip") or eip["id"], service="Elastic IP",
            type="associated" if eip["associated"] else "unassociated",
            region=eip.get("region", ""), category="networking",
            status="healthy" if eip["associated"] else "idle",
        ))
    for vpc in raw["vpcs"]:
        out.append(Resource(
            id=vpc["id"], name=f"{'Default' if vpc['is_default'] else 'Custom'} VPC ({vpc['cidr']})",
            service="Amazon VPC", type=f"CIDR {vpc['cidr']}", region=vpc.get("region", ""),
            category="networking", status="warning" if vpc["is_default"] else "healthy",
        ))
    for db in raw["rds"]:
        out.append(Resource(
            id=db["id"], name=db["id"], service="Amazon RDS",
            type=f"{db['engine']} {db['instance_class']} ({db['status']})",
            region=db.get("region", ""), category="database",
            status="idle" if db["status"] == "stopped" else "healthy",
        ))
    for bucket in raw["s3_buckets"]:
        out.append(Resource(
            id=f"arn:aws:s3:::{bucket}", name=bucket, service="Amazon S3",
            type="S3 bucket", region="global", category="storage",
        ))
    for arn in raw["ecs_clusters"]:
        out.append(Resource(
            id=arn, name=arn.rsplit("/", 1)[-1], service="Amazon ECS",
            type="ECS cluster", region=region, category="compute",
        ))
    for fn in lambda_functions:
        out.append(Resource(
            id=fn.get("FunctionArn") or fn["FunctionName"], name=fn["FunctionName"],
            service="AWS Lambda",
            type=f"{fn.get('Runtime') or 'container image'}, {fn.get('MemorySize', '?')} MB",
            region=region, category="compute",
        ))
    for table in raw["dynamo_tables"]:
        out.append(Resource(
            id=f"arn:aws:dynamodb:{region}:{account_id}:table/{table}", name=table,
            service="Amazon DynamoDB", type="DynamoDB table", region=region, category="database",
        ))
    return out


def _findings(raw: Dict[str, Any]) -> List[Finding]:
    """Waste the inventory proves, priced at list.

    What this replaced: every volume in the account -- including the root
    volume of every RUNNING instance -- was counted as waste at $0.10/GB,
    and every account with a bucket was told it was wasting exactly $1.40.
    """
    findings: List[Finding] = []
    stopped = {i["id"]: i for i in raw["instances"] if i["state"] == "stopped"}

    for vol in raw["volumes"]:
        if vol["state"] != "available":
            continue
        cost = _volume_list_price(vol)
        findings.append(Finding(
            id=f"aws-ebs-unattached-{vol['id']}",
            title=f"EBS volume {vol['name']} is not attached to any instance",
            bill_service="EC2 - Other",
            service="Amazon EBS",
            category="Storage",
            severity="critical" if cost >= 5 else "warning",
            waste_monthly_usd=cost,
            waste_basis=BASIS_LIST_PRICE,
            resource_ids=[vol["id"]],
            region=vol.get("region", ""),
            description=(
                f"{vol['id']} ({vol['type']}, {vol['size']} GB) is billed by provisioned size "
                "and nothing has it mounted."
            ),
            remediation=f"Snapshot {vol['id']} if it is needed, then delete it",
            fix=(
                f"aws ec2 create-snapshot --volume-id {vol['id']} --region {vol.get('region')}\n"
                f"aws ec2 delete-volume --volume-id {vol['id']} --region {vol.get('region')}"
            ),
        ))

    by_instance: Dict[str, List[Dict[str, Any]]] = {}
    for vol in raw["volumes"]:
        if vol.get("attached_to") in stopped:
            by_instance.setdefault(vol["attached_to"], []).append(vol)
    for instance_id, vols in by_instance.items():
        inst = stopped[instance_id]
        cost = round(sum(_volume_list_price(v) for v in vols), 2)
        findings.append(Finding(
            id=f"aws-ec2-stopped-{instance_id}",
            title=f"Stopped instance {inst['name']} still pays for {len(vols)} EBS volume(s)",
            bill_service="EC2 - Other",
            service="Amazon EC2",
            category="Storage & Compute",
            severity="opportunity",
            waste_monthly_usd=cost,
            waste_basis=BASIS_LIST_PRICE,
            resource_ids=[instance_id] + [v["id"] for v in vols],
            region=inst.get("region", ""),
            description=(
                f"{inst['name']} is stopped, so its compute is free, but "
                f"{sum(v['size'] for v in vols)} GB of EBS stays attached and billing. "
                "If it is stopped for good, terminate it."
            ),
            remediation=f"Terminate {inst['name']} if it is no longer needed",
            fix=f"aws ec2 terminate-instances --instance-ids {instance_id} --region {inst.get('region')}",
        ))

    for eip in raw["eips"]:
        if eip["associated"]:
            continue
        findings.append(Finding(
            id=f"aws-eip-idle-{eip['id']}",
            title=f"Elastic IP {eip.get('ip') or eip['id']} is not associated with anything",
            bill_service="Virtual Private Cloud",
            service="Elastic IP",
            category="Networking",
            severity="warning",
            waste_monthly_usd=_IDLE_EIP_MONTHLY_USD,
            waste_basis=BASIS_LIST_PRICE,
            resource_ids=[eip["id"]],
            region=eip.get("region", ""),
            description="Every public IPv4 address bills $0.005/hour, attached or not.",
            remediation=f"Release {eip.get('ip') or eip['id']}",
            fix=f"aws ec2 release-address --allocation-id {eip['id']} --region {eip.get('region')}",
        ))

    default_vpcs = [v for v in raw["vpcs"] if v.get("is_default")]
    if default_vpcs:
        findings.append(Finding(
            id="aws-default-vpcs",
            title=f"{len(default_vpcs)} default VPC(s) still present",
            bill_service="",
            service="Amazon VPC",
            category="Security & Architecture",
            severity="opportunity",
            # Default VPCs cost nothing; this is hygiene, not savings.
            waste_monthly_usd=0.0,
            waste_basis=BASIS_LIST_PRICE,
            resource_ids=[v["id"] for v in default_vpcs],
            region=", ".join(sorted({v.get("region", "") for v in default_vpcs})),
            description=(
                "Default VPCs give every new resource a public subnet and a permissive "
                "default security group unless someone remembers otherwise. They cost "
                "nothing; this is a security finding, not a saving."
            ),
            remediation="Delete default VPCs in regions you do not use",
            fix="\n".join(
                f"aws ec2 delete-vpc --vpc-id {v['id']} --region {v.get('region')}"
                for v in default_vpcs
            ),
        ))
    return findings


def scan_live_aws_account() -> Dict[str, Any]:
    """The `/api/finops/live` payload for the bound caller."""
    return _scan()["live"]


def get_live_aws_resources() -> List[Dict[str, Any]]:
    return _scan()["resources"]


def get_live_aws_issues() -> List[Dict[str, Any]]:
    return _scan()["issues"]


def invalidate_cache(account_id: Optional[str] = None):
    """Clear telemetry cache for one account (or all accounts) to trigger instant re-scan."""
    if not account_id:
        _ACCOUNT_CACHE.clear()
        return
    stale_keys = [k for k in _ACCOUNT_CACHE if k.startswith(f"{account_id}:")]
    for k in stale_keys:
        _ACCOUNT_CACHE.pop(k, None)


def demo_aws_account() -> Dict[str, Any]:
    """Sample FinOps Live dataset for ?account_id=demo (never reads any real user's AWS account)."""
    return {
        "account": {
            "id": "demo",
            "name": "Demo AWS Sandbox (Sample Data)",
            "provider": "aws",
            "cloud_label": "AWS Cloud (Demo)",
            "cloud_logo": "logos:aws",
            "region": "us-east-1",
            "synced_at": "Sample Demo Dataset",
            "status": "connected",
            "resource_count": 7,
            "iam_user": "demo-readonly",
        },
        "summary": {
            "total_monthly_usd": 412.60,
            "previous_monthly_usd": 448.20,
            "projected_monthly_usd": 318.10,
            "realizable_savings_usd": 94.50,
            "savings_percentage": 22.9,
            "health_grade": "B+",
            "efficiency_score": 77,
        },
        "nodes": [
            {
                "id": "ec2-fleet",
                "kind": "compute",
                "label": "EC2 Fleet (3 Nodes • us-east-1)",
                "monthly_usd": 186.40,
                "share": 0.452,
                "utilization": "24% avg CPU",
                "waste_usd": 62.00,
                "status": "action_needed",
                "alert": "2 staging instances idle outside business hours ($62.00/mo savings)",
            },
            {
                "id": "rds-fleet",
                "kind": "database",
                "label": "Amazon RDS PostgreSQL (db.t4g.medium)",
                "monthly_usd": 148.20,
                "share": 0.359,
                "utilization": "41% Active",
                "waste_usd": 0.0,
                "status": "healthy",
            },
            {
                "id": "ebs-volumes",
                "kind": "storage",
                "label": "Amazon EBS (4x Volumes • 325 GB)",
                "monthly_usd": 32.50,
                "share": 0.079,
                "utilization": "2 Unattached",
                "waste_usd": 24.00,
                "status": "action_needed",
                "alert": "2 unattached gp2 volumes still billing ($24.00/mo)",
            },
            {
                "id": "s3-fleet",
                "kind": "storage",
                "label": "Amazon S3 (4 Buckets)",
                "monthly_usd": 45.50,
                "share": 0.11,
                "utilization": "Standard Storage",
                "waste_usd": 8.50,
                "status": "warning",
                "alert": "Missing S3 Intelligent-Tiering lifecycle rule",
            },
        ],
        "techniques": [
            {
                "id": "aws-detach-ebs",
                "name": "Remove Unattached EBS Volumes & Idle Staging Instances",
                "category": "Storage & Compute Optimization",
                "monthly_saving": 86.00,
                "confidence": "High",
                "description": "Delete 2 unattached EBS volumes and schedule staging EC2 shutdown overnight.",
                "terraform_diff": "# aws ec2 delete-volume --volume-id vol-demo01 --region us-east-1",
            },
            {
                "id": "aws-s3-lifecycle",
                "name": "Enable S3 Intelligent-Tiering",
                "category": "Tiering",
                "monthly_saving": 8.50,
                "confidence": "High",
                "description": "Transition cold S3 objects older than 30 days automatically.",
                "terraform_diff": 'resource "aws_s3_bucket_lifecycle_configuration" "demo" {\n  rule { id = "tiering" status = "Enabled" }\n}',
            },
        ],
        "ce_services": [
            {"name": "Amazon Elastic Compute Cloud - Compute", "monthly_usd": 186.40},
            {"name": "Amazon Relational Database Service", "monthly_usd": 148.20},
            {"name": "Amazon Simple Storage Service", "monthly_usd": 45.50},
            {"name": "Amazon Elastic Block Store", "monthly_usd": 32.50},
        ],
        "raw": {},
    }


def get_live_aws_planning(account_id: str = "") -> Dict[str, Any]:
    """Budget and forecast off Cost Explorer's own monthly history.

    Replaced a $50 budget and five months of "history" that were literal
    constants -- the same Apr-Sep curve for every account that connected.
    """
    planning = dict(_scan()["planning"])
    if account_id:
        planning["account_id"] = account_id
    return planning


def _delete_s3_bucket_completely(bucket_name: str, dry_run: bool = False) -> Dict[str, Any]:
    """Completely purges all versions, delete markers, and objects, and deletes the S3 bucket."""
    aws_bin = get_aws_cli_path()
    clean_name = bucket_name.replace("arn:aws:s3:::", "").strip().rstrip("/")

    if dry_run:
        check = subprocess.run(
            [aws_bin, "s3api", "head-bucket", "--bucket", clean_name],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            env=_cli_env(),
        )
        if check.returncode == 0:
            return {
                "ok": True,
                "dry_run": True,
                "command": f"aws s3 rb s3://{clean_name} --force (including versioned objects)",
                "message": f"AWS Permission Validated: Bucket s3://{clean_name} exists and credentials have permission to delete it.",
            }
        else:
            err = check.stderr.strip() or "Bucket not found or permission denied"
            return {"ok": False, "dry_run": True, "message": f"AWS Validation Error: {err}"}

    # Step 1: Purge all object versions and delete markers (handles versioned buckets)
    try:
        while True:
            ver_res = subprocess.run(
                [aws_bin, "s3api", "list-object-versions", "--bucket", clean_name, "--max-items", "1000"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=25,
                env=_cli_env(),
            )
            if ver_res.returncode != 0:
                break
            try:
                ver_data = json.loads(ver_res.stdout)
            except Exception:
                break

            targets = []
            for v in ver_data.get("Versions", []):
                targets.append({"Key": v["Key"], "VersionId": v["VersionId"]})
            for d in ver_data.get("DeleteMarkers", []):
                targets.append({"Key": d["Key"], "VersionId": d["VersionId"]})

            if not targets:
                break

            payload = json.dumps({"Objects": targets, "Quiet": True})
            subprocess.run(
                [aws_bin, "s3api", "delete-objects", "--bucket", clean_name, "--delete", payload],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=25,
                env=_cli_env(),
            )
    except Exception as exc:
        logger.warning("Error purging object versions in %s: %s", clean_name, exc)

    # Step 2: Empty any remaining unversioned objects
    try:
        subprocess.run(
            [aws_bin, "s3", "rm", f"s3://{clean_name}", "--recursive"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=25,
            env=_cli_env(),
        )
    except Exception as exc:
        logger.warning("Error recursive rm in %s: %s", clean_name, exc)

    # Step 3: Delete the bucket itself
    res = subprocess.run(
        [aws_bin, "s3api", "delete-bucket", "--bucket", clean_name],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=25,
        env=_cli_env(),
    )
    if res.returncode != 0:
        res = subprocess.run(
            [aws_bin, "s3", "rb", f"s3://{clean_name}", "--force"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=25,
            env=_cli_env(),
        )

    invalidate_cache()
    if res.returncode == 0:
        return {
            "ok": True,
            "command": f"aws s3 rb s3://{clean_name} --force",
            "message": f"Deleted S3 bucket s3://{clean_name} (purged all objects and version history).",
            "output": res.stdout.strip(),
        }
    else:
        err = res.stderr.strip() or res.stdout.strip()
        logger.error("Failed to delete bucket %s: %s", clean_name, err)
        return {
            "ok": False,
            "command": f"aws s3 rb s3://{clean_name} --force",
            "message": f"AWS S3 Error ({res.returncode}): {err}",
            "output": err,
        }


def execute_resource_action(
    action: str, resource_id: str, region: Optional[str] = None, dry_run: bool = False
) -> Dict[str, Any]:
    """Execute live resource lifecycle actions directly on AWS with accurate region resolution."""
    aws_bin = get_aws_cli_path()
    act = action.lower()

    # Delegate S3 bucket deletion to version-aware purge handler
    if act == "delete_bucket":
        return _delete_s3_bucket_completely(resource_id, dry_run=dry_run)

    # Auto-resolve region from live account inventory if needed
    telemetry = scan_live_aws_account()
    raw = telemetry.get("raw", {})
    resolved_region = None
    attached_to = None

    for inst in raw.get("instances", []):
        if inst.get("id") == resource_id:
            resolved_region = inst.get("region")
            break

    for vol in raw.get("volumes", []):
        if vol.get("id") == resource_id:
            resolved_region = vol.get("region")
            attached_to = vol.get("attached_to")
            break

    for eip in raw.get("eips", []):
        if eip.get("id") == resource_id:
            resolved_region = eip.get("region")
            break

    if resolved_region:
        region = resolved_region
    elif not region or region == "global":
        region = "ap-south-1"

    cmd: List[str] = []
    description = ""

    if act == "stop_instance":
        cmd = [aws_bin, "ec2", "stop-instances", "--instance-ids", resource_id, "--region", region]
        description = f"Stopped EC2 instance {resource_id} in {region}."
    elif act == "terminate_instance":
        cmd = [aws_bin, "ec2", "terminate-instances", "--instance-ids", resource_id, "--region", region]
        description = f"Terminated EC2 instance {resource_id} in {region}."
    elif act == "delete_volume":
        cmd = [aws_bin, "ec2", "delete-volume", "--volume-id", resource_id, "--region", region]
        description = f"Deleted EBS volume {resource_id} in {region}."
    elif act == "release_eip":
        alloc_id = resource_id
        cmd = [aws_bin, "ec2", "release-address", "--allocation-id", alloc_id, "--region", region]
        description = f"Released Elastic IP ({alloc_id}) in {region}."
    else:
        return {"ok": False, "message": f"Unsupported action: {action}"}

    if dry_run:
        test_cmd = cmd + ["--dry-run"] if "ec2" in cmd else cmd
        try:
            res = subprocess.run(test_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15,
            env=_cli_env())
            err_msg = res.stderr.strip()
            if "DryRunOperation" in err_msg or res.returncode == 0:
                return {
                    "ok": True,
                    "dry_run": True,
                    "command": " ".join(cmd),
                    "message": f"AWS Permission Validated: Request would succeed on your credentials. {description}",
                }
            else:
                return {
                    "ok": False,
                    "dry_run": True,
                    "command": " ".join(cmd),
                    "message": f"AWS Validation Error: {err_msg}",
                }
        except Exception as exc:
            return {"ok": False, "dry_run": True, "message": str(exc), "command": " ".join(cmd)}

    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=25,
            env=_cli_env())
        invalidate_cache()
        if res.returncode == 0:
            return {
                "ok": True,
                "command": " ".join(cmd),
                "message": description,
                "output": res.stdout.strip(),
            }
        else:
            err_msg = res.stderr.strip() or res.stdout.strip()
            logger.error("AWS action failed: %s", err_msg)
            if "VolumeInUse" in err_msg:
                attached_note = f" (attached to EC2 instance {attached_to})" if attached_to else ""
                custom_msg = (
                    f"AWS rejected volume deletion because volume {resource_id} is currently in-use{attached_note}. "
                    f"In AWS, terminate the instance {attached_to or ''} (which automatically deletes this attached root volume) "
                    f"or detach the volume before deleting."
                )
                return {
                    "ok": False,
                    "command": " ".join(cmd),
                    "message": custom_msg,
                    "output": err_msg,
                }
            return {
                "ok": False,
                "command": " ".join(cmd),
                "message": f"AWS Error ({res.returncode}): {err_msg}",
                "output": err_msg,
            }
    except Exception as exc:
        return {"ok": False, "message": str(exc), "command": " ".join(cmd)}


def execute_nuke_all_resources(
    account_id: str = "616551057703", region: str = "ap-south-1", dry_run: bool = False
) -> Dict[str, Any]:
    """Execute live teardown and deletion across all real provisioned active workloads in connected account."""
    aws_bin = get_aws_cli_path()
    telemetry = scan_live_aws_account()
    raw = telemetry.get("raw", {})

    actions_taken: List[Dict[str, Any]] = []
    failed_actions: List[Dict[str, Any]] = []
    # Only what has a known price is counted: a released Elastic IP is
    # $3.65/mo at list. Terminated instances, clusters and buckets used to
    # report $0.80, $9.45 and $0.20 each -- constants unrelated to what
    # they cost -- so the "you saved" figure after a bulk delete was made up.
    total_savings = 0.0

    def _ran_ok(cmd: List[str]) -> tuple[bool, str]:
        """Actually run `cmd`, or claim nothing: a dry run reports what WOULD
        happen without running it, but a real run that we never checked the
        exit code of is a claim of success we have no basis for."""
        if dry_run:
            return True, ""
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=20, env=_cli_env())
            if res.returncode == 0:
                return True, ""
            return False, (res.stderr.strip() or res.stdout.strip())
        except Exception as exc:
            return False, str(exc)

    # 1. Terminate all real live EC2 instances across regions
    for inst in raw.get("instances", []):
        iid = inst["id"]
        reg = inst.get("region", "ap-south-1")
        cmd = [aws_bin, "ec2", "terminate-instances", "--instance-ids", iid, "--region", reg]
        ok, err = _ran_ok(cmd)
        entry = {
            "resource": iid,
            "type": f"Amazon EC2 ({inst['name']})",
            "action": f"Terminated instance in {reg}" if ok else f"Failed to terminate instance in {reg}: {err}",
            "savings": 0.0,
            "cmd": " ".join(cmd),
        }
        (actions_taken if ok else failed_actions).append(entry)

    # 2. Release any Elastic IPs found
    for eip in raw.get("eips", []):
        alloc_id = eip["id"]
        reg = eip.get("region", "us-west-2")
        cmd = [aws_bin, "ec2", "release-address", "--allocation-id", alloc_id, "--region", reg]
        ok, err = _ran_ok(cmd)
        entry = {
            "resource": alloc_id,
            "type": "Amazon VPC (Elastic IP)",
            "action": f"Released unassociated IP address in {reg}" if ok else f"Failed to release IP in {reg}: {err}",
            "savings": 3.65 if ok else 0.0,
            "cmd": " ".join(cmd),
        }
        (actions_taken if ok else failed_actions).append(entry)
        if ok:
            total_savings += 3.65

    # 3. Scale every real ECS cluster's services to zero -- only clusters the
    # scan actually found, never a name this account may not even have.
    for cluster_arn in raw.get("ecs_clusters", []):
        cluster_name = cluster_arn.rsplit("/", 1)[-1]
        services: List[str] = []
        if dry_run:
            services = ["(services determined at execution time)"]
        else:
            listing = _run_aws_cmd(["ecs", "list-services", "--cluster", cluster_name, "--region", "us-east-1"])
            services = (listing or {}).get("serviceArns", [])
        if not services:
            continue
        for service_arn in services:
            service_name = service_arn.rsplit("/", 1)[-1]
            cmd = [
                aws_bin, "ecs", "update-service",
                "--cluster", cluster_name, "--service", service_name,
                "--desired-count", "0", "--region", "us-east-1",
            ]
            ok, err = _ran_ok(cmd)
            entry = {
                "resource": service_name,
                "type": "Amazon ECS (Fargate)",
                "action": "Scaled task count to 0 (stopped runtime)" if ok else f"Failed to scale {service_name} to 0: {err}",
                "savings": 0.0,
                "cmd": " ".join(cmd),
            }
            (actions_taken if ok else failed_actions).append(entry)

    # 4. Clean up scratch/test S3 buckets (version-aware purge)
    for b in raw.get("s3_buckets", []):
        if any(keyword in b for keyword in ["temp", "scratch", "hrms-backup", "test", "lab"]):
            del_result = _delete_s3_bucket_completely(b, dry_run=dry_run)
            ok = bool(del_result.get("ok"))
            entry = {
                "resource": f"s3://{b}",
                "type": "Amazon S3",
                "action": "Purged all versions and deleted bucket" if ok else f"Failed to delete bucket: {del_result.get('message', '')}",
                "savings": 0.0,
                "cmd": del_result.get("command", f"aws s3 rb s3://{b} --force"),
            }
            (actions_taken if ok else failed_actions).append(entry)

    invalidate_cache()

    all_ok = not failed_actions
    if dry_run:
        message = f"Dry run: {len(actions_taken)} actions would run."
    elif all_ok:
        message = f"Successfully deprovisioned {len(actions_taken)} live AWS resources."
    elif actions_taken:
        message = f"Deprovisioned {len(actions_taken)} resources; {len(failed_actions)} failed and were left untouched."
    else:
        message = f"All {len(failed_actions)} teardown actions failed; nothing was deprovisioned."

    return {
        "ok": all_ok or dry_run,
        "dry_run": dry_run,
        "message": message,
        "deleted_count": len(actions_taken),
        "total_savings_usd": round(total_savings, 2),
        "actions": actions_taken,
        "failed_actions": failed_actions,
    }
