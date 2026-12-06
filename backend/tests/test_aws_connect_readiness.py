"""/connect/aws was a dead end, and the page could not say why.

Connecting works by assuming a role in the caller's OWN account, so the
deployment needs an AWS identity of its own to assume it from, and the
caller's trust policy has to name that account. `our_account_id()` asks STS
for it. With no credentials on the deployment that call fails, the id is
empty, and the page refuses -- correctly.

What it could not do is say WHICH fault it hit. Missing credentials, a
deleted access key, a mismatched secret, an expired session token, a denied
sts:GetCallerIdentity and an unreachable AWS are six different faults with
six different fixes; `our_account_id()` swallowed all of them into "" and
the page hedged: "that USUALLY means the backend is missing AWS
credentials". It named the wrong one five times out of six, to the only
person who can fix it.

These also pin the other half: that the moment a real identity is present,
the flow completes -- the account reaches the trust policy, the external id
is bound to it, and the page stops refusing.
"""

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, NoCredentialsError

from whichcloud.connections import aws


@pytest.fixture(autouse=True)
def cold(monkeypatch):
    """No memoised answer and no env override leaking in from the host."""
    monkeypatch.setattr(aws, "_discovered_account_id", "")
    monkeypatch.setattr(aws, "_identity_problem", "")
    monkeypatch.delenv("WHICHCLOUD_AWS_ACCOUNT_ID", raising=False)


def _sts_raising(exc):
    """boto3.client('sts').get_caller_identity() raising `exc`."""

    class _Client:
        def get_caller_identity(self):
            raise exc

    class _Boto3:
        @staticmethod
        def client(name, *a, **kw):
            return _Client()

    return _Boto3


def _client_error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "GetCallerIdentity")


def _install(monkeypatch, exc):
    import sys

    monkeypatch.setitem(sys.modules, "boto3", _sts_raising(exc))


# ── the fault, named ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "exc, expected",
    [
        (NoCredentialsError(), "no AWS credentials"),
        (_client_error("InvalidClientTokenId"), "access key as unknown"),
        (_client_error("SignatureDoesNotMatch"), "secret access key does not match"),
        (_client_error("ExpiredToken"), "expired"),
        (_client_error("AccessDenied"), "not allowed to call sts:GetCallerIdentity"),
        (
            EndpointConnectionError(endpoint_url="https://sts.amazonaws.com"),
            "could not reach AWS",
        ),
    ],
)
def test_each_fault_is_reported_as_itself(monkeypatch, exc, expected):
    _install(monkeypatch, exc)

    assert aws.our_account_id() == ""
    problem = aws.identity_problem()
    assert expected in problem, f"{type(exc).__name__} reported as: {problem}"


def test_an_unexpected_fault_still_says_something_actionable(monkeypatch):
    """Never a 500, and never a blank refusal either."""
    _install(monkeypatch, RuntimeError("boom"))

    assert aws.our_account_id() == ""
    assert "RuntimeError" in aws.identity_problem()


def test_a_failure_is_never_memoised(monkeypatch):
    """Credentials arriving late must not need a restart.

    Only a successful answer is cached: an account id cannot change under a
    running process, but a failure is usually transient.
    """
    _install(monkeypatch, NoCredentialsError())
    assert aws.our_account_id() == ""

    import sys

    class _Ok:
        @staticmethod
        def client(name, *a, **kw):
            class _C:
                def get_caller_identity(self):
                    return {"Account": "123456789012"}

            return _C()

    monkeypatch.setitem(sys.modules, "boto3", _Ok)
    assert aws.our_account_id() == "123456789012", "a transient failure stuck"
    assert aws.identity_problem() == ""


# ── and that it works the moment an identity exists ─────────────────────


def test_an_identity_reaches_the_trust_policy(monkeypatch):
    """The account the customer's role must trust comes from STS."""
    import json
    import sys

    class _Ok:
        @staticmethod
        def client(name, *a, **kw):
            class _C:
                def get_caller_identity(self):
                    return {"Account": "210987654321"}

            return _C()

    monkeypatch.setitem(sys.modules, "boto3", _Ok)

    external_id = aws.new_external_id()
    policy = json.loads(aws.trust_policy(external_id))
    statement = policy["Statement"][0]

    assert statement["Principal"]["AWS"] == "arn:aws:iam::210987654321:root"
    assert statement["Action"] == "sts:AssumeRole"
    # The external id is what stops anyone else's role ARN being used
    # against this account, so it has to be bound as a condition.
    assert statement["Condition"]["StringEquals"]["sts:ExternalId"] == external_id
    assert aws.identity_problem() == ""


def test_the_env_override_still_wins(monkeypatch):
    """For a deployment whose customers trust a different account."""
    monkeypatch.setenv("WHICHCLOUD_AWS_ACCOUNT_ID", "999988887777")
    assert aws.our_account_id() == "999988887777"
    assert aws.identity_problem() == ""
    assert "999988887777" in aws.trust_policy("ext-1")


def test_the_permission_policy_asks_for_nothing_that_writes():
    """What the banner promises a reader before they commit."""
    import json

    policy = json.loads(aws.permission_policy())
    for statement in policy["Statement"]:
        actions = statement["Action"]
        actions = [actions] if isinstance(actions, str) else actions
        for action in actions:
            verb = action.split(":", 1)[1]
            assert verb.startswith(("Get", "Describe", "List")), (
                f"{action} is not a read"
            )


# ── the route the page actually consumes ────────────────────────────────


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from whichcloud.api import app
    from whichcloud.auth import finops_owner

    app.dependency_overrides[finops_owner] = lambda: "readiness-test-owner"
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_setup_tells_the_page_why_it_cannot_connect(client, monkeypatch):
    _install(monkeypatch, NoCredentialsError())

    body = client.post(
        "/api/connections/setup", json={"provider": "aws", "config": {}}
    ).json()

    assert body["our_account_id"] == ""
    assert "no AWS credentials" in body["identity_problem"]
    # Still hands back what IS knowable: the page shows a reader what
    # connecting would be allowed to see before they commit to it.
    assert body["grants"]


def test_setup_is_complete_the_moment_an_identity_exists(client, monkeypatch):
    """Everything the page needs to finish the flow, in one response."""
    import json
    import sys

    class _Ok:
        @staticmethod
        def client(name, *a, **kw):
            class _C:
                def get_caller_identity(self):
                    return {"Account": "210987654321"}

            return _C()

    monkeypatch.setattr(aws, "_discovered_account_id", "")
    monkeypatch.setitem(sys.modules, "boto3", _Ok)

    body = client.post(
        "/api/connections/setup", json={"provider": "aws", "config": {}}
    ).json()

    assert body["our_account_id"] == "210987654321"
    assert body["identity_problem"] == ""
    assert body["external_id"], "the role is assumed with this; it cannot be blank"

    # Step one is the trust policy the caller pastes into their own account.
    # It has to name the account above, or the role they build cannot be
    # assumed by anything -- which is the failure the whole page exists to
    # avoid walking someone into.
    trust = json.loads(body["steps"][0]["snippet"])
    statement = trust["Statement"][0]
    assert statement["Principal"]["AWS"] == "arn:aws:iam::210987654321:root"
    assert (
        statement["Condition"]["StringEquals"]["sts:ExternalId"]
        == body["external_id"]
    )
    assert "not configured" not in body["steps"][0]["snippet"]


def test_the_external_id_is_stable_across_reloads(client, monkeypatch):
    """Reloading the page must not invalidate a role already created."""
    import sys

    class _Ok:
        @staticmethod
        def client(name, *a, **kw):
            class _C:
                def get_caller_identity(self):
                    return {"Account": "210987654321"}

            return _C()

    monkeypatch.setitem(sys.modules, "boto3", _Ok)

    first = client.post(
        "/api/connections/setup", json={"provider": "aws", "config": {}}
    ).json()["external_id"]
    second = client.post(
        "/api/connections/setup", json={"provider": "aws", "config": {}}
    ).json()["external_id"]

    assert first and first == second
