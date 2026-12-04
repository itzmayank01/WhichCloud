"""The composite refusal ends "or tell us which to cost first".

Until this existed there was no way to tell us: /describe had no field for
it, so the sentence asked the reader for something the API could not accept.
These cover the three halves of keeping that promise -- the request field,
the choices offered back on the refusal, and the part that matters most:
that an answer covering one workload out of several says so.
"""

from fastapi.testclient import TestClient

from whichcloud.api import app
from whichcloud import api as api_module
from whichcloud import plan as plan_module
from whichcloud.constraints import Constraints


client = TestClient(app)


def _composite_plan(priced: bool, composite_of: list[str]):
    """A stand-in for the planner, so these tests need no model and no DB."""

    class P:
        pass

    p = P()
    p.priced = priced
    p.archetype = "composite" if not priced else "web_app"
    p.archetype_note = "This describes two workloads — a web application and a real-time service. Price them separately, or tell us which to cost first."
    p.withheld_reason = p.archetype_note
    p.composite_of = composite_of
    p.tiers = []
    p.constraints = Constraints()
    p.compliance = []
    p.extraction_reader = "stub"
    return p


def test_the_refusal_offers_the_shapes_it_found(monkeypatch):
    monkeypatch.setattr(
        plan_module, "build",
        lambda *a, **k: _composite_plan(False, ["web_app", "realtime"]),
    )
    r = client.post("/describe", json={"description": "two things at once"})
    assert r.status_code == 400
    body = r.json()
    assert isinstance(body["detail"], str)
    assert body["archetype_choices"] == [
        {"id": "web_app", "label": "a web application"},
        {"id": "realtime", "label": "a real-time service"},
    ]


def test_the_refusal_is_said_once(monkeypatch):
    """archetype_note and withheld_reason carry the same sentence here, and
    the detail used to print it twice, the second time in brackets."""
    monkeypatch.setattr(
        plan_module, "build",
        lambda *a, **k: _composite_plan(False, ["web_app", "realtime"]),
    )
    detail = client.post("/describe", json={"description": "x"}).json()["detail"]
    assert detail.count("Price them separately") == 1


def test_a_shape_nobody_offers_is_rejected():
    r = client.post(
        "/describe",
        json={"description": "a web app", "archetype": "not_a_shape"},
    )
    assert r.status_code == 400
    assert "not_a_shape" in r.json()["detail"]


def test_the_chosen_shape_reaches_the_planner(paid_caller, monkeypatch):
    seen = {}

    def fake_build(description, provider="aws", dsn=None, *, archetype=None):
        seen["archetype"] = archetype
        return _composite_plan(False, [])

    monkeypatch.setattr(plan_module, "build", fake_build)
    client.post(
        "/describe",
        json={"description": "two things", "archetype": "realtime"},
    )
    assert seen["archetype"] == "realtime"


def test_no_choice_means_classification_decides(monkeypatch):
    seen = {}

    def fake_build(description, provider="aws", dsn=None, *, archetype=None):
        seen["archetype"] = archetype
        return _composite_plan(False, [])

    monkeypatch.setattr(plan_module, "build", fake_build)
    client.post("/describe", json={"description": "a web app"})
    assert seen["archetype"] is None


def test_an_empty_choice_is_not_a_choice(monkeypatch):
    """A blank field from a form is "decide for me", not a shape called ""."""
    seen = {}

    def fake_build(description, provider="aws", dsn=None, *, archetype=None):
        seen["archetype"] = archetype
        return _composite_plan(False, [])

    monkeypatch.setattr(plan_module, "build", fake_build)
    client.post("/describe", json={"description": "a web app", "archetype": "  "})
    assert seen["archetype"] is None


def test_build_forwards_the_override_to_the_deterministic_half(monkeypatch):
    """build() is the half that reads text; plan_from is the half that
    decides. The override has to survive the handover or the field does
    nothing at all -- which is what it did before this passed."""
    seen = {}

    monkeypatch.setattr(
        plan_module.llm_extract, "extract",
        lambda description, dsn=None: (Constraints(), plan_module.llm_extract.ExtractionMeta(
            reader="stub", model="none", archetype="composite",
        )),
    )

    def fake_plan_from(constraints, description="", meta=None, *, archetype=None, **kw):
        seen["archetype"] = archetype
        return _composite_plan(False, [])

    monkeypatch.setattr(plan_module, "plan_from", fake_plan_from)
    plan_module.build("two things", archetype="batch_etl")
    assert seen["archetype"] == "batch_etl"


# ── the part that matters: a partial answer must not look complete ──
#
# The engine refuses a composite description because costing one half and
# presenting it as the whole is a confident wrong answer. Letting the reader
# pick one half puts that answer back on the screen, so it has to carry what
# it left out, or this feature reintroduces the very bug the refusal exists
# to prevent.

def _priced_web_app():
    """A real priced plan, from the deterministic half. No model, no DB."""
    from whichcloud.plan import plan_from

    c = Constraints()
    c.country = "india"
    c.users = 20_000
    c.storage_gb = 500
    for field in ("country", "users", "storage_gb"):
        c.stated.add(field)
    plan = plan_from(c, "", archetype="web_app")
    assert plan.priced, "fixture must produce a priced plan"
    return plan


def test_a_chosen_shape_is_reported_with_the_price(monkeypatch):
    plan = _priced_web_app()
    plan.composite_of = ["web_app", "realtime", "batch_etl"]
    monkeypatch.setattr(plan_module, "build", lambda *a, **k: plan)

    body = client.post(
        "/describe",
        json={"description": "several things", "archetype": "web_app"},
    ).json()

    assert body["costed_shape"] == "a web application"
    assert body["other_shapes"] == ["a real-time service", "a scheduled batch job"]


def test_the_chosen_shape_is_not_listed_among_the_ones_left_out(monkeypatch):
    plan = _priced_web_app()
    plan.composite_of = ["web_app", "realtime"]
    monkeypatch.setattr(plan_module, "build", lambda *a, **k: plan)

    body = client.post(
        "/describe",
        json={"description": "several things", "archetype": "web_app"},
    ).json()
    assert "a web application" not in body["other_shapes"]


def test_an_answer_nobody_narrowed_claims_nothing(monkeypatch):
    """Classification decided, so the price covers what was described and
    there is no caveat to make. A notice here would be noise on every
    ordinary estimate."""
    plan = _priced_web_app()
    plan.composite_of = []
    monkeypatch.setattr(plan_module, "build", lambda *a, **k: plan)

    body = client.post("/describe", json={"description": "a web app"}).json()
    assert body["costed_shape"] is None
    assert body["other_shapes"] == []


# ── cheapest means cheapest ──
#
# The field is documented "Label of the cheapest option that actually meets
# the brief", and a helper computes exactly that -- by price, with a
# docstring explaining that position is not price because "a budget ladder
# can reorder them by cost". /recommend called it. /describe reimplemented it
# inline and asked a different question: whether tier 1 fits the BUDGET. On a
# workload where tier 1 came out dearer than tier 2, it named the dearer one.

def test_cheapest_compliant_is_the_cheapest_compliant_option(monkeypatch):
    plan = _priced_web_app()
    monkeypatch.setattr(plan_module, "build", lambda *a, **k: plan)

    body = client.post("/describe", json={"description": "a web app"}).json()
    priced = {o["label"]: o["monthly_usd"] for o in body["options"] if o["compliant"]}
    assert body["cheapest_compliant"] == min(priced, key=priced.get)


def test_a_dearer_first_tier_does_not_get_called_cheapest(monkeypatch):
    """The regression, forced.

    The tiers are handed over in posture order and labelled positionally, so
    "Cheapest" is whatever came first -- not whatever is cheapest. Swapping
    the first two reproduces the workload where that diverged: the old
    inline version named options[0] whatever it cost, because it never
    compared a price to anything.
    """
    plan = _priced_web_app()
    plan.tiers[0], plan.tiers[1] = plan.tiers[1], plan.tiers[0]
    assert float(plan.tiers[0].monthly_total) > float(plan.tiers[1].monthly_total), (
        "fixture must put the dearer tier first, or this proves nothing"
    )
    monkeypatch.setattr(plan_module, "build", lambda *a, **k: plan)

    body = client.post("/describe", json={"description": "a web app"}).json()
    by_label = {o["label"]: o for o in body["options"]}
    named = by_label[body["cheapest_compliant"]]
    cheapest = min(
        (o for o in body["options"] if o["compliant"]),
        key=lambda o: o["monthly_usd"],
    )
    assert named["monthly_usd"] == cheapest["monthly_usd"]
    # And specifically NOT the label that merely came first.
    assert body["cheapest_compliant"] != "Cheapest"
