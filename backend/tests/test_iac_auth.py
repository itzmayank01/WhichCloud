"""`/api/iac/*` authentication, which previously granted admin to anyone.

Every one of these assertions failed before the rewrite, against the
deployed service as well as locally. `get_current_actor` resolved a role
four ways and all four ended at admin:

  * `if "admin" in key` -- a substring test on a caller-supplied string,
    so `X-API-Key: not-an-admin` was an admin credential; an unrecognised
    key fell through to `devops` instead of being refused; and the only
    key the product used, `whichcloud-iac-admin-key`, was a string literal
    in lib/api.ts and so in the browser bundle of every visitor.
  * any non-empty Bearer token, with no signature check whatsoever.
  * `?role=admin`, straight off the query string.
  * the default return, reached by sending nothing at all.

Behind that sat `/deploy`, `/rollback`, `/drift-detection` and
`/simulate-failure`.

The rule now: reads are public (the /environments page is a public
demonstration and all its GETs are viewer-level), writes need a real
credential.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from whichcloud.api import app

ADMIN_KEY = "issued-admin-key-a91f"
VIEWER_KEY = "issued-viewer-key-3d70"

WRITES = (
    ("/api/iac/deploy", {"environment_name": "dev", "dry_run_only": True}),
    ("/api/iac/rollback", {"environment_name": "dev"}),
    ("/api/iac/drift-detection", {"environment_name": "dev"}),
    (
        "/api/iac/simulate-failure",
        {"environment_name": "dev", "scenario": "az_outage"},
    ),
)


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def _issued_keys(monkeypatch):
    monkeypatch.setenv(
        "WHICHCLOUD_IAC_API_KEYS", f"{ADMIN_KEY}:admin,{VIEWER_KEY}:viewer"
    )
    monkeypatch.delenv("WHICHCLOUD_IAC_OPEN_DEMO", raising=False)


@pytest.mark.parametrize("path,payload", WRITES)
def test_an_anonymous_caller_cannot_change_anything(client, path, payload):
    """Sending no credential at all used to return admin."""
    assert client.post(path, json=payload).status_code == 403


@pytest.mark.parametrize("path,payload", WRITES)
def test_a_made_up_key_is_refused(client, path, payload):
    """`"admin" in key` made this string a valid admin credential."""
    resp = client.post(path, json=payload, headers={"X-API-Key": "not-an-admin"})
    assert resp.status_code == 401


@pytest.mark.parametrize("path,payload", WRITES)
def test_an_unsigned_bearer_token_is_refused(client, path, payload):
    """Any non-empty token was accepted as an admin session, unverified."""
    resp = client.post(
        path, json=payload, headers={"Authorization": "Bearer junk.token.here"}
    )
    assert resp.status_code == 401


@pytest.mark.parametrize("path,payload", WRITES)
def test_a_role_cannot_be_claimed_in_the_query_string(client, path, payload):
    """`?role=admin` was enough. It is not a credential."""
    assert client.post(f"{path}?role=admin", json=payload).status_code == 403


def test_the_old_hardcoded_key_no_longer_works(client):
    """`whichcloud-iac-admin-key` shipped in the browser bundle. Anyone who
    opened devtools on the deployed site had it, so it must stay dead even
    if someone reintroduces substring matching."""
    resp = client.post(
        "/api/iac/rollback",
        json={"environment_name": "dev"},
        headers={"X-API-Key": "whichcloud-iac-admin-key"},
    )
    assert resp.status_code == 401


def test_reads_stay_open_so_the_public_demo_still_works(client):
    """The /environments page signs nobody in and must keep rendering."""
    for path in (
        "/api/iac/environments",
        "/api/iac/metrics",
        "/api/iac/deployments",
        "/api/iac/terraform/dev",
    ):
        assert client.get(path).status_code == 200, path


def test_an_issued_key_still_grants_its_own_role_and_no_more(client):
    """The viewer key reads and is refused a write: 403 (authenticated,
    not permitted) rather than 401, which is the distinction the old code
    could not make because an unknown key silently became devops."""
    assert client.get("/api/iac/environments", headers={"X-API-Key": VIEWER_KEY}).status_code == 200

    refused = client.post(
        "/api/iac/deploy",
        json={"environment_name": "dev", "dry_run_only": True},
        headers={"X-API-Key": VIEWER_KEY},
    )
    assert refused.status_code == 403

    allowed = client.post(
        "/api/iac/deploy",
        json={"environment_name": "dev", "dry_run_only": True},
        headers={"X-API-Key": ADMIN_KEY},
    )
    assert allowed.status_code == 200


def test_no_configured_keys_means_no_key_opens_anything(client, monkeypatch):
    """An unset variable must read as "no keys were issued", not as "any
    key will do"."""
    monkeypatch.delenv("WHICHCLOUD_IAC_API_KEYS", raising=False)
    resp = client.post(
        "/api/iac/rollback",
        json={"environment_name": "dev"},
        headers={"X-API-Key": ADMIN_KEY},
    )
    assert resp.status_code == 401


def test_the_open_demo_switch_is_opt_in(client, monkeypatch):
    """A deployment may deliberately open this for a walkthrough. The
    point is that it is a decision someone makes, not the default."""
    monkeypatch.setenv("WHICHCLOUD_IAC_OPEN_DEMO", "1")
    resp = client.post("/api/iac/drift-detection", json={"environment_name": "dev"})
    assert resp.status_code == 200
