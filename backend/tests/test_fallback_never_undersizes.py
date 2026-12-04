"""The offline catalog may refuse a size; it may not substitute a smaller one.

When Postgres is unreachable the store answers from
`fallback_catalog.json`, whose largest compute entry is 4 vCPU / 16 GB.
The size filter used to be dropped when nothing matched, so a 32 vCPU
request came back as a 2 vCPU / 0.5 GB t4g.nano at $0.0042/hr -- a ~32x
under-price, returned with exactly the confidence of a real quote. The
estimator already knows how to say "no price for this component": it
appends to `estimate.missing`. Returning None is therefore the honest
answer, and these tests hold the store to it.
"""
import pytest

from whichcloud.pricing.store import (
    ComputeQuery,
    _find_fallback_compute,
    _find_fallback_database,
)

REGION = "ap-south-1"


@pytest.mark.parametrize("min_vcpu,min_memory_gb", [(2, 4.0), (4, 8.0)])
def test_a_size_the_catalog_stocks_is_still_answered(min_vcpu, min_memory_gb):
    pt = _find_fallback_compute(
        ComputeQuery(region=REGION, min_vcpu=min_vcpu, min_memory_gb=min_memory_gb),
        "aws",
    )
    assert pt is not None, "refused a size the offline catalog actually has"
    assert pt.vcpu >= min_vcpu and pt.memory_gb >= min_memory_gb


@pytest.mark.parametrize("min_vcpu", [8, 16, 32, 64])
def test_a_size_it_does_not_stock_is_refused_not_downgraded(min_vcpu):
    pt = _find_fallback_compute(
        ComputeQuery(region=REGION, min_vcpu=min_vcpu, min_memory_gb=min_vcpu * 2.0),
        "aws",
    )
    assert pt is None, (
        f"{min_vcpu} vCPU answered with {pt.sku} "
        f"({pt.vcpu} vCPU/{pt.memory_gb} GB at ${pt.price_usd}/hr)"
    )


def test_whatever_comes_back_always_meets_the_request():
    """The invariant, stated once over the whole ladder."""
    for min_vcpu in (1, 2, 4, 8, 16, 32, 64, 96):
        for mem_factor in (1.0, 2.0, 4.0):
            query = ComputeQuery(
                region=REGION,
                min_vcpu=min_vcpu,
                min_memory_gb=min_vcpu * mem_factor,
            )
            pt = _find_fallback_compute(query, "aws")
            if pt is None:
                continue
            assert pt.vcpu >= query.min_vcpu
            assert pt.memory_gb >= query.min_memory_gb


def test_a_provider_with_a_thin_catalog_does_not_get_a_nano():
    """gcp and azure have a handful of entries each. Crossing the
    provider line for a right-sized box is a defensible stand-in;
    crossing the size line is not."""
    for provider in ("gcp", "azure"):
        pt = _find_fallback_compute(
            ComputeQuery(region=REGION, min_vcpu=32, min_memory_gb=64.0), provider
        )
        assert pt is None or (pt.vcpu >= 32 and pt.memory_gb >= 64.0)


@pytest.mark.parametrize("multi_az", [False, True])
def test_the_database_fallback_follows_the_same_rule(multi_az):
    for min_vcpu in (8, 16, 32, 64):
        pt = _find_fallback_database(
            "aws", REGION, min_vcpu, min_vcpu * 2.0, multi_az
        )
        assert pt is None or (pt.vcpu >= min_vcpu and pt.memory_gb >= min_vcpu * 2.0)


def test_a_database_size_it_stocks_is_still_answered():
    pt = _find_fallback_database("aws", REGION, 2, 1.0, False)
    assert pt is not None and pt.vcpu >= 2
