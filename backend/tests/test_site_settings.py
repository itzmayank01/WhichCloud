"""No invented contact address, ever again.

The pricing page shipped with `sales@whichcloud.com` as the Enterprise
tier's only call to action, and `support@whichcloud.com` in the FAQ.
That domain is registered to somebody else and has live MX records, so
those enquiries were delivered and read by a stranger rather than
bouncing. These tests pin the rule that replaced it: there is no
default, unset renders as no address, and nothing resembling a
placeholder lives in the source.
"""

from __future__ import annotations

import pytest

from whichcloud import billing_store, site_settings


@pytest.fixture(autouse=True)
def clean_store(monkeypatch, tmp_path):
    monkeypatch.setattr(billing_store, "DSN", "")
    monkeypatch.setattr(billing_store, "_SQLITE_FILE", str(tmp_path / "s.db"))
    monkeypatch.setattr(billing_store, "_backend", None)
    yield
    monkeypatch.setattr(billing_store, "_backend", None)


def test_unset_is_empty_and_that_is_a_supported_state():
    assert site_settings.contact_email() == ""


def test_an_operator_can_publish_an_address():
    site_settings.save_contact_email("hello@example.org", set_by="user_1")
    assert site_settings.contact_email() == "hello@example.org"


def test_clearing_returns_to_showing_nothing():
    site_settings.save_contact_email("hello@example.org", set_by="user_1")
    site_settings.clear_contact_email(set_by="user_1")
    assert site_settings.contact_email() == ""


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "nope", "a b@example.com", "Name <a@example.com>", "a@b",
     "a@b.c,d@e.fg", "@example.com", "two@addresses@example.com"],
)
def test_a_malformed_address_is_never_stored(bad):
    with pytest.raises(site_settings.InvalidContact):
        site_settings.save_contact_email(bad, set_by="user_1")
    assert site_settings.contact_email() == ""


def test_surrounding_whitespace_is_forgiven():
    saved = site_settings.save_contact_email("  hi@example.org \n", set_by="u")
    assert saved == "hi@example.org"


def test_a_write_that_does_not_land_is_not_reported_as_saved(monkeypatch):
    monkeypatch.setattr(billing_store, "put_setting", lambda *a, **k: None)
    with pytest.raises(site_settings.InvalidContact) as caught:
        site_settings.save_contact_email("hi@example.org", set_by="u")
    assert "could not be saved" in str(caught.value)


def test_a_stored_value_that_is_not_an_address_reads_as_absent():
    """A hand-edited row must not become a mailto on a public page."""
    billing_store.put_setting(site_settings.KEY_CONTACT, "not an address")
    assert site_settings.contact_email() == ""


def test_an_unreachable_store_reads_as_absent(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("database is down")

    monkeypatch.setattr(billing_store, "get_setting", boom)
    assert site_settings.contact_email() == ""


def test_no_contact_address_is_a_literal_in_the_source():
    """The exact bug this module replaced: a plausible address in code."""
    import inspect

    source = inspect.getsource(site_settings)
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith(("#", "*", '"""')) or "whichcloud.com" in stripped:
            continue  # the docstring names the bad address on purpose
        assert not site_settings._EMAIL.match(stripped.strip("\"'")), line
