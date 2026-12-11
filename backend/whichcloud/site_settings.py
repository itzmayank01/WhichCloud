"""Public contact details for this deployment, set by the operator.

WHY THIS EXISTS, AND IT IS NOT A NICE-TO-HAVE. The pricing page shipped
with `sales@whichcloud.com` as the Enterprise tier's only call to action,
and `support@whichcloud.com` in the FAQ. `whichcloud.com` is a
registered domain with live MX records that belongs to somebody else. So
the highest-value tier on the page -- the one with no self-serve
checkout, whose entire conversion path is that link -- has been handing
prospective customers' business enquiries to a stranger's mailbox, and
the Enterprise FAQ has been sending people asking for discounted access
to the same place.

A placeholder address that happens to resolve is worse than a broken
one. A broken one bounces and the sender tries again; this one is
delivered, read by someone else, and silently lost.

SO THERE IS NO DEFAULT. Same rule as the UPI payout address next door,
for the same reason: a contact address that is wrong by default is worse
than one that is absent, because absent is visible. Unset means the page
shows no address at all and says plainly that checkout is not set up
rather than inventing somewhere to write to.

WHAT IS AND IS NOT CHECKED. The syntax check here catches a typo, not a
lie -- nothing offline can tell whether a mailbox exists or who reads
it. What it does enforce is that the operator typed one address, in the
shape of an address, with no spaces or display name wrapped around it.
"""

from __future__ import annotations

import re

from . import billing_store

#: Namespaced the same way the UPI keys are, in the same table.
KEY_CONTACT = "site.contact_email"

#: Deliberately loose on the local part and strict on the shape. RFC 5322
#: permits a great deal that no real mailbox uses, and a stricter pattern
#: here would reject a valid address an operator actually owns -- which
#: would push them back to having no address at all, the state this
#: module exists to end.
_EMAIL = re.compile(r"^[^@\s<>,;]{1,64}@[A-Za-z0-9]([A-Za-z0-9.-]{0,253})\.[A-Za-z]{2,}$")


class InvalidContact(ValueError):
    """The submitted contact address is not usable."""


def contact_email() -> str:
    """The configured public contact address, or empty.

    Empty is a normal, supported state and every caller must render it as
    "no address" rather than substituting one.
    """
    try:
        value = billing_store.get_setting(KEY_CONTACT)
    except Exception:
        # Same direction as the rest of the store: an unreachable
        # database must not take the pricing page down. No address is
        # the safe answer, because it is the honest one.
        return ""
    return value if _EMAIL.match(value or "") else ""


def validate_contact(raw: str) -> str:
    """Normalize and check an address, or raise `InvalidContact`."""
    value = (raw or "").strip()
    if not value:
        raise InvalidContact("Enter an email address, or clear it to show none.")
    if not _EMAIL.match(value):
        raise InvalidContact(
            "That does not look like an email address. Enter just the "
            "address itself, like you@yourdomain.com -- no name and no "
            "angle brackets."
        )
    return value


def save_contact_email(raw: str, *, set_by: str) -> str:
    """Store a public contact address. Validates, writes, reads back."""
    value = validate_contact(raw)
    billing_store.put_setting(KEY_CONTACT, value, set_by=set_by)
    if billing_store.get_setting(KEY_CONTACT) != value:
        raise InvalidContact(
            "The address could not be saved: the database did not accept "
            "the write. Nothing has changed."
        )
    return value


def clear_contact_email(*, set_by: str = "") -> None:
    try:
        billing_store.delete_setting(KEY_CONTACT)
    except Exception:
        pass
