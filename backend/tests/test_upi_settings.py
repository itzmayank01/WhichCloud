"""The payout address can be set from the UI, and badly set never sticks.

These tests exist because of what the environment-only arrangement cost:
the one working payment rail stayed switched off through several
sessions, because turning it on was a hosting-dashboard task rather than
a product one. Moving it into the database buys that back, and buys three
new ways to be wrong, which is what is pinned here:

1. A saved address must WIN over the environment, or an operator changes
   it on their settings page and payers keep being shown the old one.
2. A saved address must never fall back to the environment when it is
   malformed -- silently charging to a different address than the one on
   screen is the worst outcome this rail has.
3. A write that did not land must not be reported as saved.
"""

from __future__ import annotations

import pytest

from whichcloud import billing_store
from whichcloud.payments import upi_manual, upi_settings

#: Fabricated. Not a real address, and no real one belongs in this repo:
#: see `test_the_payee_is_never_a_literal_in_the_source` next door.
SAVED_VPA = "saved.example@examplebank"
ENV_VPA = "env.example@examplebank"


@pytest.fixture(autouse=True)
def clean_store(monkeypatch, tmp_path):
    """A private SQLite store, and no inherited UPI environment."""
    monkeypatch.setattr(billing_store, "DSN", "")
    monkeypatch.setattr(billing_store, "_SQLITE_FILE", str(tmp_path / "b.db"))
    # None, not "sqlite": `_resolve_backend` is what creates the schema,
    # so pre-setting the answer gives you a store with no tables in it.
    monkeypatch.setattr(billing_store, "_backend", None)
    monkeypatch.delenv(upi_manual.VPA_ENV, raising=False)
    monkeypatch.delenv(upi_manual.PAYEE_ENV, raising=False)
    monkeypatch.delenv(upi_manual.REVIEW_HOURS_ENV, raising=False)
    yield
    monkeypatch.setattr(billing_store, "_backend", None)


def test_unconfigured_is_off_and_says_why():
    assert upi_settings.available() is False
    assert upi_settings.source() == ""
    assert upi_manual.VPA_ENV in upi_settings.unavailable_reason()


def test_an_operator_can_switch_the_rail_on_without_a_redeploy():
    """The whole point. No environment variable is set in this test."""
    saved = upi_settings.save(
        vpa=SAVED_VPA, name="Example Operator", hours=12, set_by="user_1"
    )
    assert saved.vpa == SAVED_VPA
    assert upi_settings.available() is True
    assert upi_settings.source() == upi_settings.SOURCE_SETTINGS
    assert upi_settings.unavailable_reason() == ""
    assert upi_settings.review_hours() == 12


def test_a_saved_address_beats_the_environment(monkeypatch):
    monkeypatch.setenv(upi_manual.VPA_ENV, ENV_VPA)
    monkeypatch.setenv(upi_manual.PAYEE_ENV, "Env Operator")
    assert upi_settings.source() == upi_settings.SOURCE_ENV
    assert upi_settings.payee().vpa == ENV_VPA

    upi_settings.save(vpa=SAVED_VPA, name="Example Operator", set_by="user_1")
    assert upi_settings.source() == upi_settings.SOURCE_SETTINGS
    assert upi_settings.payee().vpa == SAVED_VPA


def test_clearing_falls_back_to_the_environment(monkeypatch):
    monkeypatch.setenv(upi_manual.VPA_ENV, ENV_VPA)
    monkeypatch.setenv(upi_manual.PAYEE_ENV, "Env Operator")
    upi_settings.save(vpa=SAVED_VPA, name="Example Operator", set_by="user_1")
    upi_settings.clear(set_by="user_1")
    assert upi_settings.source() == upi_settings.SOURCE_ENV
    assert upi_settings.payee().vpa == ENV_VPA


@pytest.mark.parametrize(
    "vpa, name",
    [
        ("not-an-address", "Example Operator"),
        ("spaces in@bank", "Example Operator"),
        ("upi://pay?pa=x@bank", "Example Operator"),
        ("someone@example.com ", ""),
        ("", "Example Operator"),
    ],
)
def test_a_bad_address_is_never_stored(vpa, name):
    with pytest.raises(upi_manual.UpiUnavailable):
        upi_settings.save(vpa=vpa, name=name, set_by="user_1")
    assert billing_store.get_setting(upi_settings.KEY_VPA) == ""
    assert upi_settings.available() is False


def test_a_malformed_saved_address_does_not_fall_back_to_the_environment(
    monkeypatch,
):
    """The dangerous case: the page would print one address, the QR another."""
    monkeypatch.setenv(upi_manual.VPA_ENV, ENV_VPA)
    monkeypatch.setenv(upi_manual.PAYEE_ENV, "Env Operator")
    # Written under the store's nose, as a bad migration or a hand-edited
    # row would be -- `save` itself refuses this.
    billing_store.put_setting(upi_settings.KEY_VPA, "broken address")
    billing_store.put_setting(upi_settings.KEY_PAYEE, "Example Operator")

    assert upi_settings.available() is False
    with pytest.raises(upi_manual.UpiUnavailable):
        upi_settings.payee()
    assert "saved" in upi_settings.unavailable_reason()


def test_a_write_that_does_not_land_is_not_reported_as_saved(monkeypatch):
    """`billing_store._execute` fails closed, so a write can do nothing."""
    monkeypatch.setattr(billing_store, "put_setting", lambda *a, **k: None)
    with pytest.raises(upi_manual.UpiUnavailable) as caught:
        upi_settings.save(vpa=SAVED_VPA, name="Example Operator", set_by="user_1")
    assert "could not be saved" in str(caught.value)


def test_the_review_promise_is_clamped_whatever_was_saved():
    for given, expected in [(0, 1), (-5, 1), (99999, 14 * 24), ("", 24)]:
        saved = upi_settings.save(
            vpa=SAVED_VPA, name="Example Operator", hours=given, set_by="u"
        )
        assert saved.review_hours == expected


def test_who_set_the_payout_address_is_recorded():
    """It is where money goes. A silent change is the audit question."""
    upi_settings.save(vpa=SAVED_VPA, name="Example Operator", set_by="user_42")
    status = upi_settings.status()
    assert status["set_by"] == "user_42"
    assert status["updated_at"]


def test_an_unreachable_store_still_lets_the_pricing_page_render(monkeypatch):
    """Resolution must not raise anything but UpiUnavailable."""
    def boom(*a, **k):
        raise RuntimeError("database is down")

    monkeypatch.setattr(billing_store, "get_setting", boom)
    assert upi_settings.available() is False
    assert upi_settings.source() == ""
    assert upi_settings.review_hours() == upi_manual.DEFAULT_REVIEW_HOURS


def test_the_saved_address_is_never_a_literal_in_this_module():
    """Same rule as the env path: no VPA-shaped string in the source."""
    import inspect

    source = inspect.getsource(upi_settings)
    for line in source.splitlines():
        if "@" in line and "example" not in line.lower():
            assert not upi_manual._VPA.search(line.strip().strip("\"'")), line
