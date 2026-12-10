"""Where the money goes, resolved from the operator's settings or the env.

WHY THIS EXISTS. `upi_manual` reads the payout address from
`WHICHCLOUD_UPI_VPA`. That is a defensible place for it, and it stays
supported -- but in this deployment it had the effect of keeping the only
working payment rail switched off indefinitely, because switching it on
required somebody to open a hosting dashboard, add two variables and wait
for a redeploy. The product could not be bought, and the fix was not in
the code.

A payout address is not deploy configuration. It is the operator's own
banking detail: it belongs to a person rather than to an environment, it
changes without a release, and the person who knows it is the person
using the site, not the person deploying it. So it is stored, set through
the operator's own settings page, and audited.

RESOLUTION ORDER. A saved setting wins over the environment. The
environment is the fallback, which keeps every existing deployment and
every test working unchanged, and keeps a path to configure this where
no database is reachable.

WHAT THIS MODULE DOES NOT CHANGE. The trust model in `upi_manual` is
untouched: a payer's word still grants nothing, and the operator's
approve route is still the only thing that writes a subscription. This
only decides which address a payer is shown.

DURABILITY IS NOT ASSUMED. `billing_store` falls back to SQLite on an
ephemeral disk, and `_execute` fails closed -- a write that cannot land
returns quietly. Either one would mean an operator saves a payout
address, is told it worked, and finds the rail off again after a restart.
So `save()` reads back what it wrote and raises if the value did not
land, and `status()` reports `durable` so the page can say plainly that
this will not survive a restart.
"""

from __future__ import annotations

from .. import billing_store
from . import upi_manual
from .upi_manual import UpiPayee, UpiUnavailable

#: Deliberately namespaced. `billing_settings` is a general key/value
#: table and the next thing stored there should not collide.
KEY_VPA = "upi.vpa"
KEY_PAYEE = "upi.payee"
KEY_HOURS = "upi.review_hours"

#: What `source()` returns. "settings" means an operator typed it here;
#: "env" means it came from the deploy; "" means this rail is off.
SOURCE_SETTINGS = "settings"
SOURCE_ENV = "env"


def _saved() -> tuple[str, str, str]:
    """The saved triple, all empty when nothing is stored or readable."""
    try:
        return (
            billing_store.get_setting(KEY_VPA),
            billing_store.get_setting(KEY_PAYEE),
            billing_store.get_setting(KEY_HOURS),
        )
    except Exception:
        # Same direction as the rest of the store: an unreachable
        # database must not take the pricing page down with it. The env
        # fallback below still gets its turn.
        return ("", "", "")


def payee() -> UpiPayee:
    """The payee a payer should be shown, or raise `UpiUnavailable`.

    Saved settings first, environment second. A saved address that fails
    validation does NOT fall through to the environment: it is a
    configuration error the operator can see and fix on their own
    settings page, and silently paying a different address than the one
    on screen is the worst outcome available here.
    """
    vpa, name, hours = _saved()
    if vpa or name:
        return upi_manual.validate_payee(
            vpa,
            name,
            hours=hours,
            where="the saved UPI address",
            name_where="the saved payee name",
        )
    return upi_manual.payee()


def source() -> str:
    """Which copy of the configuration is in force."""
    vpa, name, _ = _saved()
    if vpa or name:
        return SOURCE_SETTINGS
    try:
        upi_manual.payee()
    except UpiUnavailable:
        return ""
    return SOURCE_ENV


def available() -> bool:
    """True only when a payer could actually be given a payee."""
    try:
        payee()
    except UpiUnavailable:
        return False
    return True


def unavailable_reason() -> str:
    """Why this rail is off, for the operator. Empty when it is on."""
    try:
        payee()
    except UpiUnavailable as exc:
        return str(exc)
    return ""


def review_hours() -> int:
    """The review window to promise, from whichever source is in force."""
    try:
        return payee().review_hours
    except UpiUnavailable:
        _, _, hours = _saved()
        if hours:
            return upi_manual.clamp_hours(hours)
        return upi_manual.review_hours()


def save(*, vpa: str, name: str, hours: object = None, set_by: str) -> UpiPayee:
    """Store a payout address, after validating it. Raises on bad input.

    Validation happens before the write, so a malformed address is never
    stored -- a stored bad value would survive restarts and keep the rail
    broken in a way that looks configured.

    The write is then read back. `billing_store._execute` fails closed, so
    an unreachable database returns from a write without complaint; the
    operator would be told their payout address was saved when it was
    not.
    """
    checked = upi_manual.validate_payee(
        vpa,
        name,
        hours=hours,
        where="the UPI address you entered",
        name_where="the payee name",
    )
    billing_store.put_setting(KEY_VPA, checked.vpa, set_by=set_by)
    billing_store.put_setting(KEY_PAYEE, checked.name, set_by=set_by)
    billing_store.put_setting(KEY_HOURS, str(checked.review_hours), set_by=set_by)

    if billing_store.get_setting(KEY_VPA) != checked.vpa:
        raise UpiUnavailable(
            "The UPI address could not be saved: the database did not "
            "accept the write. Nothing has changed. Check that the "
            "service's database is reachable and try again."
        )
    return checked


def clear(*, set_by: str = "") -> None:
    """Forget the saved address, falling back to the environment.

    Not a delete of the audit trail -- the rows are replaced, not the
    history of the service -- but it does switch the rail off when no
    environment variable is set, which is the intended way to stop taking
    payments.
    """
    for key in (KEY_VPA, KEY_PAYEE, KEY_HOURS):
        try:
            billing_store.delete_setting(key)
        except Exception:
            pass


def status() -> dict:
    """Everything the operator's settings page needs to render.

    Operator-only surface, but note that the VPA itself is not a secret:
    it is printed on the checkout page for every payer. What is withheld
    from non-operators is the ability to change it, not the sight of it.
    """
    vpa, name, hours = _saved()
    meta = {}
    try:
        meta = billing_store.setting_meta(KEY_VPA)
    except Exception:
        meta = {}
    ready = available()
    return {
        "available": ready,
        "source": source(),
        "vpa": vpa,
        "payee_name": name,
        "review_hours": review_hours(),
        "unavailable_reason": unavailable_reason(),
        "env_vpa_set": bool(upi_manual.env(upi_manual.VPA_ENV)),
        "durable": _durable(),
        "set_by": str(meta.get("set_by", "") or ""),
        "updated_at": str(meta.get("updated_at", "") or ""),
        "saved_hours": hours,
    }


def _durable() -> bool:
    try:
        return bool(billing_store.durable())
    except Exception:
        return False
