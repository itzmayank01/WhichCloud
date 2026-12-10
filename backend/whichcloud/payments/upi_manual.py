"""Paying by UPI transfer, verified by a person, until a gateway is wired.

WHY THIS EXISTS. Both automated gateways are optional, and in this
deployment neither is configured: `/billing/plans` reports
`currencies: []`, so `/pricing` renders every paid tier with a disabled
button reading "Checkout unavailable". The catalog, the entitlements and
the gates behind them are all real and all enforced -- there is simply no
way to hand over money. This module is that way, built from the one
payment rail that needs no merchant onboarding: a UPI transfer to the
operator's own VPA, which the operator then confirms.

WHAT IT IS NOT. It is deliberately NOT a `PaymentGateway` and is NOT in
`CURRENCY_GATEWAY`. A gateway tells us -- signed -- that money moved;
nothing here can. There is no webhook, no signature, and no API that can
be asked whether a transfer landed. So the trust model is inverted and
stated out loud:

    **A payer's word grants nothing.** Submitting a UTR moves the request
    to `awaiting_review` and no further. The plan is granted only when an
    operator, having seen the credit in their own bank or UPI app, calls
    the approve route. The approval is the human equivalent of the signed
    webhook, and it is the only thing in this file that writes a
    subscription.

That is the whole safety property. Everything else is bookkeeping, and it
is bookkeeping that exists so the operator is reconciling against a
reference and an amount this service chose, rather than against a chat
message.

WHY THE VPA IS CONFIGURATION AND NEVER A LITERAL. A VPA is where money
goes. A wrong one in source -- a typo, an invented
placeholder, a handle that belongs to a stranger -- sends real
customers' real rupees to someone else, and the payer has no recourse.
So there is no default, no fallback, and no example value that could be
mistaken for one: unset means this rail is simply absent, exactly as an
unset Stripe key means Stripe is absent. The syntax is checked too, for
the same reason.

NO AUTO-RENEWAL, AND THE UI SAYS SO. A one-off transfer cannot authorize
a future one. An approved manual payment buys a fixed period that ends on
a date and does not renew, which is a different product from the card
subscriptions, so it must never be presented as the same thing.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from urllib.parse import quote

from . import env

#: Where the money goes. No default: see the module docstring.
VPA_ENV = "WHICHCLOUD_UPI_VPA"

#: The name the payer's UPI app shows as the payee. Also no default --
#: a transfer screen reading "WhichCloud" when the bank account is held
#: by a person is how a payer decides they are being scammed and stops.
PAYEE_ENV = "WHICHCLOUD_UPI_PAYEE"

#: How long the operator tells payers to allow for a manual check. Shown
#: in the UI so "under review" comes with an expectation instead of
#: silence. Hours, integer.
REVIEW_HOURS_ENV = "WHICHCLOUD_UPI_REVIEW_HOURS"
DEFAULT_REVIEW_HOURS = 24

#: NPCI's address grammar, tightened to what is actually issuable:
#: `name@psp`, no spaces, no unicode. Not a guarantee the VPA exists --
#: nothing offline can check that -- but it does catch the failure modes
#: that reach production, which are a trailing space pasted from a
#: dashboard, a whole UPI URI pasted into the field, and an email address.
_VPA = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,63})@[A-Za-z][A-Za-z0-9.-]{1,32}$")

#: A payer's transaction reference (UTR/RRN) as their app shows it.
#: Twelve digits for a UTR, but apps label several different references
#: and customers paste whichever they can find, so this is permissive on
#: shape and strict only on length and character set. Stored to reconcile
#: against a bank statement; it is a receipt number, not a credential,
#: and it is never logged.
_PAYER_REF = re.compile(r"^[A-Za-z0-9-]{6,40}$")

#: Our own reference, quoted in the UPI note and in every support reply.
#: Crockford-ish alphabet: no O/0, I/1, or U, so a reference read off a
#: phone screen and typed into a bank app cannot become a different one.
_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTVWXYZ"
REFERENCE_PREFIX = "WC-"

#: What an approved payment buys. A calendar month is not a fixed number
#: of days and this module has no business importing a date library to
#: find out, so the period is stated in days and rounded in the
#: customer's favour: 31 days is never less than the month they paid for,
#: and 366 is never less than the year.
MONTHLY_DAYS = 31
ANNUAL_DAYS = 366

#: Status machine. A request only ever moves forward.
AWAITING_PAYMENT = "awaiting_payment"
AWAITING_REVIEW = "awaiting_review"
APPROVED = "approved"
REJECTED = "rejected"

OPEN_STATUSES = (AWAITING_PAYMENT, AWAITING_REVIEW)


class UpiUnavailable(RuntimeError):
    """This deployment has no UPI payee configured."""


@dataclass(frozen=True)
class UpiPayee:
    vpa: str
    name: str
    review_hours: int


def clamp_hours(raw: object) -> int:
    """A review-window promise this deployment can actually keep.

    Clamped rather than trusted, wherever the number came from: a 0 would
    promise an instant review that no human can keep, and a 10000 is a
    typo. Anything unparseable falls back to the default rather than
    raising, because a bad review window is cosmetic -- it must never be
    the reason a payer cannot be shown where to send money.
    """
    try:
        hours = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_REVIEW_HOURS
    return max(1, min(hours, 14 * 24))


def review_hours() -> int:
    return clamp_hours(env(REVIEW_HOURS_ENV))


def validate_payee(
    vpa: str,
    name: str,
    *,
    hours: object = None,
    where: str = "",
    name_where: str = "",
) -> UpiPayee:
    """Check a payee pair from any source, or raise `UpiUnavailable`.

    The same three checks guard every way a payout address can reach this
    service -- an environment variable at deploy time, or the operator
    typing it into their own settings page -- because the cost of a wrong
    one does not depend on how it arrived.

    `where` and `name_where` name the two fields as the operator sees
    them, so the error says which copy to go and fix. That matters more
    than it looks: the half-configured case is an address with no payee
    name, and an operator can only act on it if they are told the exact
    name of the field that is missing. Defaults name the environment
    variables, which is where this configuration lived first.
    """
    label_vpa = where or VPA_ENV
    label_name = name_where or PAYEE_ENV
    vpa = (vpa or "").strip()
    name = (name or "").strip()
    if not vpa:
        raise UpiUnavailable(f"UPI payment is not set up: {label_vpa} is unset")
    if not _VPA.match(vpa):
        # Named explicitly. A malformed VPA is the one configuration
        # error here whose cost is a customer's money going nowhere
        # recoverable, so it fails loudly instead of being passed on to
        # a payer's app to reject -- or worse, accept.
        raise UpiUnavailable(
            f"{label_vpa} is not a valid UPI address: expected "
            "`name@bank`, with no spaces"
        )
    if not name:
        raise UpiUnavailable(
            f"UPI payment is half-configured: {label_vpa} is set but "
            f"{label_name} is not, so the payer's app would show no payee "
            "name. Refusing to ask anyone for money."
        )
    return UpiPayee(vpa=vpa, name=name, review_hours=clamp_hours(hours))


def payee() -> UpiPayee:
    """The payee configured by environment variable, or raise.

    Raises rather than returning a sentinel because every caller that
    wants this is about to show somebody where to send money, and there
    is no safe way to continue without it.

    This is only the environment half. `upi_settings.payee()` is what the
    routes call: it prefers a payee the operator saved through the UI and
    falls back to this.
    """
    return validate_payee(
        env(VPA_ENV),
        env(PAYEE_ENV),
        hours=env(REVIEW_HOURS_ENV),
        where=VPA_ENV,
    )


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


def new_reference() -> str:
    """A fresh payment reference. 8 characters, ~40 bits.

    Random rather than sequential: a sequential reference tells every
    customer how many have paid, and lets anyone guess the next one.
    Guessing matters because the reference is what a payer quotes, and
    the review list is keyed by it.
    """
    body = "".join(secrets.choice(_ALPHABET) for _ in range(8))
    return f"{REFERENCE_PREFIX}{body}"


def valid_reference(reference: str) -> bool:
    if not reference.startswith(REFERENCE_PREFIX):
        return False
    body = reference[len(REFERENCE_PREFIX):]
    return len(body) == 8 and all(c in _ALPHABET for c in body)


def clean_payer_ref(raw: str) -> str:
    """The payer's transaction reference, normalized, or raise ValueError.

    Spaces are stripped from the middle as well as the ends: UPI apps
    display a UTR in groups, and a customer copying one by hand types the
    groups.
    """
    candidate = "".join((raw or "").split()).upper()
    if not _PAYER_REF.match(candidate):
        raise ValueError(
            "That does not look like a UPI transaction reference. Open the "
            "payment in your UPI app and copy the UTR or transaction ID -- "
            "usually 12 digits."
        )
    return candidate


def amount_major(amount_paise: int) -> str:
    """Paise as the rupee string a UPI URI requires: always 2 decimals.

    Never float arithmetic. `249000 / 100` is exact today and a price
    that rounds to 2489.99 one day is not a bug anybody finds before a
    customer does.
    """
    rupees, paise = divmod(int(amount_paise), 100)
    return f"{rupees}.{paise:02d}"


def payment_uri(amount_paise: int, reference: str, *, payee_info: UpiPayee) -> str:
    """The `upi://pay` URI: the QR's contents and the app-intent link.

    Every UPI app on the payer's phone understands this, which is what
    makes this rail work without embedding anybody's SDK. The amount is
    in the URI so the payer cannot be asked to type it, and `tn` carries
    our reference so it lands in the bank narration when the app does not
    let them edit it.

    `payee_info` is required and has no default. It used to fall back to
    `payee()`, which reads the environment -- so once a payout address
    could also come from the operator's saved settings, that default was
    a way to encode one address into the QR while the page printed
    another. A caller that has not decided which payee it means should
    not be able to build a payment URI at all.
    """
    info = payee_info
    note = f"WhichCloud {reference}"
    return (
        "upi://pay"
        f"?pa={quote(info.vpa, safe='')}"
        f"&pn={quote(info.name, safe='')}"
        f"&am={amount_major(amount_paise)}"
        "&cu=INR"
        f"&tn={quote(note, safe='')}"
    )


def period_days(annual: bool) -> int:
    return ANNUAL_DAYS if annual else MONTHLY_DAYS
