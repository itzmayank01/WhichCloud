"""Stripe, over its REST API. Charges the USD prices.

Two calls' worth of surface: create a Checkout Session, and verify the
webhook that says it completed. No `stripe` SDK -- see the package
docstring for why a new dependency is the thing most likely to break
this build.

PRICES ARE SENT INLINE, NOT LOOKED UP.
Checkout normally references a Price object created in the Stripe
dashboard. This uses `price_data` instead, so the amount comes from
`plans.py` on every call. That means billing works the moment a secret
key is set -- no dashboard setup, nothing to keep in sync, and no way for
a stale dashboard Price to charge a number the app does not show.
"""

from __future__ import annotations

import json

import httpx

from . import (
    CheckoutRequest,
    CheckoutSession,
    GatewayError,
    GatewayUnavailable,
    NormalizedEvent,
    SignatureInvalid,
    constant_time_equal,
    env,
    signed_digest,
    within_tolerance,
)

API = "https://api.stripe.com/v1"

#: Stripe's own events, mapped to the four we act on. Anything absent is
#: `ignored` -- Stripe sends dozens of event types and an unrecognised one
#: must be a 200 with no action, not a 500 that makes Stripe retry it for
#: three days.
_EVENTS: dict[str, str] = {
    "checkout.session.completed": "subscription_active",
    "customer.subscription.created": "subscription_active",
    "customer.subscription.updated": "subscription_active",
    "invoice.paid": "subscription_active",
    "customer.subscription.deleted": "subscription_canceled",
    "invoice.payment_failed": "payment_failed",
}

#: Subscription statuses that are NOT entitlement-bearing even though they
#: arrive on an "updated" event. `past_due` still has access in Stripe's
#: model until it becomes `unpaid`/`canceled`; `incomplete` never had it.
_DEAD_STATUSES = {"canceled", "unpaid", "incomplete_expired"}


class StripeGateway:
    name = "stripe"

    def __init__(self) -> None:
        self._secret = env("STRIPE_SECRET_KEY", "STRIPE_API_KEY")
        self._webhook_secret = env("STRIPE_WEBHOOK_SECRET")

    # ------------------------------------------------------------ readiness

    def available(self) -> bool:
        """Both secrets, not just one.

        A deployment with a secret key but no webhook secret can take
        money and never grant the plan, which is the worst of the three
        possible half-configurations -- so it reports unavailable.
        """
        return bool(self._secret and self._webhook_secret)

    def _require(self) -> str:
        if not self._secret:
            raise GatewayUnavailable(
                "Stripe is not configured: set STRIPE_SECRET_KEY"
            )
        if not self._webhook_secret:
            raise GatewayUnavailable(
                "Stripe is half-configured: STRIPE_SECRET_KEY is set but "
                "STRIPE_WEBHOOK_SECRET is not, so a completed payment "
                "could never grant the plan. Refusing to take money."
            )
        return self._secret

    # ------------------------------------------------------------- checkout

    def create_checkout(self, req: CheckoutRequest) -> CheckoutSession:
        secret = self._require()
        interval = "year" if req.annual else "month"

        form: list[tuple[str, str]] = [
            ("mode", "subscription"),
            ("success_url", req.success_url),
            ("cancel_url", req.cancel_url),
            # How the webhook finds the person. Clerk's user id, carried
            # by Stripe and echoed back on the session -- so identity
            # never has to be inferred from an email, which people change.
            ("client_reference_id", req.user_id),
            ("metadata[user_id]", req.user_id),
            ("metadata[plan_id]", req.plan_id),
            # Repeated on the subscription itself: `customer.subscription.*`
            # events carry the subscription's metadata, not the session's,
            # so without this a renewal arrives with no idea who it is for.
            ("subscription_data[metadata][user_id]", req.user_id),
            ("subscription_data[metadata][plan_id]", req.plan_id),
            ("line_items[0][quantity]", "1"),
            ("line_items[0][price_data][currency]", req.currency),
            ("line_items[0][price_data][unit_amount]", str(req.amount_minor)),
            ("line_items[0][price_data][recurring][interval]", interval),
            ("line_items[0][price_data][product_data][name]",
             f"WhichCloud {req.plan_name}"),
        ]
        if req.email:
            form.append(("customer_email", req.email))

        try:
            resp = httpx.post(
                f"{API}/checkout/sessions",
                data=form,
                headers={
                    "Authorization": f"Bearer {secret}",
                    # Retrying a checkout creation must not create two
                    # subscriptions. Keyed on the person and what they are
                    # buying, so a double-clicked button reuses the session.
                    "Idempotency-Key": f"co_{req.user_id}_{req.plan_id}_{interval}",
                },
                timeout=20.0,
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"could not reach Stripe: {exc}") from exc

        if resp.status_code >= 400:
            raise GatewayError(f"Stripe refused the checkout: {_message(resp)}")

        body = resp.json()
        url = body.get("url") or ""
        if not url:
            raise GatewayError("Stripe returned a session with no checkout URL")
        return CheckoutSession(
            url=url, gateway=self.name, reference=body.get("id", ""),
            plan_id=req.plan_id,
        )

    # -------------------------------------------------------------- webhook

    def parse_webhook(
        self, body: bytes, headers: dict[str, str]
    ) -> NormalizedEvent:
        if not self._webhook_secret:
            # Not "accept it anyway". An unverifiable webhook is an
            # attacker-controlled grant of a paid plan.
            raise GatewayUnavailable(
                "refusing a Stripe webhook: STRIPE_WEBHOOK_SECRET is unset, "
                "so its signature cannot be checked"
            )

        header = _header(headers, "stripe-signature")
        if not header:
            raise SignatureInvalid("no Stripe-Signature header")

        parts = dict(
            piece.split("=", 1)
            for piece in header.split(",")
            if "=" in piece
        )
        timestamp, provided = parts.get("t", ""), parts.get("v1", "")
        if not timestamp or not provided:
            raise SignatureInvalid("malformed Stripe-Signature header")

        try:
            issued = int(timestamp)
        except ValueError:
            raise SignatureInvalid("non-numeric timestamp in signature") from None
        if not within_tolerance(issued):
            # A signature stays valid forever; the timestamp is what stops
            # a captured webhook being replayed next month.
            raise SignatureInvalid("Stripe signature timestamp outside tolerance")

        expected = signed_digest(
            self._webhook_secret, timestamp.encode("utf-8") + b"." + body
        )
        if not constant_time_equal(expected, provided):
            raise SignatureInvalid("Stripe signature mismatch")

        return self._normalize(json.loads(body.decode("utf-8")))

    def _normalize(self, payload: dict) -> NormalizedEvent:
        raw_type = str(payload.get("type", ""))
        obj = (payload.get("data") or {}).get("object") or {}
        meta = obj.get("metadata") or {}
        event_id = str(payload.get("id", ""))
        mapped = _EVENTS.get(raw_type, "ignored")

        status = str(obj.get("status", ""))
        # An "updated" event also carries cancellations and failed first
        # payments. Trust the status over the event name.
        if mapped == "subscription_active" and status in _DEAD_STATUSES:
            mapped = "subscription_canceled"

        user_id = str(
            meta.get("user_id")
            or obj.get("client_reference_id")
            or ""
        )
        subscription_id = str(
            obj.get("subscription")
            if isinstance(obj.get("subscription"), str)
            else obj.get("id", "")
        )
        return NormalizedEvent(
            event_id=event_id,
            type=mapped,  # type: ignore[arg-type]
            gateway=self.name,
            user_id=user_id,
            plan_id=str(meta.get("plan_id", "")),
            gateway_customer_id=str(obj.get("customer") or ""),
            gateway_subscription_id=subscription_id,
            period_end=int(obj.get("current_period_end") or 0),
            status=status,
            raw_type=raw_type,
        )

    # ---------------------------------------------------------------- cancel

    def cancel(self, gateway_subscription_id: str) -> None:
        """Cancel at period end, not immediately.

        Someone who paid through the month keeps the month. The
        entitlement drops when the `customer.subscription.deleted` webhook
        arrives at the period boundary.
        """
        secret = self._require()
        try:
            resp = httpx.post(
                f"{API}/subscriptions/{gateway_subscription_id}",
                data={"cancel_at_period_end": "true"},
                headers={"Authorization": f"Bearer {secret}"},
                timeout=20.0,
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"could not reach Stripe: {exc}") from exc
        if resp.status_code >= 400:
            raise GatewayError(f"Stripe refused the cancellation: {_message(resp)}")


def _header(headers: dict[str, str], name: str) -> str:
    """Case-insensitive header read. ASGI lowercases; tests may not."""
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return ""


def _message(resp: httpx.Response) -> str:
    """Stripe's error message, without leaking the request body back.

    Only the gateway's own `message` field, never the whole response:
    the response can echo request parameters, and those are kept out of
    logs and out of anything a caller sees.
    """
    try:
        return str((resp.json().get("error") or {}).get("message") or resp.status_code)
    except (ValueError, AttributeError):
        return str(resp.status_code)
