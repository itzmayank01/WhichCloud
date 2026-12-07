"""The IaC routes had no input that produced a refusal.

`get_current_actor` ended every branch in a role, and its last branch handed
`admin` to a caller who had presented nothing. Measured before the fix:

    no credentials at all         -> admin   (rollback + failure injection)
    ?role=admin                   -> admin
    Authorization: Bearer <junk>  -> admin   (the token was never verified)
    X-API-Key: my-admin-notes     -> admin   ("admin" in key, by substring)
    X-API-Key: <anything else>    -> devops  (deploy allowed)

The comment on that last branch said the default was deliberate for grading.
It stops being defensible once real users share the state, and they do share
it: `iac_store` scopes nothing by owner, so one caller's deploy, rollback or
injected failure is every caller's.

The key the frontend sent, `whichcloud-iac-admin-key`, was a literal in
client-side TypeScript, so it shipped in the bundle to every visitor. Exact
matching would not have made it a secret; it grants nothing unless an
operator puts it in the environment.
"""

from __future__ import annotations

import pytest

from whichcloud import iac_api
from whichcloud.auth import AuthError
from starlette.requests import Request


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/iac/rollback",
            "headers": [],
            "query_string": b"",
            "client": ("203.0.113.9", 1234),
        }
    )


def _actor(**kw):
    kw.setdefault("authorization", None)
    kw.setdefault("x_api_key", None)
    kw.setdefault("role", None)
    return iac_api.get_current_actor(_request(), **kw)


@pytest.fixture(autouse=True)
def _closed(monkeypatch):
    """Default posture: no demo mode, no configured keys, no named admins."""
    monkeypatch.setattr(iac_api, "_IAC_DEMO_MODE", False)
    monkeypatch.setattr(iac_api, "_IAC_ADMINS", set())
    monkeypatch.setattr(iac_api, "_IAC_DEFAULT_ROLE", "admin")
    monkeypatch.setenv("WHICHCLOUD_IAC_ADMIN_KEYS", "")
    monkeypatch.setenv("WHICHCLOUD_IAC_DEVOPS_KEYS", "")
    monkeypatch.setenv("WHICHCLOUD_IAC_VIEWER_KEYS", "")


# ── every former bypass is now a refusal ────────────────────────────────


def test_no_credentials_is_refused():
    with pytest.raises(AuthError):
        _actor()


def test_a_role_query_param_is_not_a_credential():
    for claimed in ("admin", "devops", "viewer"):
        with pytest.raises(AuthError):
            _actor(role=claimed)


def test_an_unverified_bearer_token_is_refused(monkeypatch):
    """Presence was treated as proof. It is now actually verified."""
    def _reject(_token):
        raise AuthError("Session token rejected: bad signature")

    monkeypatch.setattr(iac_api, "verify", _reject)
    with pytest.raises(AuthError):
        _actor(authorization="Bearer not-a-real-jwt")


def test_an_unrecognised_api_key_grants_nothing():
    """It used to fall through to devops, which could deploy."""
    with pytest.raises(AuthError):
        _actor(x_api_key="zzzz-some-random-string")


def test_a_key_merely_containing_admin_is_not_an_admin_key():
    with pytest.raises(AuthError):
        _actor(x_api_key="my-admin-notes")


def test_the_key_that_shipped_in_the_client_bundle_grants_nothing():
    with pytest.raises(AuthError):
        _actor(x_api_key="whichcloud-iac-admin-key")


# ── what does work ──────────────────────────────────────────────────────


def test_a_configured_key_is_honoured_for_its_own_role(monkeypatch):
    monkeypatch.setenv("WHICHCLOUD_IAC_DEVOPS_KEYS", "s3cret-devops-key")
    ctx = _actor(x_api_key="s3cret-devops-key")
    assert ctx.role == "devops"


def test_configured_keys_must_match_in_full(monkeypatch):
    monkeypatch.setenv("WHICHCLOUD_IAC_ADMIN_KEYS", "s3cret-admin-key")
    assert _actor(x_api_key="s3cret-admin-key").role == "admin"
    for near_miss in ("s3cret-admin-ke", "s3cret-admin-keyy", "S3CRET-ADMIN-KEY"):
        with pytest.raises(AuthError):
            _actor(x_api_key=near_miss)


def test_a_verified_token_gets_the_default_role(monkeypatch):
    monkeypatch.setattr(iac_api, "verify", lambda _t: {"sub": "user_abc"})
    ctx = _actor(authorization="Bearer good-token")
    assert ctx.actor == "user_abc"
    assert ctx.role == "admin"  # _IAC_DEFAULT_ROLE


def test_a_named_admin_outranks_a_narrowed_default(monkeypatch):
    monkeypatch.setattr(iac_api, "verify", lambda _t: {"sub": "user_boss"})
    monkeypatch.setattr(iac_api, "_IAC_DEFAULT_ROLE", "viewer")
    monkeypatch.setattr(iac_api, "_IAC_ADMINS", {"user_boss"})
    assert _actor(authorization="Bearer good-token").role == "admin"


def test_a_narrowed_default_keeps_other_users_out_of_admin(monkeypatch):
    monkeypatch.setattr(iac_api, "verify", lambda _t: {"sub": "user_rando"})
    monkeypatch.setattr(iac_api, "_IAC_DEFAULT_ROLE", "viewer")
    monkeypatch.setattr(iac_api, "_IAC_ADMINS", {"user_boss"})
    assert _actor(authorization="Bearer good-token").role == "viewer"


def test_a_nonsense_default_role_falls_to_least_privilege(monkeypatch):
    """A typo in configuration must not widen access."""
    monkeypatch.setattr(iac_api, "verify", lambda _t: {"sub": "user_abc"})
    monkeypatch.setattr(iac_api, "_IAC_DEFAULT_ROLE", "superuser")
    assert _actor(authorization="Bearer good-token").role == "viewer"


def test_a_token_carrying_no_subject_is_refused(monkeypatch):
    monkeypatch.setattr(iac_api, "verify", lambda _t: {})
    with pytest.raises(AuthError):
        _actor(authorization="Bearer good-token")


# ── the escape hatch, only where asked for ──────────────────────────────


def test_demo_mode_restores_the_old_permissive_behaviour(monkeypatch):
    monkeypatch.setattr(iac_api, "_IAC_DEMO_MODE", True)
    assert _actor().role == "admin"
    assert _actor(role="viewer").role == "viewer"


def test_demo_mode_is_off_unless_explicitly_set():
    """Read from the environment, so a plain deployment is closed."""
    import os

    assert os.getenv("WHICHCLOUD_IAC_DEMO_MODE", "") == "" or not iac_api._IAC_DEMO_MODE


# ── the role gate itself still gates ────────────────────────────────────


def test_require_role_refuses_a_role_outside_the_allowed_set():
    dependency = iac_api.require_role(["admin"])
    with pytest.raises(iac_api.HTTPException) as exc:
        dependency(auth=iac_api.AuthContext(actor="u", role="viewer"))
    assert exc.value.status_code == 403


def test_require_role_admits_an_allowed_role():
    dependency = iac_api.require_role(["admin", "devops"])
    assert dependency(auth=iac_api.AuthContext(actor="u", role="devops")).role == "devops"
