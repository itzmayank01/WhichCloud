"""E2 shared-core machines must be priced from what Google bills them for.

Vantage's feed lists e2-micro, e2-small and e2-medium with the 2 vCPUs the guest
sees and prices them like nearly-full machines -- e2-micro at $0.0559/hr in
Mumbai against the $0.0101 Google actually charges, about 5.6x. Google sells
no per-machine SKU for them: usage is metered on the ordinary "E2 Instance
Core" and "E2 Instance Ram" SKUs, for 0.25 / 0.5 / 1 vCPU and 1 / 2 / 4 GB.

The rates below are Google's own Mumbai (asia-south1) Cloud Billing Catalog
SKUs, read on 2026-12-16, so each expected price is the arithmetic Google
bills by, not a restatement of the code under test.

(The catalog's "Micro Instance with burstable CPU running in Mumbai", $0.0091,
is the f1-micro machine, resource group F1Micro -- not e2-micro.)

No database and no network: the machine-type feed is a file built here.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from whichcloud.pricing import gcp

# E2 Instance Core / Ram running in Mumbai ($/vCPU-hr, $/GB-hr).
CORE, RAM = Decimal("0.0261993"), Decimal("0.00351072")
SPOT_CORE, SPOT_RAM = Decimal("0.01572"), Decimal("0.002106")
# Commitment v1: E2 Cpu / Ram in Mumbai for 1 Year.
COMMIT_CORE, COMMIT_RAM = Decimal("0.016505559"), Decimal("0.002211753")

# What Google bills: (billed vCPUs, GB).
SHAPES = {
    "e2-micro": (Decimal("0.25"), Decimal(1)),
    "e2-small": (Decimal("0.5"), Decimal(2)),
    "e2-medium": (Decimal(1), Decimal(4)),
}


def _machine(name, vcpu, memory, ondemand, spot, region="asia-south1"):
    linux = {"ondemand": ondemand}
    if spot is not None:
        linux["spot"] = spot
    return {
        "instance_type": name,
        "vCPU": vcpu,
        "memory": memory,
        "family": "General purpose",
        "pricing": {region: {"linux": linux}},
    }


def _catalog(tmp_path, *, drop=(), edit=None):
    """Mumbai as Vantage lists it: the shared-core rows carry the inflated
    figures the feed really had on 2026-12-16."""
    machines = [
        _machine("e2-standard-2", 2, 8, "0.08048436", "0.048288"),
        _machine("e2-micro", 2, 1, "0.05590932", "0.033546"),
        _machine("e2-small", 2, 2, "0.05942004", "0.035652"),
        _machine("e2-medium", 2, 4, "0.06644148", "0.039864"),
        _machine("n2-standard-2", 2, 8, "0.11", "0.03"),
    ]
    machines = [m for m in machines if m["instance_type"] not in drop]
    if edit:
        edit(machines)
    path = tmp_path / "gcp-instances.json"
    path.write_text(json.dumps(machines))
    return path


def _by_sku(tmp_path, **kw):
    return {p.sku: p for p in gcp.load_compute_prices("india", _catalog(tmp_path, **kw))}


@pytest.mark.parametrize("name", SHAPES)
def test_on_demand_is_what_google_bills(tmp_path, name):
    billed_vcpus, gb = SHAPES[name]
    expected = CORE * billed_vcpus + RAM * gb
    assert _by_sku(tmp_path)[name].price_usd == expected


@pytest.mark.parametrize("name", SHAPES)
def test_spot_is_what_google_bills(tmp_path, name):
    billed_vcpus, gb = SHAPES[name]
    expected = SPOT_CORE * billed_vcpus + SPOT_RAM * gb
    assert _by_sku(tmp_path)[f"{name}:spot"].price_usd == expected


def test_e2_micro_mumbai_is_not_the_feeds_number(tmp_path):
    price = _by_sku(tmp_path)["e2-micro"].price_usd
    assert price == Decimal("0.010060545")
    assert price < Decimal("0.0559") / 5  # the feed's figure, 5.6x too high


def test_a_shared_core_machine_never_costs_more_than_the_next_one_up(tmp_path):
    pts = _by_sku(tmp_path)
    assert (
        pts["e2-micro"].price_usd
        < pts["e2-small"].price_usd
        < pts["e2-medium"].price_usd
        < pts["e2-standard-2"].price_usd
    )


def test_other_machines_keep_the_feeds_price(tmp_path):
    pts = _by_sku(tmp_path)
    assert pts["e2-standard-2"].price_usd == Decimal("0.08048436")
    assert pts["n2-standard-2"].price_usd == Decimal("0.11")
    assert pts["n2-standard-2:spot"].price_usd == Decimal("0.03")


def test_shape_and_burstable_tag_survive(tmp_path):
    micro = _by_sku(tmp_path)["e2-micro"]
    assert (micro.vcpu, micro.memory_gb) == (2, 1.0)  # what the guest sees
    assert "burstable_baseline" in micro.attributes  # the sizing rule's input
    assert "burstable_baseline" not in _by_sku(tmp_path)["e2-standard-2"].attributes


def test_no_reference_price_means_no_row(tmp_path):
    """Without e2-standard-2 there is nothing honest to derive from, and the
    feed's own number is the one we know is wrong."""
    pts = _by_sku(tmp_path, drop=("e2-standard-2",))
    assert not any(sku.startswith(tuple(SHAPES)) for sku in pts)
    assert "n2-standard-2" in pts


def test_no_reference_price_in_this_region_means_no_row(tmp_path):
    def elsewhere(machines):
        ref = next(m for m in machines if m["instance_type"] == "e2-standard-2")
        ref["pricing"] = {"europe-west1": ref["pricing"]["asia-south1"]}

    pts = _by_sku(tmp_path, edit=elsewhere)
    assert not any(sku.startswith(tuple(SHAPES)) for sku in pts)


def test_a_missing_spot_reference_drops_only_the_spot_row(tmp_path):
    def no_spot(machines):
        ref = next(m for m in machines if m["instance_type"] == "e2-standard-2")
        del ref["pricing"]["asia-south1"]["linux"]["spot"]

    pts = _by_sku(tmp_path, edit=no_spot)
    assert pts["e2-micro"].price_usd == CORE * Decimal("0.25") + RAM
    assert "e2-micro:spot" not in pts


def test_memory_out_of_proportion_means_no_row(tmp_path):
    """The derivation is a plain fraction only while memory is 4 GB per billed
    vCPU. If the feed reports different memory the rows are withheld rather
    than priced as though it did not."""
    def odd(machines):
        next(m for m in machines if m["instance_type"] == "e2-small")["memory"] = 4

    pts = _by_sku(tmp_path, edit=odd)
    assert "e2-small" not in pts and "e2-small:spot" not in pts
    assert "e2-micro" in pts and "e2-medium" in pts


# -- committed use -----------------------------------------------------------


def _sku(description, price):
    units, _, frac = f"{price:f}".partition(".")
    nanos = int((frac + "0" * 9)[:9])
    return {
        "description": description,
        "pricingInfo": [{"pricingExpression": {"tieredRates": [
            {"unitPrice": {"units": units, "nanos": nanos}}]}}],
    }


def test_committed_use_bills_the_same_fraction_of_a_core(tmp_path, monkeypatch):
    """The 1-year rows were composed from the 2 guest vCPUs, which made e2-micro
    "committed" at $0.0352/hr -- 3.5x its own on-demand price of $0.0101."""
    path = _catalog(tmp_path)
    real = gcp.load_compute_prices
    monkeypatch.setattr(gcp, "load_compute_prices", lambda region, p=None: real(region, path))
    monkeypatch.setattr(gcp, "find_service_id", lambda name: "svc")
    monkeypatch.setattr(gcp, "fetch_skus", lambda sid: [
        _sku("Commitment v1: E2 Cpu in Mumbai for 1 Year", COMMIT_CORE),
        _sku("Commitment v1: E2 Ram in Mumbai for 1 Year", COMMIT_RAM),
    ])

    committed = {p.sku: p.price_usd for p in gcp.fetch_commitment_prices("india")}
    on_demand = {p.sku: p.price_usd for p in real("india", path)}

    for name, (billed_vcpus, gb) in SHAPES.items():
        price = committed[f"{name}:commit1yr"]
        assert price == COMMIT_CORE * billed_vcpus + COMMIT_RAM * gb
        assert price < on_demand[name]  # a discount, not a surcharge
    # A full-vCPU machine is unaffected.
    assert committed["e2-standard-2:commit1yr"] == COMMIT_CORE * 2 + COMMIT_RAM * 8
