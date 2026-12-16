"""AWS, connected by a role we are trusted to assume.

No access keys. The user creates a role in their own account whose trust
policy names our account as principal and requires an external id we
generated; we call AssumeRole and get credentials that expire in an hour.
They can revoke it from their side at any moment, and there is nothing of
theirs sitting in our database to leak.

THE EXTERNAL ID IS NOT DECORATION. Without it, any customer of ours could
give us the ARN of a role belonging to somebody else who had trusted us,
and we would dutifully assume it and read a stranger's bill -- the
confused deputy problem, which is exactly what AWS documents external ids
to prevent. So it is generated HERE, per connection, from a CSPRNG, and
never accepted from the caller.

Costs are read through Cost Explorer rather than a CUR export in S3. A
CUR means the user configures an export, waits up to 24 hours for the
first file, and grants us bucket access; Cost Explorer is one API call
against data they already have, and it returns amortized and blended
alongside unblended, which is precisely what a CUR would have been parsed
for. It bills $0.01 per request, which is disclosed rather than hidden.
"""

from __future__ import annotations

import secrets as _random
from datetime import date, timedelta
from decimal import Decimal
from typing import Iterator

from .models import BillingFact, Setup, SetupStep, VerifyResult

#: The AWS account this service runs as. The user's trust policy has to
#: name it, so it has to be correct for the instructions to be correct --
#: and instructions containing a placeholder are worse than no
#: instructions, because they look complete and fail at the last step.
import os

_ACCOUNT_ID_ENV = "WHICHCLOUD_AWS_ACCOUNT_ID"

#: Memoised answer from STS. Only a successful answer is kept: an
#: account id cannot change under a running process, but a failure is
#: usually transient (no network yet, a throttle, credentials arriving
#: late), and caching one would turn a blip into an outage that lasts
#: until someone restarts the service.
_discovered_account_id: str = ""

#: Why the last `our_account_id()` attempt came back empty, in words an
#: operator can act on. Read by `/api/connections/setup` so the page can
#: state the actual fault instead of guessing at it.
_identity_problem: str = ""

#: STS error codes, mapped to the thing to go and fix. Keyed rather than
#: echoed: AWS's own message is written for a developer holding a stack
#: trace, and the raw text can carry the access key id.
_IDENTITY_FAULTS = {
    "InvalidClientTokenId": (
        "AWS rejected this deployment's access key as unknown. The key was "
        "probably deleted, or belongs to a different partition."
    ),
    "SignatureDoesNotMatch": (
        "AWS rejected this deployment's signature, which means the secret "
        "access key does not match the access key id."
    ),
    "UnrecognizedClientException": (
        "AWS did not recognise this deployment's credentials."
    ),
    "ExpiredToken": (
        "This deployment's AWS session token has expired. Temporary "
        "credentials need refreshing, or a long-lived key."
    ),
    "ExpiredTokenException": (
        "This deployment's AWS session token has expired. Temporary "
        "credentials need refreshing, or a long-lived key."
    ),
    "AccessDenied": (
        "This deployment's AWS credentials are valid but are not allowed to "
        "call sts:GetCallerIdentity."
    ),
}


def identity_problem() -> str:
    """Why this deployment has no AWS identity, or "" when it has one.

    Separate from `our_account_id()` because that returns a string and its
    emptiness is the only thing a caller could previously inspect -- which
    left the UI saying "that USUALLY means the backend is missing AWS
    credentials". Missing, invalid, expired, denied and unreachable are
    five different faults with five different fixes, and the one message
    covering all of them named the wrong one four times out of five.
    """
    if our_account_id():
        return ""
    return _identity_problem or (
        "This deployment has no AWS credentials configured."
    )


def our_account_id() -> str:
    """The account whose credentials this deployment holds.

    Asked of AWS rather than configured, because this deployment cannot
    do anything useful without AWS credentials anyway: assuming a
    customer's role IS the product. Given that those credentials exist,
    their account id is a fact STS will state on request -- so requiring
    an operator to also type it into an env var adds a second source of
    truth that can only ever disagree with the first.

    That disagreement is not hypothetical. It is exactly the failure this
    replaced: the variable was never set on the deployment, so every user
    was shown a trust policy naming a placeholder, created a role from
    it, and could not connect -- with nothing in the UI able to explain
    why, because from the app's side a missing env var and a misconfigured
    one look the same.

    The env var still wins when set, for the case this cannot serve: a
    deployment fronted by credentials from one account that intends
    customers to trust a different one (a dedicated trust account, or a
    role chain). Setting it is now an override, not a prerequisite.
    """
    configured = os.getenv(_ACCOUNT_ID_ENV, "").strip()
    if configured:
        return configured

    global _discovered_account_id
    if _discovered_account_id:
        return _discovered_account_id

    global _identity_problem
    try:
        import boto3
        from botocore.exceptions import (
            ClientError,
            EndpointConnectionError,
            NoCredentialsError,
            PartialCredentialsError,
        )
    except ImportError:
        _identity_problem = (
            "The backend is running without boto3 installed, so it cannot "
            "talk to AWS at all."
        )
        return ""

    try:
        found = str(boto3.client("sts").get_caller_identity().get("Account", ""))
    except (NoCredentialsError, PartialCredentialsError):
        _identity_problem = (
            "This deployment has no AWS credentials configured, so it has no "
            "identity for your role to trust."
        )
        return ""
    except EndpointConnectionError:
        _identity_problem = (
            "This deployment could not reach AWS to ask which account its "
            "credentials belong to. That is usually a network fault and "
            "usually temporary."
        )
        return ""
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        _identity_problem = _IDENTITY_FAULTS.get(
            code, f"AWS refused this deployment's identity check ({code})."
        )
        return ""
    except Exception as exc:
        # Still never a 500: every caller keeps its "not configured" path,
        # and nothing is cached, so the next request tries again.
        _identity_problem = (
            f"This deployment could not determine its AWS identity "
            f"({type(exc).__name__})."
        )
        return ""

    _identity_problem = ""
    _discovered_account_id = found
    return found

#: What we ask for. Strictly read-only: Cost Explorer totals + read-only
#: inventory metadata so FinOps Live can map real EC2, EBS, VPC, S3, RDS, ECS,
#: Lambda, and DynamoDB spend and idle waste. Nothing can read object contents,
#: query database data, or modify/delete any resource.
POLICY_ACTIONS = [
    "ce:GetCostAndUsage",
    "ce:GetDimensionValues",
    "ce:GetCostForecast",
    "ce:GetRightsizingRecommendation",
    "ec2:DescribeInstances",
    "ec2:DescribeVolumes",
    "ec2:DescribeAddresses",
    "ec2:DescribeVpcs",
    "ec2:DescribeRegions",
    "s3:ListAllMyBuckets",
    "ecs:ListClusters",
    "lambda:ListFunctions",
    "dynamodb:ListTables",
    "rds:DescribeDBInstances",
]


def new_external_id() -> str:
    """A per-connection secret the user pastes into their trust policy.

    Generated here and never accepted from the caller: an external id the
    caller chooses is one an attacker chooses, which defeats the entire
    point of having one.
    """
    return f"whichcloud-{_random.token_urlsafe(24)}"


def trust_policy(external_id: str) -> str:
    import json

    account = our_account_id() or "<WhichCloud AWS account not configured>"
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"AWS": f"arn:aws:iam::{account}:root"},
                    "Action": "sts:AssumeRole",
                    "Condition": {"StringEquals": {"sts:ExternalId": external_id}},
                }
            ],
        },
        indent=2,
    )


def permission_policy() -> str:
    import json

    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {"Effect": "Allow", "Action": POLICY_ACTIONS, "Resource": "*"}
            ],
        },
        indent=2,
    )


def setup(config: dict) -> Setup:
    external_id = config.get("external_id", "")
    return Setup(
        grants=(
            "Read-only access to two things: your Cost Explorer totals, and "
            "an inventory of what you are running — the names, sizes and "
            "regions of your EC2 instances, EBS volumes, elastic IPs, VPCs, "
            "S3 buckets, RDS databases, ECS clusters, Lambda functions and "
            "DynamoDB tables. The inventory is what lets idle spend be "
            "attributed to the resource causing it. It cannot read what is "
            "inside any of them — no object contents, no database rows, no "
            "function code — and it cannot create, change or delete "
            "anything. Revoke it by deleting the role."
        ),
        stores_secret=False,
        steps=[
            SetupStep(
                title="Create a role in your AWS account",
                body=(
                    "IAM → Roles → Create role → Custom trust policy. Paste "
                    "this as the trust policy. The external id is unique to "
                    "this connection and is what stops anyone else's role "
                    "ARN from being used against your account."
                ),
                snippet=trust_policy(external_id),
                language="json",
            ),
            SetupStep(
                title="Attach these permissions",
                body=(
                    "Create an inline policy on the role. This is everything "
                    "we ask for — Cost Explorer reads, nothing else."
                ),
                snippet=permission_policy(),
                language="json",
            ),
            SetupStep(
                title="Turn Cost Explorer on, if it is not already",
                body=(
                    "Billing → Cost Explorer → Enable. The first enablement "
                    "can take up to 24 hours to backfill history. Queries "
                    "cost $0.01 each; we make one per sync."
                ),
            ),
            SetupStep(
                title="Paste the role ARN back here",
                body="Copy it from the role's summary page.",
                snippet="arn:aws:iam::<your-account-id>:role/WhichCloudCostRole",
            ),
        ],
    )


def _normalize_role_arn(raw: str) -> str:
    val = (raw or "").strip()
    if val.isdigit() and len(val) == 12:
        return f"arn:aws:iam::{val}:role/WhichCloudCostRole"
    return val


def _session(config: dict):
    """Short-lived credentials from the user's role, or a clear failure."""
    import boto3
    from botocore.exceptions import ClientError

    role_arn = _normalize_role_arn(config.get("role_arn") or "")
    external_id = (config.get("external_id") or "").strip()
    if not role_arn:
        raise ValueError("No role ARN has been set for this connection.")
    if not external_id:
        raise ValueError("This connection has no external id, so it cannot be assumed.")

    sts = boto3.client("sts")
    try:
        assumed = sts.assume_role(
            RoleArn=role_arn,
            RoleSessionName="whichcloud-cost-sync",
            ExternalId=external_id,
            DurationSeconds=3600,
        )
    except ClientError as exc:
        raise ValueError(_explain(exc, role_arn=role_arn, external_id=external_id)) from exc

    creds = assumed["Credentials"]
    return boto3.Session(
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
    )


def _explain(exc, role_arn: str = "", external_id: str = "") -> str:
    """AWS's errors, turned into the exact thing to go and fix."""
    err = exc.response.get("Error", {})
    code = err.get("Code", "")
    raw_msg = err.get("Message", "")
    if code == "AccessDenied":
        if "no identity-based policy allows the sts:AssumeRole action" in raw_msg:
            return (
                "WhichCloud's backend IAM identity does not have sts:AssumeRole permission yet. "
                "That is on our side, not yours."
            )
        acct_hint = f" (trusting AWS account {our_account_id()})" if our_account_id() else ""
        arn_hint = f" Role attempted: {role_arn}." if role_arn else ""
        return (
            f"AWS refused AssumeRole{acct_hint}.{arn_hint} "
            "Check these 3 things in AWS CloudShell: "
            "(1) Run `aws sts get-caller-identity --query Account --output text` to confirm you are "
            "signed into the same 12-digit AWS account ID you typed above. "
            "(2) If WhichCloudCostRole already existed from an earlier attempt, re-run the updated "
            "CloudShell command — it updates the trust policy with your current External ID. "
            "(3) If you just created the role, wait ~15 seconds for IAM propagation and click Check now."
        )
    if code in ("InvalidClientTokenId", "SignatureDoesNotMatch"):
        return (
            "This deployment's own AWS credentials are missing or wrong, "
            "so it cannot assume anyone's role. That is our side, not "
            "yours."
        )
    if code == "DataUnavailableException":
        return (
            "Cost Explorer has no data for this account yet. It takes up "
            "to 24 hours after first enabling it."
        )
    return f"AWS refused: {raw_msg or code}"


def verify(config: dict, secret: str = "") -> VerifyResult:
    try:
        session = _session(config)
        who = session.client("sts").get_caller_identity()
    except ValueError as exc:
        return VerifyResult(ok=False, message=str(exc))
    except Exception as exc:                      # network, clock skew, bad ARN shape
        return VerifyResult(ok=False, message=f"Could not reach AWS: {exc}")

    return VerifyResult(
        ok=True,
        account_id=who.get("Account", ""),
        message=f"Assumed {who.get('Arn', 'the role')} successfully.",
    )


#: Cost Explorer groups by at most two dimensions per call, so this is
#: the pair worth spending them on: what, and where.
_GROUPS = [
    {"Type": "DIMENSION", "Key": "SERVICE"},
    {"Type": "DIMENSION", "Key": "REGION"},
]

#: Cost Explorer's own name for a line's purchase type.
_PURCHASE = {
    "On Demand": "on_demand", "OnDemand": "on_demand",
    "Reserved": "reserved", "Standard Reserved Instances": "reserved",
    "Savings Plan": "savings_plan", "SavingsPlans": "savings_plan",
    "Spot": "spot", "Spot Instances": "spot",
}


def fetch(config: dict, secret: str, start: date, end: date) -> Iterator[BillingFact]:
    """Daily costs between start and end, end exclusive.

    Asks for all three cost metrics in one call. Cost Explorer returns
    them per group, which is what makes the amortised/unblended toggle in
    the report a read rather than an estimate.
    """
    yield from fetch_with_client(_session(config).client("ce"), start, end)


def fetch_with_client(client, start: date, end: date) -> Iterator[BillingFact]:
    """`fetch`, for a caller already holding a Cost Explorer client --
    the live scan, which has assumed the role once for all its reads."""
    token = None
    while True:
        request = {
            "TimePeriod": {"Start": start.isoformat(), "End": end.isoformat()},
            "Granularity": "DAILY",
            "Metrics": ["UnblendedCost", "AmortizedCost", "BlendedCost", "UsageQuantity"],
            "GroupBy": _GROUPS,
        }
        if token:
            request["NextPageToken"] = token
        page = client.get_cost_and_usage(**request)

        for period in page.get("ResultsByTime", []):
            day = date.fromisoformat(period["TimePeriod"]["Start"])
            for cell in period.get("Groups", []):
                service, region = (cell.get("Keys", []) + ["", ""])[:2]
                metrics = cell.get("Metrics", {})
                fact = BillingFact(
                    usage_date=day,
                    service=service,
                    region=region,
                    unblended_usd=_amount(metrics.get("UnblendedCost")),
                    amortized_usd=_amount(metrics.get("AmortizedCost")),
                    blended_usd=_amount(metrics.get("BlendedCost")),
                    usage_amount=_amount(metrics.get("UsageQuantity")),
                    usage_unit=(metrics.get("UsageQuantity") or {}).get("Unit", ""),
                )
                # A day with no spend in a service is a row Cost Explorer
                # still returns. Keeping them would triple the table for
                # no added truth.
                if fact.unblended_usd or fact.amortized_usd:
                    yield fact

        token = page.get("NextPageToken")
        if not token:
            break


def _amount(metric: dict | None) -> Decimal:
    if not metric:
        return Decimal(0)
    try:
        return Decimal(str(metric.get("Amount", "0")))
    except Exception:
        return Decimal(0)


def default_window() -> tuple[date, date]:
    """The last 90 days. Cost Explorer keeps 12 months of daily data, but
    a first sync that pulls all of it is slow and mostly unread; the
    report's own range control asks for more when it needs it."""
    today = date.today()
    return today - timedelta(days=90), today + timedelta(days=1)
