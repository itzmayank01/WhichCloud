"""Razorpay, over its REST API. Charges the INR prices.

Razorpay's subscription flow needs one thing Stripe's does not: a Plan
object must exist on their side before a Subscription can reference it.
There is no `price_data` equivalent. So `_ensure_plan` creates it on
first use and caches the id in the billing store, keyed by
(our plan id, currency, interval, amount) -- the amount is in the key on
purpose, so changing a price in `plans.py` creates a new Razorpay plan
rather than silently continuing to charge the old one.

The person is sent to Razorpay's hosted page (`short_url`), which handles
UPI, netbanking, cards and wallets without this app embedding
Checkout.js or ever touching card details.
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
)

API = "https://api.razorpay.com/v1"

#: Razorpay's events, mapped to the four we act on.
#:
#: `subscription.charged` is the renewal, and it is the one that matters
#: most: Razorpay sends it on every successful cycle, so it both extends
#: the period and re-grants the plan after a `halted` recovers.
_EVENTS: dict[str, str] = {
    "subscription.activated": "subscription_active",
    "subscription.charged": "subscription_active",
    "subscription.authenticated": "ignored",  # mandate approved, no money yet
    "subscription.pending": "payment_failed",
    "subscription.halted": "payment_failed",
    "subscription.cancelled": "subscription_canceled",
    "subscription.completed": "subscription_canceled",
    "subscription.paused": "subscription_canceled",
    "payment.failed": "payment_failed",
}

#: Razorpay counts cycles rather than running until cancelled. 120 months
#: is ten years -- effectively indefinite, and their API requires a number.
_TOTAL_CYCLES = {"monthly": 120, "yearly": 10}


class RazorpayGateway:
    name = "razorpay"

    def __init__(self) -> None:
        self._key_id = env("RAZORPAY_KEY_ID")
        self._key_secret = env("RAZORPAY_KEY_SECRET")
        self._webhook_secret = env("RAZORPAY_WEBHOOK_SECRET")

    # ------------------------------------------------------------ readiness

    def available(self) -> bool:
        """All three secrets. Same reasoning as Stripe: taking money
        without being able to verify the webhook grants nothing."""
        return bool(self._key_id and self._key_secret and self._webhook_secret)

    def _auth(self) -> tuple[str, str]:
        if not (self._key_id and self._key_secret):
            raise GatewayUnavailable(
                "Razorpay is not configured: set RAZORPAY_KEY_ID and "
                "RAZORPAY_KEY_SECRET"
            )
        if not self._webhook_secret:
            raise GatewayUnavailable(
                "Razorpay is half-configured: keys are set but "
                "RAZORPAY_WEBHOOK_SECRET is not, so a successful payment "
                "could never grant the plan. Refusing to take money."
            )
        return (self._key_id, self._key_secret)

    # --------------------------------------------------------- plan plumbing

    def _ensure_plan(self, req: CheckoutRequest, period: str) -> str:
        """The Razorpay plan id for this price, creating it if needed."""
        from .. import billing_store

        cache_key = f"razorpay:plan:{req.plan_id}:{req.currency}:{period}:{req.amount_minor}"
        cached = billing_store.get_gateway_ref(cache_key)
        if cached:
            return cached

        auth = self._auth()
        payload = {
            "period": period,
            "interval": 1,
            "item": {
                "name": f"WhichCloud {req.plan_name}",
                "amount": req.amount_minor,
                "currency": req.currency.upper(),
            },
            "notes": {"whichcloud_plan": req.plan_id},
        }
        try:
            resp = httpx.post(
                f"{API}/plans", json=payload, auth=auth, timeout=20.0
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"could not reach Razorpay: {exc}") from exc
        if resp.status_code >= 400:
            raise GatewayError(f"Razorpay refused the plan: {_message(resp)}")

        plan_id = str(resp.json().get("id") or "")
        if not plan_id:
            raise GatewayError("Razorpay created a plan with no id")
        billing_store.put_gateway_ref(cache_key, plan_id)
        return plan_id

    # ------------------------------------------------------------- checkout

    def create_checkout(self, req: CheckoutRequest) -> CheckoutSession:
        auth = self._auth()
        period = "yearly" if req.annual else "monthly"
        plan_id = self._ensure_plan(req, period)

        payload = {
            "plan_id": plan_id,
            "total_count": _TOTAL_CYCLES[period],
            "customer_notify": 1,
            # How the webhook finds the person. Razorpay echoes `notes`
            # on every subscription event, which is the only durable place
            # to put our own identifier.
            "notes": {"user_id": req.user_id, "plan_id": req.plan_id},
        }
        if req.email:
            payload["notify_info"] = {"notify_email": req.email}

        try:
            resp = httpx.post(
                f"{API}/subscriptions", json=payload, auth=auth, timeout=20.0
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"could not reach Razorpay: {exc}") from exc
        if resp.status_code >= 400:
            raise GatewayError(f"Razorpay refused the subscription: {_message(resp)}")

        body = resp.json()
        url = body.get("short_url") or ""
        if not url:
            raise GatewayError("Razorpay returned a subscription with no short_url")
        return CheckoutSession(
            url=url, gateway=self.name, reference=str(body.get("id") or ""),
            plan_id=req.plan_id,
        )

    # -------------------------------------------------------------- webhook

    def parse_webhook(
        self, body: bytes, headers: dict[str, str]
    ) -> NormalizedEvent:
        if not self._webhook_secret:
            raise GatewayUnavailable(
                "refusing a Razorpay webhook: RAZORPAY_WEBHOOK_SECRET is "
                "unset, so its signature cannot be checked"
            )

        provided = _header(headers, "x-razorpay-signature")
        if not provided:
            raise SignatureInvalid("no X-Razorpay-Signature header")

        # Razorpay signs the raw body with no timestamp, so unlike Stripe
        # there is nothing to bound replay with here. The event-id ledger
        # in billing_store is what makes a replayed webhook a no-op.
        expected = signed_digest(self._webhook_secret, body)
        if not constant_time_equal(expected, provided):
            raise SignatureInvalid("Razorpay signature mismatch")

        return self._normalize(json.loads(body.decode("utf-8")))

    def _normalize(self, payload: dict) -> NormalizedEvent:
        raw_type = str(payload.get("event", ""))
        entities = payload.get("payload") or {}
        sub = ((entities.get("subscription") or {}).get("entity")) or {}
        pay = ((entities.get("payment") or {}).get("entity")) or {}
        notes = sub.get("notes") or pay.get("notes") or {}

        return NormalizedEvent(
            # Razorpay has no top-level event id, so build a stable one:
            # the same delivery retried gives the same string, while a
            # genuine renewal differs by `current_end`.
            event_id=(
                f"rzp_{raw_type}_{sub.get('id') or pay.get('id') or ''}"
                f"_{sub.get('current_end') or payload.get('created_at') or ''}"
            ),
            type=_EVENTS.get(raw_type, "ignored"),  # type: ignore[arg-type]
            gateway=self.name,
            user_id=str(notes.get("user_id", "")),
            plan_id=str(notes.get("plan_id", "")),
            gateway_customer_id=str(sub.get("customer_id") or ""),
            gateway_subscription_id=str(sub.get("id") or ""),
            period_end=int(sub.get("current_end") or 0),
            status=str(sub.get("status") or pay.get("status") or ""),
            raw_type=raw_type,
        )

    # ---------------------------------------------------------------- cancel

    def cancel(self, gateway_subscription_id: str) -> None:
        """Cancel at cycle end, so a paid month is not taken back."""
        auth = self._auth()
        try:
            resp = httpx.post(
                f"{API}/subscriptions/{gateway_subscription_id}/cancel",
                json={"cancel_at_cycle_end": 1},
                auth=auth,
                timeout=20.0,
            )
        except httpx.HTTPError as exc:
            raise GatewayError(f"could not reach Razorpay: {exc}") from exc
        if resp.status_code >= 400:
            raise GatewayError(f"Razorpay refused the cancellation: {_message(resp)}")


def _header(headers: dict[str, str], name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return ""


def _message(resp: httpx.Response) -> str:
    try:
        return str((resp.json().get("error") or {}).get("description") or resp.status_code)
    except (ValueError, AttributeError):
        return str(resp.status_code)
