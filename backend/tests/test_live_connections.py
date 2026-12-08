"""Real Azure and GCP connections, and the AWS figures that used to be made up.

What these pin down, each of which was broken before:

  * Azure's connect page sent `app_id`, which nothing read, so every
    connection made through the page failed with "Missing appId".
  * A verified Azure connection stored its client secret in plain JSONB.
  * GCP's connect page never sent the export table name the backend
    required, so every GCP connection failed.
  * `/api/finops/*` answered 501 for Azure and GCP: connected, then empty.
  * AWS's breakdown priced every instance at $8.50 and every bucket at
    $0.20, counted running instances' root volumes as waste, and drew a
    planning chart from constants.

No test reaches the network: `httpx` and boto3 are faked, which is also
how they assert that a call was made.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from whichcloud import secrets as secret_store
from whichcloud.api import app
from whichcloud.connections import aws_live, azure, azure_live, gcp, gcp_live
from whichcloud.connections.finops_payload import (
    BASIS_BILLED,
    BASIS_LIST_PRICE,
    Account,
    Finding,
    live_payload,
    planning_payload,
    summarize,
)
from whichcloud.connections.models import BillingFact

TODAY = date(2026, 12, 8)


def _fact(day: date, service: str, cost: str, credit: str = "0") -> BillingFact:
    return BillingFact(
        usage_date=day, service=service,
        unblended_usd=Decimal(cost), credit_usd=Decimal(credit),
    )


def _response(status: int, payload: dict) -> httpx.Response:
    return httpx.Response(status, json=payload, request=httpx.Request("POST", "https://x.invalid"))


# ── the shared builder ──────────────────────────────────────────────────


def test_run_rate_is_the_trailing_30_days_net_of_credits():
    facts = [
        _fact(TODAY - timedelta(days=d), "Compute Engine", "10", credit="2")
        for d in range(0, 60)
    ]
    spend = summarize(facts, TODAY)
    assert spend.run_rate == pytest.approx(30 * 8)
    assert spend.previous == pytest.approx(30 * 8)
    assert spend.by_service == [("Compute Engine", 240.0)]


def test_a_bill_too_short_for_a_previous_period_says_so_rather_than_zero():
    """Zero would read as 'spend rose from nothing'."""
    spend = summarize([_fact(TODAY, "Storage", "5")], TODAY)
    assert spend.previous is None


def test_a_billing_lag_does_not_read_as_a_drop_in_spend():
    """Bills arrive a day or two late; the window anchors on the last billed day."""
    facts = [_fact(TODAY - timedelta(days=3 + d), "Storage", "1") for d in range(30)]
    assert summarize(facts, TODAY).run_rate == 30


def test_nodes_sum_to_the_headline_and_waste_is_capped_at_its_service():
    spend = summarize(
        [_fact(TODAY, "Storage", "10"), _fact(TODAY, "Virtual Machines", "90")], TODAY
    )
    oversized = Finding(
        id="f", title="t", bill_service="Storage", service="Managed Disks",
        category="Storage", severity="critical", waste_monthly_usd=50.0,
        waste_basis=BASIS_BILLED, resource_ids=["d"], region="", description="",
        remediation="r", fix="",
    )
    live = live_payload(Account("s", "S", "azure", "", "", ""), spend, [], [oversized])
    assert sum(n["monthly_usd"] for n in live["nodes"]) == live["summary"]["total_monthly_usd"] == 100
    storage = next(n for n in live["nodes"] if n["label"] == "Storage")
    assert storage["waste_usd"] == 10  # not 50: it cannot save more than it costs
    assert live["summary"]["realizable_savings_usd"] == 10


def test_planning_history_is_the_bill_not_constants():
    facts = []
    for months_back, amount in enumerate(["50", "40", "30", "20"]):
        first = date(2026, 11 - months_back, 1)
        facts.append(_fact(first, "Storage", amount))
    planning = planning_payload("acct", summarize(facts, TODAY), 3, 0.0, TODAY)
    actual = [p for p in planning["monthly_data"] if not p["isForecast"]]
    assert [(p["month"], p["spend"]) for p in actual] == [
        ("Aug", 20.0), ("Sep", 30.0), ("Oct", 40.0), ("Nov", 50.0),
    ]
    assert len(planning["monthly_data"]) == 12
    assert planning["budget_source"] == "suggested"


# ── Azure ───────────────────────────────────────────────────────────────

SUB = "33333333-3333-3333-3333-333333333333"
VM_ID = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/web-1"
DISK_ID = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Compute/disks/orphan"
IP_ID = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Network/publicIPAddresses/old-ip"


@pytest.fixture
def fake_azure(monkeypatch):
    azure._TOKENS.clear()
    azure_live.invalidate_cache()

    class Fake:
        def __init__(self):
            self.cost_usd_refused = False
            self.graph_pages = 0
            self.bodies: list[dict] = []

        def post(self, url, **kw):
            body = kw.get("json") or {}
            self.bodies.append(body)
            if "oauth2" in url:
                return _response(200, {"access_token": "tok", "expires_in": 3600})
            if "ResourceGraph" in url:
                self.graph_pages += 1
                if self.graph_pages == 1:
                    return _response(200, {"data": [
                        {"id": VM_ID, "name": "web-1", "type": "Microsoft.Compute/virtualMachines",
                         "location": "centralindia", "resourceGroup": "rg",
                         "powerState": "PowerState/stopped", "vmSize": "Standard_D4s_v5"},
                    ], "$skipToken": "page2"})
                return _response(200, {"data": [
                    {"id": DISK_ID, "name": "orphan", "type": "Microsoft.Compute/disks",
                     "location": "centralindia", "resourceGroup": "rg",
                     "diskState": "Unattached", "diskSizeGB": 128, "skuName": "Premium_LRS"},
                    {"id": IP_ID, "name": "old-ip", "type": "Microsoft.Network/publicIPAddresses",
                     "location": "centralindia", "resourceGroup": "rg", "skuName": "Standard"},
                ]})
            aggregation = (body.get("dataset") or {}).get("aggregation") or {}
            if "totalCostUSD" in aggregation and self.cost_usd_refused:
                return _response(400, {"error": {"code": "BadRequest", "message": "CostUSD"}})
            grouping = [g["name"] for g in (body.get("dataset") or {}).get("grouping") or []]
            if grouping == ["ResourceId"]:
                return _response(200, {"properties": {
                    "columns": [{"name": "Cost"}, {"name": "CostUSD"}, {"name": "ResourceId"}, {"name": "Currency"}],
                    "rows": [[8300, 100.0, VM_ID.upper(), "INR"], [1245, 15.0, DISK_ID, "INR"]],
                }})
            return _response(200, {"properties": {
                "columns": [{"name": "Cost"}, {"name": "CostUSD"}, {"name": "UsageDate"},
                            {"name": "ServiceName"}, {"name": "ResourceLocation"}, {"name": "Currency"}],
                "rows": [
                    [8300, 100.0, int(f"{TODAY:%Y%m%d}"), "Virtual Machines", "centralindia", "INR"],
                    [1245, 15.0, int(f"{TODAY:%Y%m%d}"), "Storage", "centralindia", "INR"],
                ],
            }})

        def get(self, url, **kw):
            return _response(200, {"displayName": "Production"})

    fake = Fake()
    monkeypatch.setattr(azure.httpx, "post", fake.post)
    monkeypatch.setattr(azure.httpx, "get", fake.get)
    monkeypatch.setattr(azure_live.httpx, "post", fake.post)
    yield fake
    azure._TOKENS.clear()
    azure_live.invalidate_cache()


CONFIG = {"tenant_id": "t", "client_id": "c", "subscription_id": SUB}


def test_the_connect_pages_app_id_spelling_is_read():
    tenant, client_id, _, _ = azure._credentials({"tenant_id": "t", "app_id": "c", "client_secret": "s"})
    assert client_id == "c"


def test_azure_figures_are_usd_even_on_a_rupee_subscription(fake_azure):
    result = azure_live.scan(CONFIG, "secret", today=TODAY)
    assert result["currency"] == "USD"
    assert result["live"]["summary"]["total_monthly_usd"] == 115.0  # not 9,545 "dollars"


def test_azure_names_the_billing_currency_when_usd_is_refused(fake_azure):
    fake_azure.cost_usd_refused = True
    result = azure_live.scan(CONFIG, "secret", today=TODAY)
    assert result["currency"] == "INR"
    assert result["live"]["account"]["currency"] == "INR"


def test_azure_waste_is_priced_off_the_bill_and_reads_every_inventory_page(fake_azure):
    result = azure_live.scan(CONFIG, "secret", today=TODAY)
    assert fake_azure.graph_pages == 2
    by_id = {i["id"]: i for i in result["issues"]}

    stopped = by_id["azure-vm-stopped-web-1"]
    assert stopped["severity"] == "critical"
    assert stopped["waste_monthly_usd"] == 100.0  # matched despite Azure's id casing
    assert stopped["waste_basis"] == BASIS_BILLED
    assert "az vm deallocate" in stopped["terraform_fix"]

    assert by_id["azure-disk-unattached-orphan"]["waste_monthly_usd"] == 15.0
    ip = by_id["azure-ip-unassociated-old-ip"]
    assert ip["waste_basis"] == BASIS_LIST_PRICE  # not on the bill yet: labelled estimate

    resources = {r["name"]: r for r in result["resources"]}
    assert resources["web-1"]["monthly_usd"] == 100.0
    assert resources["old-ip"]["monthly_usd"] is None  # not itemised, not $0
    assert resources["web-1"]["utilization_pct"] is None  # nothing measured it


# ── GCP ─────────────────────────────────────────────────────────────────


def test_gcp_finds_the_detailed_export_table_itself(monkeypatch):
    monkeypatch.setattr(gcp, "_access_token", lambda: "tok")
    monkeypatch.setattr(gcp.httpx, "get", lambda url, **kw: _response(200, {"tables": [
        {"tableReference": {"tableId": "gcp_billing_export_v1_01A2B3_C4D5E6"}},
        {"tableReference": {"tableId": "gcp_billing_export_resource_v1_01A2B3_C4D5E6"}},
        {"tableReference": {"tableId": "something_else"}},
    ]}))
    assert gcp.discover_table({"project_id": "p", "dataset": "billing"}) == (
        "gcp_billing_export_resource_v1_01A2B3_C4D5E6"
    )


def test_gcp_verify_without_a_table_name_discovers_and_returns_it(monkeypatch):
    monkeypatch.setattr(gcp, "discover_table", lambda cfg: "gcp_billing_export_v1_X")
    monkeypatch.setattr(gcp, "_query", lambda cfg, sql, params=None: [{"n": "10", "latest": "2026-12-07"}])
    res = gcp.verify({"project_id": "p", "dataset": "billing"})
    assert res.ok
    assert res.data["table"] == "gcp_billing_export_v1_X"
    assert "standard export" in res.message


def test_gcp_reads_every_page_of_a_query(monkeypatch):
    monkeypatch.setattr(gcp, "_access_token", lambda: "tok")
    schema = {"fields": [{"name": "n"}]}
    monkeypatch.setattr(gcp.httpx, "post", lambda url, **kw: _response(200, {
        "jobComplete": True, "schema": schema, "rows": [{"f": [{"v": "1"}]}],
        "pageToken": "next", "jobReference": {"jobId": "j", "location": "US"},
    }))
    monkeypatch.setattr(gcp.httpx, "get", lambda url, **kw: _response(200, {
        "rows": [{"f": [{"v": "2"}]}],
    }))
    assert [r["n"] for r in gcp._query({"project_id": "p"}, "SELECT 1")] == ["1", "2"]


def test_gcp_findings_from_compute_inventory():
    disk_link = "https://compute/projects/p/zones/us-central1-a/disks/boot"
    inst_link = "https://compute/projects/p/zones/us-central1-a/instances/old"
    inventory = {"p": {
        "instances": [{"name": "old", "id": "1", "status": "TERMINATED", "selfLink": inst_link,
                       "machineType": ".../e2-medium", "_scope": "zones/us-central1-a"}],
        "disks": [
            {"name": "boot", "id": "2", "sizeGb": "50", "type": ".../pd-balanced",
             "users": [inst_link], "selfLink": disk_link, "_scope": "zones/us-central1-a"},
            {"name": "spare", "id": "3", "sizeGb": "100", "type": ".../pd-ssd",
             "users": [], "_scope": "zones/us-central1-a"},
        ],
        "addresses": [{"name": "ip1", "status": "RESERVED", "addressType": "EXTERNAL",
                       "address": "1.2.3.4", "_scope": "regions/us-central1"}],
    }}
    costs = {("p", "disks", "3"): 21.5}
    resources, findings = gcp_live._analyse(inventory, costs)
    by_id = {f.id: f for f in findings}
    spare = by_id["gcp-disk-unattached-p-spare"]
    assert spare.waste_monthly_usd == 21.5 and spare.waste_basis == BASIS_BILLED
    stopped = by_id["gcp-vm-stopped-p-old"]
    assert stopped.waste_monthly_usd == 5.0 and stopped.waste_basis == BASIS_LIST_PRICE  # 50 GB x $0.10
    assert "gcp-ip-reserved-p-ip1" in by_id
    assert len(resources) == 4


def test_gcp_costs_are_converted_by_googles_own_rate():
    assert "currency_conversion_rate" in gcp._SQL
    assert "currency_conversion_rate" in gcp_live._DAILY_SQL


# ── AWS: the figures that used to be constants ──────────────────────────


def test_aws_waste_counts_only_volumes_nothing_is_running_on():
    raw = {
        "instances": [
            {"id": "i-run", "name": "web", "state": "running", "region": "us-east-1", "type": "t3.micro"},
            {"id": "i-stop", "name": "old", "state": "stopped", "region": "us-east-1", "type": "t3.micro"},
        ],
        "volumes": [
            {"id": "vol-run", "name": "vol-run", "size": 100, "type": "gp3", "state": "in-use", "attached_to": "i-run", "region": "us-east-1"},
            {"id": "vol-stop", "name": "vol-stop", "size": 20, "type": "gp2", "state": "in-use", "attached_to": "i-stop", "region": "us-east-1"},
            {"id": "vol-free", "name": "vol-free", "size": 50, "type": "gp3", "state": "available", "attached_to": None, "region": "us-east-1"},
        ],
        "eips": [], "vpcs": [], "rds": [], "s3_buckets": ["logs"],
        "ecs_clusters": [], "lambdas": [], "dynamo_tables": [],
    }
    findings = {f.id: f for f in aws_live._findings(raw)}
    assert set(findings) == {"aws-ebs-unattached-vol-free", "aws-ec2-stopped-i-stop"}
    assert findings["aws-ebs-unattached-vol-free"].waste_monthly_usd == 4.0   # 50 GB gp3
    assert findings["aws-ec2-stopped-i-stop"].waste_monthly_usd == 2.0        # 20 GB gp2
    # The running instance's 100 GB is not waste, and a bucket is not $1.40 of it.
    assert sum(f.waste_monthly_usd for f in findings.values()) == 6.0


def test_aws_resources_carry_no_invented_cost_or_utilisation():
    raw = {
        "instances": [{"id": "i-1", "name": "web", "state": "running", "region": "us-east-1", "type": "t3.micro"}],
        "volumes": [], "eips": [], "vpcs": [], "rds": [], "s3_buckets": ["b"],
        "ecs_clusters": [], "lambdas": ["fn"], "dynamo_tables": [],
    }
    lambdas = [{"FunctionName": "fn", "Runtime": "nodejs20.x", "MemorySize": 512}]
    resources = aws_live._resources(raw, lambdas, "ap-south-1", "111")
    assert all(r.monthly_usd is None and r.utilization_pct is None for r in resources)
    fn = next(r for r in resources if r.name == "fn")
    assert fn.type == "nodejs20.x, 512 MB" and fn.region == "ap-south-1"


# ── the API: sealing the Azure secret, and reading with it ──────────────


@pytest.fixture
def signed_in(monkeypatch, everyone_on_a_paid_plan):
    db: dict[tuple[str, str], dict] = {}

    def save(owner, provider, display_name, account_id, config, status="active", dsn=None, secret=None):
        db[(owner, provider)] = {
            "owner": owner, "provider": provider, "display_name": display_name,
            "account_id": account_id, "config": dict(config), "status": status,
            "secret": secret, "last_error": "",
        }
        return db[(owner, provider)]

    monkeypatch.setattr("whichcloud.auth.verify", lambda token: {"sub": "user_1"})
    monkeypatch.setattr("whichcloud.pricing.store.save_connection", save)
    monkeypatch.setattr("whichcloud.pricing.store.get_connection",
                        lambda owner, provider, dsn=None: db.get((owner, provider)))
    monkeypatch.setattr("whichcloud.pricing.store.list_connections",
                        lambda owner, dsn=None: [v for (o, _), v in db.items() if o == owner])
    monkeypatch.setattr("whichcloud.pricing.store.get_connection_secret",
                        lambda owner, provider, dsn=None: (db.get((owner, provider)) or {}).get("secret"))
    return db


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setenv(secret_store.KEY_ENV, Fernet.generate_key().decode())
    secret_store._cipher.cache_clear()
    yield
    secret_store._cipher.cache_clear()


AUTH = {"Authorization": "Bearer tok"}
AZURE_FORM = {"tenant_id": "t", "app_id": "c", "client_secret": "the-secret", "subscription_id": SUB}


def test_azure_verify_seals_the_secret_and_keeps_it_out_of_config(signed_in, with_key, fake_azure):
    res = TestClient(app).post("/api/connections/verify", json={"provider": "azure", "credentials": AZURE_FORM}, headers=AUTH)
    assert res.status_code == 200 and res.json()["ok"], res.text
    row = signed_in[("user_1", "azure")]
    assert "the-secret" not in str(row["config"])
    assert row["config"]["client_id"] == "c"
    assert row["secret"] and b"the-secret" not in row["secret"]
    assert secret_store.open_sealed(row["secret"]) == "the-secret"


def test_azure_verify_is_refused_before_contacting_azure_without_a_key(signed_in, fake_azure, monkeypatch):
    monkeypatch.delenv(secret_store.KEY_ENV, raising=False)
    secret_store._cipher.cache_clear()
    res = TestClient(app).post("/api/connections/verify", json={"provider": "azure", "credentials": AZURE_FORM}, headers=AUTH)
    assert res.status_code == 503
    assert fake_azure.bodies == []
    assert ("user_1", "azure") not in signed_in


def test_a_connected_azure_subscription_is_read_live(signed_in, with_key, fake_azure):
    client = TestClient(app)
    client.post("/api/connections/verify", json={"provider": "azure", "credentials": AZURE_FORM}, headers=AUTH)
    for route in ("live", "resources", "issues", "planning", "reports"):
        res = client.get(f"/api/finops/{route}?provider=azure&account_id={SUB}", headers=AUTH)
        assert res.status_code == 200, (route, res.text[:300])
    live = client.get(f"/api/finops/live?provider=azure&account_id={SUB}", headers=AUTH).json()
    assert live["account"]["id"] == SUB
    assert "Sample" not in live["account"]["name"]


def test_azure_without_a_connection_is_409_not_someone_elses_data(signed_in):
    res = TestClient(app).get("/api/finops/live?provider=azure&account_id=anything", headers=AUTH)
    assert res.status_code == 409


def test_gcp_setup_returns_the_real_service_account(signed_in, monkeypatch):
    monkeypatch.setattr(gcp, "our_service_account_email", lambda: "reader@whichcloud.iam.gserviceaccount.com")
    res = TestClient(app).post("/api/connections/setup", json={"provider": "gcp", "config": {}}, headers=AUTH)
    assert res.json()["service_account_email"] == "reader@whichcloud.iam.gserviceaccount.com"
    assert res.json()["identity_problem"] == ""


def test_gcp_verify_stores_the_discovered_table(signed_in, monkeypatch):
    monkeypatch.setattr(gcp, "discover_table", lambda cfg: "gcp_billing_export_resource_v1_X")
    monkeypatch.setattr(gcp, "_query", lambda cfg, sql, params=None: [{"n": "1", "latest": "2026-12-07"}])
    checked = []
    monkeypatch.setattr(gcp, "check_ownership", lambda cfg, owner: checked.append(owner))
    res = TestClient(app).post("/api/connections/verify",
                               json={"provider": "gcp", "credentials": {"project_id": "p", "dataset": "billing"}},
                               headers=AUTH)
    assert res.json()["ok"]
    assert signed_in[("user_1", "gcp")]["config"]["table"] == "gcp_billing_export_resource_v1_X"
    assert checked == ["user_1"]  # the route always asks whose dataset it is


# ── whose dataset is it ─────────────────────────────────────────────────


def test_gcp_refuses_a_dataset_without_the_callers_label(monkeypatch):
    """Every customer grants the same service account, so a grant alone
    would let anyone who knew a victim's dataset name read their bill."""
    monkeypatch.setattr(gcp, "_access_token", lambda: "tok")
    victim = gcp.ownership_label("user_victim")
    monkeypatch.setattr(gcp.httpx, "get", lambda url, **kw: _response(200, {"labels": {victim: "reader"}}))
    called = []
    monkeypatch.setattr(gcp, "_query", lambda *a, **k: called.append(1) or [{"n": "1", "latest": "x"}])
    res = gcp.verify({"project_id": "p", "dataset": "billing", "table": "t"}, owner="user_attacker")
    assert not res.ok and "bq update --set_label" in res.message and not called
    ok = gcp.verify({"project_id": "p", "dataset": "billing", "table": "t"}, owner="user_victim")
    assert ok.ok


def test_gcp_labels_differ_per_owner_and_are_valid_label_keys():
    import re
    a, b = gcp.ownership_label("user_a"), gcp.ownership_label("user_b")
    assert a != b and gcp.ownership_label("user_a") == a
    assert re.match(r"^[a-z][a-z0-9_-]{0,62}$", a)


def test_a_host_generated_secrets_key_works_and_a_short_one_does_not(monkeypatch):
    """Render's Generate button gives standard base64, which Fernet rejects;
    it is stretched instead, so the key never has to be copied anywhere."""
    from whichcloud import secrets as secret_store

    for value, ok in (("Zm9v+/YmFy" * 5, True), ("short", False)):
        monkeypatch.setenv(secret_store.KEY_ENV, value)
        secret_store._cipher.cache_clear()
        assert secret_store.available() is ok
        if ok:
            assert secret_store.open_sealed(secret_store.seal("s3cret")) == "s3cret"
    secret_store._cipher.cache_clear()


# ── a description no shape could be read from ───────────────────────────


def test_an_unreadable_description_offers_the_shapes_in_plain_words(monkeypatch):
    """It used to answer "confidence 1.00, 0 supporting span(s)" -- the
    model's certainty that it could NOT tell -- with no way forward."""
    from whichcloud import plan as planning
    from whichcloud.api import app

    real = planning.build

    def build(description, provider="aws", archetype=None):
        plan = real("zzzz qqqq", provider=provider, archetype=None)
        plan.archetype_guess = "web_app"
        return plan

    monkeypatch.setattr(planning, "build", build)
    res = TestClient(app).post("/describe", json={"description": "A video streaming API for India"})
    body = res.json()
    assert res.status_code == 400
    assert "span" not in body["detail"] and "confidence" not in body["detail"]
    assert "web application" in body["detail"] and "bandwidth" in body["detail"]
    assert body["archetype_choices"][0]["id"] == "web_app"
    assert len(body["archetype_choices"]) >= 5
