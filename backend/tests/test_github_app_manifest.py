"""Creating the GitHub App by GitHub's manifest flow.

The App's private key goes from GitHub to this server and into the
database sealed -- never through a person's clipboard. These check that
only the configured account's App is accepted, that a configured App
cannot be replaced, and that the stored set is what the App then runs on.
"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from whichcloud import app_credentials, github_app
from whichcloud.api import app


@pytest.fixture
def unconfigured(monkeypatch):
    for name in ("APP_ID", "APP_SLUG", "CLIENT_ID", "CLIENT_SECRET", "PRIVATE_KEY", "WEBHOOK_SECRET"):
        monkeypatch.setattr(github_app, name, "")
    monkeypatch.setattr(github_app, "_last_load", 0.0)
    saved: dict = {}
    monkeypatch.setattr(app_credentials, "save", lambda name, values: saved.__setitem__(name, values))
    monkeypatch.setattr(app_credentials, "load", lambda name: saved.get(name))
    monkeypatch.setenv("WHICHCLOUD_SECRETS_KEY", "x" * 40)
    from whichcloud import secrets

    secrets._cipher.cache_clear()
    yield saved
    secrets._cipher.cache_clear()


def _github(owner_login: str):
    real = httpx.Client

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/app-manifests/abc123/conversions"
        return httpx.Response(201, json={
            "id": 42, "slug": "whichcloud", "client_id": "Iv1.x", "client_secret": "cs",
            "webhook_secret": "wh", "pem": "-----BEGIN RSA PRIVATE KEY-----", "owner": {"login": owner_login},
        })

    return lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)})


def test_the_manifest_asks_for_exactly_the_deploy_permissions(unconfigured):
    res = TestClient(app).get("/api/github/app/manifest", headers={"x-forwarded-proto": "https", "host": "api.example.com"})
    assert res.status_code == 200 and "github.com/settings/apps/new" in res.text
    m = github_app.manifest("https://api.example.com", "")
    assert m["default_permissions"] == {"metadata": "read", "contents": "write", "pull_requests": "write", "workflows": "write"}
    assert m["redirect_url"] == "https://api.example.com/api/github/app/manifest/callback"
    assert m["request_oauth_on_install"] and m["callback_urls"] == ["https://api.example.com/api/github/oauth/callback"]


def test_the_owners_app_is_stored_and_used(unconfigured, monkeypatch):
    monkeypatch.setenv(github_app.OWNER_ENV, "itzmayank01")
    monkeypatch.setattr(github_app.httpx, "Client", _github("ItzMayank01"))
    res = TestClient(app).get("/api/github/app/manifest/callback?code=abc123")
    assert res.status_code == 200, res.text
    assert unconfigured["github_app"]["pem"].startswith("-----BEGIN")
    assert github_app.APP_SLUG == "whichcloud" and github_app.is_configured()
    # and once configured, nobody can replace it
    assert TestClient(app).get("/api/github/app/manifest").status_code == 409
    assert TestClient(app).get("/api/github/app/manifest/callback?code=abc123").status_code == 409


def test_someone_elses_app_is_discarded(unconfigured, monkeypatch):
    monkeypatch.setenv(github_app.OWNER_ENV, "itzmayank01")
    monkeypatch.setattr(github_app.httpx, "Client", _github("attacker"))
    res = TestClient(app).get("/api/github/app/manifest/callback?code=abc123")
    assert res.status_code == 400 and "not saved" in res.json()["detail"]
    assert unconfigured == {} and not github_app.APP_ID


def test_no_owner_configured_means_nothing_is_accepted(unconfigured, monkeypatch):
    monkeypatch.delenv(github_app.OWNER_ENV, raising=False)
    assert TestClient(app).get("/api/github/app/manifest/callback?code=abc123").status_code == 400
