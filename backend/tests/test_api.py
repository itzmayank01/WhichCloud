"""Tests for the HTTP layer.

These run the app in-process with FastAPI's TestClient rather than over a
socket, so they exercise the real routes without needing a running server.

The API is a translation layer, so what is tested here is translation: that
requests reach the engine with the right shape, that engine errors become
sensible status codes, and that the fields the interface depends on — freshness
timestamps, what was assumed, which techniques were skipped — actually survive
serialisation.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from whichcloud.api import app


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def catalog_ready() -> bool:
    try:
        from whichcloud.pricing.store import stats

        return sum(r["n"] for r in stats()) > 0
    except Exception:
        return False


needs_db = pytest.mark.skipif(
    not catalog_ready(), reason="needs an ingested price catalog"
)


# ── routes that need no database ────────────────────────────────────────


def test_regions_lists_every_provider_mapping(client):
    body = client.get("/regions").json()
    assert "india" in body
    assert set(body["india"]) == {"aws", "azure", "gcp"}


def test_techniques_exposes_the_knowledge_base(client):
    body = client.get("/techniques").json()
    assert body["count"] >= 8

    ids = {t["id"] for t in body["techniques"]}
    assert "graviton-arm-compute" in ids

    for t in body["techniques"]:
        assert t["tool"], f"{t['id']} exposes no tool"
        assert t["tradeoffs"], f"{t['id']} exposes no tradeoffs"
        assert isinstance(t["priced"], bool)


def test_advisory_techniques_are_marked_unpriced(client):
    """The interface must be able to show advice as advice."""
    body = client.get("/techniques").json()
    by_id = {t["id"]: t for t in body["techniques"]}
    assert by_id["zram-memory-compression"]["priced"] is False
    assert by_id["graviton-arm-compute"]["priced"] is True


def test_unknown_region_is_a_400_not_a_500(client):
    response = client.get("/catalog", params={"region": "atlantis"})
    assert response.status_code == 400
    assert "atlantis" in response.json()["detail"]


def test_invalid_workload_is_rejected_before_the_engine(client):
    response = client.post("/recommend", json={"goal": "x", "workload_type": "quantum"})
    assert response.status_code == 422  # pydantic rejects the enum


def test_negative_egress_is_a_400(client):
    response = client.post("/recommend", json={"goal": "x", "egress_gb": -5})
    assert response.status_code == 400
    assert "negative" in response.json()["detail"]


# ── routes that need the catalog ────────────────────────────────────────


@needs_db
def test_health_reports_catalog_size_and_freshness(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["prices"] > 1000
    assert set(body["providers"]) == {"aws", "azure", "gcp"}
    assert body["last_updated"]  # ISO timestamp the UI can show


@needs_db
def test_catalog_returns_rows_with_a_freshness_stamp(client):
    body = client.get(
        "/catalog", params={"min_vcpu": 2, "min_memory_gb": 8, "limit": 5}
    ).json()

    assert body["count"] > 0
    for row in body["rows"]:
        assert row["provider"] in {"aws", "azure", "gcp"}
        assert row["hourly_usd"] > 0
        assert row["monthly_usd"] > row["hourly_usd"]
        assert row["fetched_at"], "every price must say when it was fetched"


@needs_db
def test_catalog_is_sorted_cheapest_first(client):
    rows = client.get("/catalog", params={"limit": 20}).json()["rows"]
    prices = [r["hourly_usd"] for r in rows]
    assert prices == sorted(prices)


@needs_db
def test_catalog_honours_the_arch_filter(client):
    rows = client.get(
        "/catalog", params={"arch": "arm64", "min_vcpu": 2, "limit": 20}
    ).json()["rows"]
    assert rows
    assert all(r["arch"] == "arm64" for r in rows)


@needs_db
def test_recommend_returns_three_priced_options(client):
    body = client.post(
        "/recommend",
        json={
            "goal": "an online shop",
            "workload_type": "web",
            "traffic_pattern": "spiky",
            "traffic_scale": "medium",
            "budget_monthly_usd": 400,
        },
    ).json()

    assert [o["label"] for o in body["options"]] == [
        "Cheapest",
        "Most reliable",
        "Most optimized",
    ]
    for option in body["options"]:
        assert option["monthly_usd"] > 0
        assert option["items"]
        assert option["shape"]


@needs_db
def test_recommend_exposes_measured_savings_with_their_counterfactual(client):
    """A saving the interface cannot attribute is a number the user cannot check."""
    body = client.post(
        "/recommend",
        json={"goal": "shop", "workload_type": "web", "traffic_scale": "medium"},
    ).json()

    applied = [a for o in body["options"] for a in o["applied"]]
    assert applied, "expected at least one technique to apply"
    for technique in applied:
        assert technique["saved_monthly_usd"] > 0
        assert technique["versus_sku"], "a saving must name what it beat"


@needs_db
def test_recommend_explains_what_it_skipped(client):
    """Spot on a web workload should be absent AND explained."""
    body = client.post(
        "/recommend",
        json={"goal": "shop", "workload_type": "web", "interruptible": False},
    ).json()

    skipped = {n["id"]: n["reason"] for n in body["not_applied"]}
    assert "spot-interruptible-capacity" in skipped
    assert skipped["spot-interruptible-capacity"]


@needs_db
def test_sizing_basis_is_always_returned(client):
    """Sizing is heuristic; the caveat must reach the interface, not sit in a
    docstring nobody reads."""
    body = client.post("/recommend", json={"goal": "shop"}).json()
    assert "heuristic" in body["sizing_basis"].lower()


@needs_db
def test_compare_prices_every_cloud(client):
    body = client.post(
        "/compare",
        json={"goal": "shop", "workload_type": "web", "traffic_scale": "medium"},
    ).json()

    assert set(body["clouds"]) == {"aws", "azure", "gcp"}
    for options in body["clouds"].values():
        assert len(options) == 3


@needs_db
def test_incomplete_estimates_are_flagged_not_hidden(client):
    """A shape a cloud cannot fully price must come back marked incomplete, so
    the interface never presents a partial total as the cheaper answer.

    The example has to be a gap that is still REAL, and the honest ones keep
    shrinking. Web/relational and web/media price complete everywhere; search
    used to be the example until GCP's cluster was priced as self-managed
    compute, which closed it.

    What remains is stream delivery to object storage: Firehose bills per GB
    delivered and its GCP equivalent is a Dataflow job billed per vCPU-hour,
    and nobody here has measured how many vCPU sustain a given GB/month. That
    is a gap held open on purpose rather than filled with a guess, which makes
    it the right subject for this test -- and if it is ever closed, this test
    should be repointed again rather than deleted."""
    body = client.post(
        "/compare",
        json={"goal": "order events", "workload_type": "api",
              "event_driven": True, "daily_transactions": 500000,
              "storage_gb": 200, "egress_gb": 500},
    ).json()

    gcp = body["clouds"]["gcp"]
    assert any(not o["complete"] for o in gcp)
    for option in gcp:
        if not option["complete"]:
            assert option["missing"], "incomplete estimates must say what is missing"


@needs_db
def test_budget_flag_reflects_the_stated_budget(client):
    body = client.post(
        "/recommend",
        json={"goal": "shop", "traffic_scale": "medium", "budget_monthly_usd": 50},
    ).json()
    # $50 is well under any real architecture here.
    assert all(o["within_budget"] is False for o in body["options"])


@needs_db
def test_no_budget_means_no_verdict(client):
    body = client.post("/recommend", json={"goal": "shop"}).json()
    assert all(o["within_budget"] is None for o in body["options"])


def test_provenance_splits_the_catalog_by_origin(client):
    """The split must add up to the catalog, or the page misreports itself."""
    body = client.get("/provenance").json()

    assert body["total"] == sum(body["split"].values())
    # Every bucket is one of the three the project actually distinguishes.
    assert set(body["split"]) <= {"fetched", "composed", "derived"}
    # Fetched has to dominate; if it ever does not, the claim on the landing
    # page is no longer true and this should fail rather than render quietly.
    assert body["split"]["fetched"] / body["total"] > 0.9


def test_architecture_rejects_an_empty_description(client):
    assert client.post("/architecture", json={"description": "   "}).status_code == 400


def test_architecture_refuses_to_draw_what_it_would_have_to_invent(
    client, monkeypatch,
):
    """A description naming no services can only be drawn by a model
    CHOOSING them, and a runtime service selection by a language model is
    the one thing this engine does not do: it is unpriced, unvalidated and
    different on every call. The refusal has to be a real one -- no nodes,
    no edges, no canvas -- and it has to say what to do instead."""
    from whichcloud.architecture.schema import Architecture, Service

    def fake(description, reader="gemini", client=None, **kw):
        return Architecture(services=[
            Service(name="Amazon S3", tier="data", flow="sync",
                    connects_to=["Amazon CloudFront"]),
            Service(name="Amazon CloudFront", tier="edge", flow="sync"),
        ])

    monkeypatch.setattr(
        "whichcloud.architecture.extract.extract_architecture", fake
    )
    body = client.post("/architecture", json={
        "description": "A marketing site for our design studio, just pages "
                       "and images, no login and no database.",
    }).json()

    assert body["designed"] is True
    assert body["nodes"] == [] and body["edges"] == []
    assert body["counts"]["services"] == 0
    assert body["canvas"] == {"width": 0, "height": 0}
    # A refusal that cannot say what it wanted is barely better than a guess.
    assert body["evidence"]
    assert body["next_step"]


def test_architecture_still_draws_what_the_description_actually_names(
    client, monkeypatch,
):
    """The gate is on INVENTION, not on drawing. Transcribing services
    somebody spelled out is a reading task and stays -- the output is
    checkable word by word against the input."""
    from whichcloud.architecture.schema import Architecture, Service

    def fake(description, reader="gemini", client=None, **kw):
        return Architecture(services=[
            Service(name="Amazon S3", tier="data", flow="sync",
                    connects_to=["Amazon CloudFront"]),
            Service(name="Amazon CloudFront", tier="edge", flow="sync"),
        ])

    monkeypatch.setattr(
        "whichcloud.architecture.extract.extract_architecture", fake
    )
    body = client.post("/architecture", json={
        "description": "CloudFront sits in front of an S3 bucket.",
    }).json()

    assert not body.get("designed")
    assert len(body["nodes"]) == 2


def test_architecture_svg_export_refuses_an_invented_diagram(
    client, monkeypatch,
):
    """An exported file outlives the session that made it, so an invented
    architecture is MORE dangerous here, not less -- it ends up in a slide
    deck with no caveat attached."""
    from whichcloud.architecture.schema import Architecture, Service

    def fake(description, reader="gemini", client=None, **kw):
        return Architecture(services=[
            Service(name="Amazon Neptune", tier="data", flow="sync"),
        ])

    monkeypatch.setattr(
        "whichcloud.architecture.extract.extract_architecture", fake
    )
    response = client.post("/architecture/export.svg", json={
        "description": "somewhere to keep our customer notes",
    })
    assert response.status_code == 422


def test_architecture_geometry_is_self_consistent(client, monkeypatch):
    """Whatever the reader returns, the drawn result has to be coherent:
    every edge endpoint must name a node that exists, and nothing may be
    positioned outside the canvas the response declares.

    The description NAMES the three services on purpose. /architecture
    transcribes an architecture somebody described and refuses to invent
    one, so a prompt reading "a shop" that comes back as Route 53 + EKS +
    Aurora is a designed architecture and is now declined -- correctly.
    This test is about geometry, not about the gate, so it supplies the
    transcription input it always meant to.
    """
    from whichcloud.architecture.schema import Architecture, Boundary, Service

    def fake(description, reader="gemini", client=None, **kw):
        return Architecture(
            services=[
                Service(name="Route 53", tier="edge", flow="sync",
                        connects_to=["Amazon EKS"]),
                Service(name="Amazon EKS", tier="compute", flow="sync",
                        connects_to=["Aurora"]),
                Service(name="Aurora", tier="data", flow="sync"),
            ],
            boundaries=[Boundary(kind="vpc", name="prod", contains=["Amazon EKS"])],
            regions=3,
        )

    monkeypatch.setattr(
        "whichcloud.architecture.extract.extract_architecture", fake
    )
    body = client.post("/architecture", json={
        "description": "Route 53 in front of Amazon EKS, backed by Aurora.",
    }).json()

    ids = {n["id"] for n in body["nodes"]}
    assert body["counts"]["services"] == len(body["nodes"]) == 3
    assert body["regions"] == 3

    for edge in body["edges"]:
        assert edge["source"] in ids and edge["target"] in ids
        assert len(edge["points"]) >= 2

    w, h = body["canvas"]["width"], body["canvas"]["height"]
    for box in body["nodes"] + body["groups"]:
        assert 0 <= box["x"] and box["x"] + box["w"] <= w
        assert 0 <= box["y"] and box["y"] + box["h"] <= h


def test_architecture_groups_are_outermost_first(client, monkeypatch):
    """The interface paints them in order and relies on nesting landing on
    top, so it must not have to sort them itself."""
    from whichcloud.architecture.schema import Architecture, Boundary, Service

    def fake(description, reader="gemini", client=None, **kw):
        return Architecture(
            services=[Service(name="EKS", tier="compute", flow="sync")],
            boundaries=[
                Boundary(kind="region", name="r", contains=["v"]),
                Boundary(kind="vpc", name="v", contains=["EKS"]),
            ],
        )

    monkeypatch.setattr("whichcloud.architecture.extract.extract_architecture", fake)
    groups = client.post("/architecture", json={"description": "x"}).json()["groups"]

    assert [g["depth"] for g in groups] == sorted(g["depth"] for g in groups)


def _as(owner: str):
    """Run the next requests as a VERIFIED owner.

    The routes take their owner from a session token now, so a test cannot
    name one in the request -- which is the entire point of the change. It
    overrides the dependency instead, which is the same thing a real caller
    achieves by presenting a valid token, without needing Clerk to mint one.
    """
    from whichcloud.api import app
    from whichcloud.auth import current_owner

    app.dependency_overrides[current_owner] = lambda: owner


def _anonymous():
    from whichcloud.api import app

    app.dependency_overrides.clear()


@needs_db
def test_per_person_routes_refuse_an_unauthenticated_caller(client):
    """The hole this replaced.

    `owner` used to arrive in the body and the query string, so
    `?owner=someone-else` returned their saved architectures and a DELETE with
    the same parameter removed them. The model's own docstring defended it by
    saying the browser never reached this service -- but the frontend calls
    this API from the client, so it always did.
    """
    _anonymous()
    assert client.get("/architecture/saved").status_code == 401
    assert client.delete("/architecture/saved/1").status_code == 401
    assert client.post("/architecture/save", json={"description": "x"}).status_code == 401
    # Naming yourself in the payload is not a way in; the field no longer exists.
    assert client.post(
        "/architecture/save", json={"owner": "victim", "description": "x"}
    ).status_code == 401


@needs_db
def test_saved_architectures_are_isolated_by_owner(client):
    """The owner is part of the query, not a check before it. Anything else
    lets one person read or delete another's work."""
    _as("user_a")
    a = client.post(
        "/architecture/save", json={"title": "A", "description": "a thing"}
    ).json()

    _as("user_b")
    assert client.get("/architecture/saved").json()["saved"] == []
    # A stranger's delete removes nothing and reports so.
    assert client.delete(f"/architecture/saved/{a['id']}").json()["deleted"] is False

    _as("user_a")
    mine = client.get("/architecture/saved").json()["saved"]
    assert any(row["id"] == a["id"] for row in mine)
    assert client.delete(f"/architecture/saved/{a['id']}").json()["deleted"] is True
    _anonymous()


@needs_db
def test_saving_requires_a_description(client):
    """`owner` is no longer rejected for being blank -- it is not accepted at
    all, so the only thing left to validate is what the person actually sent."""
    _as("user_v")
    assert client.post("/architecture/save", json={"description": "  "}).status_code == 400
    _anonymous()


@needs_db
def test_an_untitled_save_is_named_from_its_description(client):
    """A list of "Untitled" is not a list.

    The delete at the end is not politeness. This test writes to the real
    dev Postgres under a fixed owner, and it was the only save test here
    that did not clean up after itself -- `user_t` had accumulated 302
    identical rows dating back to August. Harmless until
    `/architecture/save` started enforcing the "3 saved projects" cap Free
    is sold with, at which point the suite's own litter made the fourth
    run of this test fail with a 402. A test that leaves rows behind is a
    test whose outcome depends on how many times it has run before.
    """
    _as("user_t")
    body = client.post(
        "/architecture/save",
        json={"title": "", "description": "a multi-region shop"},
    ).json()
    try:
        assert body["title"] == "a multi-region shop"
    finally:
        client.delete(f"/architecture/saved/{body.get('id')}")
        _anonymous()


# ── the withheld reason, said once ──

class _FakePlan:
    def __init__(self, note, reason):
        self.archetype_note = note
        self.withheld_reason = reason


def test_an_identical_note_and_reason_are_not_printed_twice():
    """These two fields carry the same sentence for a composite description.

    The f-string printed it, then printed it again in brackets, so the
    refusal a user actually met was the same paragraph twice over.
    """
    from whichcloud.api import _withheld_detail

    said = "This describes two workloads — a web application and a real-time service."
    assert _withheld_detail(_FakePlan(said, said)) == said


def test_a_reason_that_adds_something_is_kept():
    from whichcloud.api import _withheld_detail

    detail = _withheld_detail(
        _FakePlan("Could not classify the workload.", "Pricing is withheld rather than guessed.")
    )
    assert "Could not classify the workload." in detail
    assert "Pricing is withheld rather than guessed." in detail


def test_one_empty_field_does_not_leave_stray_brackets():
    from whichcloud.api import _withheld_detail

    assert _withheld_detail(_FakePlan("", "Pricing is withheld.")) == "Pricing is withheld."
    assert _withheld_detail(_FakePlan("Two workloads.", "")) == "Two workloads."


def test_both_empty_still_says_something():
    from whichcloud.api import _withheld_detail

    assert _withheld_detail(_FakePlan("", "")).strip()


# ── the catalog's size range ────────────────────────────────────────────
#
# /prices is the page the site's whole argument rests on: it is where you
# check the numbers every other page quotes. It asked for 500 rows and got
# the 500 CHEAPEST, which in the India set stop at 8 vCPU while the catalog
# reaches 896 -- so under a heading reading "Every machine, and what it
# costs", the largest machine on offer appeared to be an 8-vCPU box. These
# cover the two halves of the fix: an explicit sort, and a total that says
# how many rows the filters actually matched.


def test_an_unknown_sort_is_a_400_not_a_500(client):
    response = client.get("/catalog", params={"sort": "price_usd; drop table"})
    assert response.status_code == 400
    # The key is interpolated into ORDER BY, so a rejected value must never
    # reach the query. The message names the ones that exist.
    assert "price" in response.json()["detail"]
    assert "size" in response.json()["detail"]


@needs_db
def test_sorting_by_size_reaches_the_top_of_the_catalog(client):
    """The failure this exists for: the big machines were unreachable."""
    cheapest = client.get("/catalog", params={"limit": 50}).json()["rows"]
    largest = client.get("/catalog", params={"limit": 50, "sort": "size"}).json()["rows"]

    assert cheapest and largest
    top_by_price = max(r["vcpu"] or 0 for r in cheapest)
    top_by_size = max(r["vcpu"] or 0 for r in largest)
    assert top_by_size > top_by_price, (
        "sort=size must surface machines the price ordering never reaches"
    )
    # Descending, so the first row IS the largest.
    sizes = [r["vcpu"] or 0 for r in largest]
    assert sizes == sorted(sizes, reverse=True)


@needs_db
def test_the_default_sort_is_still_cheapest_first(client):
    """Every other caller relies on it; `sort` must not change the default."""
    rows = client.get("/catalog", params={"limit": 20}).json()["rows"]
    explicit = client.get("/catalog", params={"limit": 20, "sort": "price"}).json()
    assert [r["sku"] for r in rows] == [r["sku"] for r in explicit["rows"]]


@needs_db
def test_total_counts_matches_not_the_page(client):
    """The count line read "500 of 500 machines" when 500 was the cap."""
    small = client.get("/catalog", params={"limit": 5}).json()
    assert small["count"] == 5
    assert small["limit"] == 5
    assert small["total"] > small["count"], "total must ignore limit"

    # And it must follow the filters, not report the whole table.
    filtered = client.get("/catalog", params={"limit": 5, "min_vcpu": 64}).json()
    assert 0 < filtered["total"] < small["total"]


@needs_db
def test_a_region_can_be_asked_for_whole(client):
    """/prices loads the region in one request rather than in bands.

    Bands merged by SKU still dropped ten mid-range sizes, because each band
    returns its own cheapest rows. The cap moved instead.
    """
    body = client.get("/catalog", params={"limit": 3000, "sort": "size"}).json()
    assert body["count"] == body["total"], "the whole set must fit in one page"
    assert body["count"] > 500, "the old cap was the bug"
