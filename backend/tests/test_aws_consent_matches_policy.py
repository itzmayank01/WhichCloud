"""The consent text and the IAM policy must describe the same thing.

The AWS connection asks the reader to paste a policy into their own account
and tells them, in a sentence above it, what they are agreeing to. Those two
are written in different places and nothing but these tests keeps them in
step.

They had already drifted. The sentence said "Read-only access to your AWS
Cost Explorer totals. It cannot see your resources" while the policy it sat
above asked for ec2:DescribeInstances, s3:ListAllMyBuckets,
rds:DescribeDBInstances and six more. Every one of those reads resources.
Someone granted that role on the strength of a sentence that was not true of
it, which makes the consent worthless however read-only the policy is.

So these are not style checks. Widening the policy is allowed; widening it
while leaving the promise behind is not.
"""

import pytest

from whichcloud.connections.aws import POLICY_ACTIONS, permission_policy, setup

#: Namespaces whose Describe/List calls return an inventory of resources —
#: what exists, how big, and where. Not their contents.
INVENTORY_NAMESPACES = {"ec2", "s3", "ecs", "lambda", "dynamodb", "rds"}

#: Reads of what is INSIDE a resource, or of a credential. None of these is
#: needed to attribute a bill, and each is how a read-only role turns into a
#: data breach. lambda:GetFunction is here deliberately: it hands back a
#: presigned URL to the deployment package, which is the source code.
DATA_PLANE_ACTIONS = {
    "s3:GetObject",
    "s3:GetObjectVersion",
    "dynamodb:GetItem",
    "dynamodb:BatchGetItem",
    "dynamodb:Query",
    "dynamodb:Scan",
    "lambda:GetFunction",
    "lambda:GetFunctionConfiguration",
    "rds-data:ExecuteStatement",
    "secretsmanager:GetSecretValue",
    "ssm:GetParameter",
    "ssm:GetParameters",
    "kms:Decrypt",
    "ec2:GetConsoleOutput",
    "ec2:GetPasswordData",
}

CONSENT = setup({"external_id": "whichcloud-test"}).grants


def _namespaces() -> set[str]:
    return {action.split(":", 1)[0] for action in POLICY_ACTIONS}


def test_the_promise_does_not_deny_what_the_policy_asks_for():
    reads_inventory = bool(_namespaces() & INVENTORY_NAMESPACES)
    assert reads_inventory, (
        "Policy no longer reads any inventory. That is fine, but rewrite the "
        "consent text and this test together rather than leaving the text "
        "describing a wider grant than is taken."
    )
    lowered = CONSENT.lower()
    assert "cannot see your resources" not in lowered
    assert "inventory" in lowered, (
        "The policy lists the reader's resources. The sentence they agree to "
        "has to say so."
    )


def test_the_promise_names_every_service_it_reaches_into():
    """Not a vague 'and related services'. The reader should be able to read
    the sentence and know, without opening the JSON, which parts of their
    account are in scope."""
    lowered = CONSENT.lower()
    missing = [
        name
        for namespace, name in {
            "ec2": "ec2",
            "s3": "s3",
            "rds": "rds",
            "ecs": "ecs",
            "lambda": "lambda",
            "dynamodb": "dynamodb",
        }.items()
        if namespace in _namespaces() and name not in lowered
    ]
    assert not missing, f"consent text never mentions: {missing}"


def test_nothing_in_the_policy_can_change_anything():
    """A cost reader that can write is not a cost reader. Describe, List and
    Get are the only verbs that belong here."""
    writers = [
        action
        for action in POLICY_ACTIONS
        if not action.split(":", 1)[1].startswith(("Describe", "List", "Get"))
    ]
    assert not writers, f"these can modify or are not plainly reads: {writers}"


def test_nothing_in_the_policy_can_read_data_or_secrets():
    overlap = sorted(set(POLICY_ACTIONS) & DATA_PLANE_ACTIONS)
    assert not overlap, (
        f"these read the contents of a resource, not its bill: {overlap}. "
        "The consent text promises the opposite."
    )


def test_the_promise_still_claims_the_two_things_that_make_it_safe():
    lowered = CONSENT.lower()
    assert "cannot" in lowered and "change" in lowered, (
        "The reader is told it cannot change anything; keep saying it while "
        "it stays true."
    )
    assert "revoke" in lowered, "Say how to take the access away."


def test_the_policy_shown_is_the_policy_described():
    """The JSON the reader pastes must hold exactly POLICY_ACTIONS — no
    quietly wider Action list reaching the console than the constant these
    tests check."""
    import json

    doc = json.loads(permission_policy())
    statements = doc["Statement"]
    assert len(statements) == 1
    assert statements[0]["Action"] == POLICY_ACTIONS
    assert statements[0]["Effect"] == "Allow"


@pytest.mark.parametrize("action", POLICY_ACTIONS)
def test_every_action_is_namespaced(action: str):
    namespace, _, verb = action.partition(":")
    assert namespace and verb, f"malformed action {action!r}"
    assert "*" not in action, f"no wildcards: {action!r}"
