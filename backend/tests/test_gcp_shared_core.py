"""E2 shared-core machines must be priced as a fraction of e2-standard-2."""

import json
from decimal import Decimal

from whichcloud.pricing import gcp


def _catalog(tmp_path):
    def m(name, vcpu, mem, od, spot):
        return {"instance_type": name, "vCPU": vcpu, "memory": mem, "family": "General purpose",
                "pricing": {"asia-south1": {"linux": {"ondemand": od, "spot": spot}}}}
    data = [
        m("e2-standard-2", 2, 8, "0.08048436", "0.048288"),
        m("e2-micro", 2, 1, "0.05590932", "0.033546"),
        m("e2-small", 2, 2, "0.05942004", "0.035652"),
        m("e2-medium", 2, 4, "0.06644148", "0.039864"),
    ]
    path = tmp_path / "gcp.json"
    path.write_text(json.dumps(data))
    return path


def test_shared_core_is_a_fraction_of_the_reference(tmp_path):
    pts = {p.sku: p.price_usd for p in gcp.load_compute_prices("india", _catalog(tmp_path))}
    ref = Decimal("0.08048436")
    assert pts["e2-micro"] == ref / 8
    assert pts["e2-small"] == ref / 4
    assert pts["e2-medium"] == ref / 2
    assert pts["e2-micro:spot"] == Decimal("0.048288") / 8
