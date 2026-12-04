"""The compute envelope a plan buys must track the load, not its square.

`_vcpu_for` and `_instances_for` each turned peak_rps into the same
"vCPU needed" figure -- one calling it a per-instance width, the other an
instance count -- and `_spec_for` multiplied them. Nothing in the suite
noticed, because the error is 1x at the rates most fixtures use and only
becomes absurd further up: 500x at 20k rps. These tests pin the envelope
to the load at several sizes so the shape of the error cannot come back.
"""
import math

import pytest

from whichcloud.plan import (
    _INSTANCE_VCPU_LADDER,
    _SCALE_OUT_ABOVE,
    _compute_shape_for,
    _total_vcpu_for,
)
from whichcloud.planner import RPS_PER_VCPU


@pytest.mark.parametrize("peak_rps", [20, 100, 500, 1_000, 5_000, 20_000, 60_000])
def test_provisioned_vcpu_stays_proportional_to_the_rate(peak_rps):
    needed = _total_vcpu_for(peak_rps)
    count, width = _compute_shape_for(peak_rps, high_availability=False)
    provisioned = count * width

    assert provisioned >= needed, "under-provisioned for the stated rate"
    # Rounding up to a stocked width and a whole box costs something; two
    # whole extra boxes at the largest width is the worst honest case.
    assert provisioned <= needed + 2 * _INSTANCE_VCPU_LADDER[-1], (
        f"{peak_rps} rps needs {needed} vCPU but provisions {provisioned}"
    )


def test_the_envelope_grows_linearly_not_quadratically():
    """20x the load must cost about 20x the vCPU, not 400x."""
    base_count, base_width = _compute_shape_for(1_000, high_availability=False)
    big_count, big_width = _compute_shape_for(20_000, high_availability=False)
    growth = (big_count * big_width) / (base_count * base_width)
    assert 15 <= growth <= 25, f"20x the rate grew the fleet {growth:.0f}x"


def test_width_comes_from_the_ladder_so_a_price_can_exist_for_it():
    for peak_rps in (20, 500, 5_000, 20_000, 250_000):
        _, width = _compute_shape_for(peak_rps, high_availability=False)
        assert width in _INSTANCE_VCPU_LADDER, (
            f"{width} vCPU is not a width any catalog stocks"
        )


def test_it_scales_up_before_it_scales_out():
    count, width = _compute_shape_for(5_000, high_availability=False)
    assert count <= _SCALE_OUT_ABOVE
    assert width > _INSTANCE_VCPU_LADDER[0], "stayed narrow and went wide instead"


def test_past_the_widest_box_it_adds_boxes():
    count, width = _compute_shape_for(500_000, high_availability=False)
    assert width == _INSTANCE_VCPU_LADDER[-1]
    assert count > _SCALE_OUT_ABOVE


def test_two_vcpu_is_the_floor_not_a_default():
    assert _total_vcpu_for(0.0) == 2
    count, width = _compute_shape_for(1.0, high_availability=False)
    assert (count, width) == (1, 2)


def test_high_availability_buys_a_second_box_at_full_width():
    """Not two half-width boxes: surviving a failure with half the
    capacity is not what availability=high asked for."""
    plain = _compute_shape_for(20.0, high_availability=False)
    ha = _compute_shape_for(20.0, high_availability=True)
    assert plain == (1, 2)
    assert ha == (2, 2)
    assert ha[1] == plain[1], "HA narrowed the box instead of adding one"


def test_the_floor_never_shrinks_a_fleet_that_is_already_bigger():
    for peak_rps in (5_000, 20_000):
        plain = _compute_shape_for(peak_rps, high_availability=False)
        ha = _compute_shape_for(peak_rps, high_availability=True)
        assert ha[0] >= plain[0] and ha[1] == plain[1]


def test_a_rate_that_needs_one_vcpu_does_not_buy_a_rack():
    count, width = _compute_shape_for(RPS_PER_VCPU, high_availability=False)
    assert count * width <= 4
