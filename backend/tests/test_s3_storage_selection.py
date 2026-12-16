"""S3 storage prices must not depend on the order AWS lists its products in.

AWS files several products under one `storageClass`. "Archive" is Glacier at
$0.0045 plus two transient restore-staging products at $0.023; the loader kept
whichever the file listed first. The same Mumbai catalog therefore priced "S3
Archive" at $0.0045 in September and $0.023 in December -- 5x -- without the
class having been repriced. These tests build the document in every listing
order and require the same answer from each.
"""

from __future__ import annotations

import itertools
from decimal import Decimal

import pytest

from whichcloud.pricing import aws

# (storageClass, volumeType, $/GB-month) -- the shapes AWS published for
# ap-south-1 on 2026-12-14.
PRODUCTS = [
    ("Archive", "Amazon Glacier", "0.0045"),
    ("Archive", "Amazon Glacier Staging", "0.023"),
    ("Archive", "Glacier Deep Archive", "0.023"),
    ("Infrequent Access", "One Zone - Infrequent Access", "0.011"),
    ("Infrequent Access", "Standard - Infrequent Access", "0.0138"),
    ("Intelligent-Tiering", "Intelligent-Tiering Archive Instant Access", "0.005"),
    ("Intelligent-Tiering", "Intelligent-Tiering Frequent Access", "0.025"),
    ("Intelligent-Tiering", "IntelligentTieringDeepArchiveAccess", "0.002"),
    ("General Purpose", "Standard", "0.025"),
]


def _doc(products: list[tuple[str, str, str]]) -> dict:
    prods: dict[str, dict] = {}
    on_demand: dict[str, dict] = {}
    for i, (storage_class, volume_type, price) in enumerate(products):
        sku = f"SKU{i:03d}"
        prods[sku] = {
            "productFamily": "Storage",
            "attributes": {"storageClass": storage_class, "volumeType": volume_type},
        }
        on_demand[sku] = {
            f"{sku}.T": {
                "priceDimensions": {
                    f"{sku}.T.D": {
                        "unit": "GB-Mo",
                        "beginRange": "0",
                        "pricePerUnit": {"USD": price},
                    }
                }
            }
        }
    return {"products": prods, "terms": {"OnDemand": on_demand}}


def _priced(monkeypatch, products) -> dict[str, Decimal]:
    monkeypatch.setattr(aws, "_load_bulk", lambda service, region: _doc(products))
    return {p.sku: p.price_usd for p in aws.load_storage_prices("india")}


def test_each_class_is_priced_by_its_headline_product(monkeypatch):
    prices = _priced(monkeypatch, PRODUCTS)
    assert prices["s3:archive"] == Decimal("0.0045")  # Glacier, not the $0.023 staging
    assert prices["s3:infrequent-access"] == Decimal("0.0138")  # Standard-IA, not One Zone
    assert prices["s3:intelligent-tiering"] == Decimal("0.025")  # Frequent Access tier
    assert prices["s3:general-purpose"] == Decimal("0.025")


@pytest.mark.parametrize(
    "order", list(itertools.permutations(range(3))), ids=lambda o: "".join(map(str, o))
)
def test_archive_does_not_depend_on_listing_order(monkeypatch, order):
    archive = [p for p in PRODUCTS if p[0] == "Archive"]
    shuffled = [archive[i] for i in order]
    assert _priced(monkeypatch, shuffled)["s3:archive"] == Decimal("0.0045")


def test_whole_catalog_is_identical_in_forward_and_reverse_order(monkeypatch):
    forward = _priced(monkeypatch, PRODUCTS)
    backward = _priced(monkeypatch, list(reversed(PRODUCTS)))
    assert forward == backward


def test_an_unnamed_class_still_resolves_the_same_way_every_time(monkeypatch):
    # No representative is configured for this class, so the rule must still
    # be a function of the data and not of how the file was written.
    unknown = [
        ("Brand New Class", "Zeta Tier", "0.5"),
        ("Brand New Class", "Alpha Tier", "0.1"),
    ]
    a = _priced(monkeypatch, unknown)["s3:brand-new-class"]
    b = _priced(monkeypatch, list(reversed(unknown)))["s3:brand-new-class"]
    assert a == b == Decimal("0.1")  # sorted by volumeType: Alpha before Zeta


def test_non_storage_meters_in_the_family_are_still_ignored(monkeypatch):
    doc = _doc(PRODUCTS)
    doc["products"]["TAG"] = {
        "productFamily": "Storage",
        "attributes": {"storageClass": "Tags", "volumeType": "Tags"},
    }
    doc["terms"]["OnDemand"]["TAG"] = {
        "TAG.T": {
            "priceDimensions": {
                "TAG.T.D": {
                    "unit": "TagHrs",
                    "beginRange": "0",
                    "pricePerUnit": {"USD": "0.01"},
                }
            }
        }
    }
    monkeypatch.setattr(aws, "_load_bulk", lambda service, region: doc)
    assert "s3:tags" not in {p.sku for p in aws.load_storage_prices("india")}
