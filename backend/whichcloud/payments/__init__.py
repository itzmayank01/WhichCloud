"""Taking money, over two gateways, without the rest of the app noticing.

Stripe charges the USD prices, Razorpay the INR ones, and Clerk says who
is asking. Three systems, one rule: **nothing downstream of this package
may be able to tell which gateway paid.** Both write the same
`Subscription` row keyed by the Clerk user id, `plans.entitlements_for()`
takes a plan id and nothing else, and no route asks "did they pay with a
card or UPI". That is what keeps a second gateway from doubling the
number of permission paths.

WHY NO SDKs.
Neither `stripe` nor `razorpay` is a dependency, and that is deliberate.
This repo's single most recurring bug is an import that is present in a
long-lived venv and absent from every clean build -- it has shipped four
times (python-multipart, PyJWT, python-hcl2, boto3), and each time the
symptom was a feature that could not work in production at all. Both
gateways need exactly two things from us: one HTTPS POST to start a
checkout, and an HMAC-SHA256 check on a webhook. `httpx` is already
declared and `hmac` is stdlib, so the whole integration adds no new
dependency and no new version to drift.

WHAT IS TRUSTED.
Only the webhook, and only after its signature verifies. The browser is
never believed about what it bought: the client asks for a plan id, the
gateway is told the price from `plans.py` server-side, and the
entitlement is granted only when the gateway tells us -- signed -- that
money moved. A `?plan=enterprise` in a redirect URL changes nothing.

Secrets come from the environment and are never logged, never returned
in a response, and never written to the database. A gateway with no
secret configured is *absent*, not permissive: `available()` reports
False and checkout refuses, rather than quietly succeeding.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import dataclass, field
from typing import Literal, Protocol

__all__ = [
    "CheckoutRequest",
    "CheckoutSession",
    "GatewayError",
    "GatewayUnavailable",
    "NormalizedEvent",
    "PaymentGateway",
    "SignatureInvalid",
    "constant_time_equal",
    "for_currency",
    "gateway",
    "gateways",
    "signed_digest",
]

#: Which gateway serves which currency. The mapping is one-way on purpose:
#: a caller names a currency, never a gateway, so adding a third gateway
#: is a line here rather than a branch at every call site.
CURRENCY_GATEWAY: dict[str, str] = {"usd": "stripe", "inr": "razorpay"}

EventType = Literal[
    "subscription_active",
    "subscription_canceled",
    "payment_failed",
    "ignored",
]


class GatewayError(RuntimeError):
    """The gateway was reachable and said no."""


class GatewayUnavailable(GatewayError):
    """The gateway is not configured in this deployment.

    Distinct from `GatewayError` because the fix is different: this one is
    a missing environment variable, not a declined card. Routes turn it
    into a 503 with a message naming the gateway, so a half-configured
    deploy is obvious instead of looking like a payment failure.
    """


class SignatureInvalid(GatewayError):
    """A webhook body did not match its signature. Never retried."""


@dataclass(frozen=True)
class CheckoutRequest:
    """Everything needed to start a checkout, assembled server-side.

    `amount_minor` is NOT taken from the client. It is read from
    `plans.py` by the route before this is constructed, so a tampered
    request can select a different plan but never a different price for
    it -- and selecting a plan it did not pay for is caught by the
    webhook, which reports what the gateway actually charged.
    """

    user_id: str
    plan_id: str
    currency: str
    amount_minor: int
    plan_name: str
    annual: bool = False
    email: str = ""
    success_url: str = ""
    cancel_url: str = ""


@dataclass(frozen=True)
class CheckoutSession:
    """Where to send the browser, and what to remember about it."""

    url: str
    gateway: str
    reference: str
    #: Echoed back so the caller can log what it started without having to
    #: re-derive it from the gateway's response shape.
    plan_id: str = ""


@dataclass(frozen=True)
class NormalizedEvent:
    """A gateway webhook, reduced to the four things we act on.

    Both gateways' vocabularies collapse to this. `event_id` is what makes
    replay safe: the store records it and refuses to apply the same id
    twice, because both gateways retry on any non-2xx and Razorpay in
    particular will resend `subscription.charged` on every renewal.
    """

    event_id: str
    type: EventType
    gateway: str
    user_id: str = ""
    plan_id: str = ""
    gateway_customer_id: str = ""
    gateway_subscription_id: str = ""
    #: Unix seconds the paid period runs to, 0 when the gateway did not say.
    period_end: int = 0
    status: str = ""
    raw_type: str = ""


class PaymentGateway(Protocol):
    """What a gateway must do. Two methods and a flag."""

    name: str

    def available(self) -> bool:
        """True only when this deployment has the secrets to use it."""

    def create_checkout(self, req: CheckoutRequest) -> CheckoutSession:
        """Start a hosted checkout. Raises GatewayUnavailable if unconfigured."""

    def parse_webhook(
        self, body: bytes, headers: dict[str, str]
    ) -> NormalizedEvent:
        """Verify the signature, then normalize. Raises SignatureInvalid."""


# ------------------------------------------------------------ shared crypto


def signed_digest(secret: str, payload: bytes) -> str:
    """HMAC-SHA256 hex digest. Both gateways sign this way."""
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def constant_time_equal(a: str, b: str) -> bool:
    """`hmac.compare_digest`, with the str/bytes handling in one place.

    Deliberately not `==`. Signature comparison with `==` leaks the
    position of the first wrong byte through timing, which is enough to
    forge a digest given patience.
    """
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def within_tolerance(timestamp: int, tolerance_s: int = 300) -> bool:
    """Is a signed timestamp recent enough to accept?

    A valid signature is valid forever, so without this a captured
    webhook can be replayed at any later time. Five minutes is Stripe's
    own default tolerance.
    """
    return abs(time.time() - timestamp) <= tolerance_s


def env(*names: str, default: str = "") -> str:
    """First non-empty environment variable among `names`.

    Several names because the deploy targets disagree about spelling:
    Render has one set, Vercel another, and a local `.env` a third.
    """
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return default


# -------------------------------------------------------------- the registry


def gateways() -> dict[str, PaymentGateway]:
    """Every gateway this build knows about, configured or not.

    Imported lazily so that `plans.py` and the pricing route stay usable
    in a deployment with no payment secrets at all -- the catalog is
    public information and should render whether or not anyone can be
    charged.
    """
    from .razorpay_gateway import RazorpayGateway
    from .stripe_gateway import StripeGateway

    return {"stripe": StripeGateway(), "razorpay": RazorpayGateway()}


def gateway(name: str) -> PaymentGateway:
    found = gateways().get((name or "").strip().lower())
    if found is None:
        raise GatewayUnavailable(f"no payment gateway named {name!r}")
    return found


def for_currency(currency: str) -> PaymentGateway:
    """The gateway that charges in this currency."""
    key = (currency or "").strip().lower()
    name = CURRENCY_GATEWAY.get(key)
    if name is None:
        raise GatewayUnavailable(
            f"no gateway charges in {key!r}; "
            f"supported: {', '.join(sorted(CURRENCY_GATEWAY))}"
        )
    return gateway(name)


def available_currencies() -> list[str]:
    """Currencies this deployment can actually charge in, right now.

    Drives the currency toggle on the pricing page: offering INR when no
    Razorpay key is set would send people to a 503.
    """
    ready = []
    for currency, name in CURRENCY_GATEWAY.items():
        try:
            if gateway(name).available():
                ready.append(currency)
        except GatewayError:
            continue
    return sorted(ready)
