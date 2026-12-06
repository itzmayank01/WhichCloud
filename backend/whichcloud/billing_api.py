"""Billing routes: the catalog, a checkout, two webhooks, a cancellation.

Mounted on the main app by `api.py`. Kept in its own module because the
webhook handlers have a security contract that should be readable in one
screen rather than found among three thousand lines of planner routes.

THE WEBHOOK CONTRACT, in order, because the order is the security:

1. Read the RAW body. Not a parsed model -- FastAPI would re-serialize it
   and the signature covers the exact bytes the gateway sent, so a
   round-trip through `json.loads`/`json.dumps` breaks verification (and
   worse, breaks it only for payloads with unusual key order or unicode,
   which is the kind of bug that passes every test and fails in
   production).
2. Verify the signature. Before parsing, before looking anything up.
3. Claim the event id. Atomic; a replay stops here.
4. Only then change a plan.

Every handler returns 200 for anything it chooses not to act on. A 500 on
an event type we do not care about makes both gateways retry it for days
and eventually disable the endpoint.
"""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import billing_store, entitlements, payments, plans
from .auth import current_owner
from .entitlements import PlanContext, plan_context

router = APIRouter(prefix="/billing", tags=["billing"])

#: Where the gateway sends the browser back to. The app's own origin, not
#: anything from the request -- an attacker-supplied `success_url` would
#: turn our checkout into an open redirect.
def _app_origin() -> str:
    return (
        os.getenv("WHICHCLOUD_APP_URL")
        or os.getenv("NEXT_PUBLIC_APP_URL")
        or "http://localhost:3000"
    ).rstrip("/")


# ------------------------------------------------------------------ catalog


@router.get("/plans")
def list_plans() -> dict:
    """The catalog. Public: prices are not a secret, and the pricing page
    renders before anybody signs in.

    Served from `plans.py` so the page cannot drift from what is
    enforced -- which it did, for every tier, until this existed.
    """
    return {
        "plans": [
            {
                "id": p.id,
                "name": p.name,
                "badge": p.badge,
                "tagline": p.tagline,
                "checkout_allowed": p.checkout_allowed,
                "price": {
                    "usd": {
                        "monthly_cents": p.price_usd_cents,
                        "annual_cents_per_month": p.annual_usd_cents_per_month,
                    },
                    "inr": {
                        "monthly_paise": p.price_inr_paise,
                        "annual_paise_per_month": p.annual_inr_paise_per_month,
                    },
                },
                "limits": {
                    "estimates_per_month": plans.describe_limit(
                        p.entitlements.estimates_per_month
                    ),
                    "cloud_accounts": plans.describe_limit(
                        p.entitlements.cloud_accounts
                    ),
                    "saved_projects": plans.describe_limit(
                        p.entitlements.saved_projects
                    ),
                    "bill_audit_mb": p.entitlements.bill_audit_mb,
                    "archetypes": list(p.entitlements.archetypes),
                },
                "features": {
                    "terraform_zip": p.entitlements.terraform_zip,
                    "iac_environments": p.entitlements.iac_environments,
                    "team_workspaces": p.entitlements.team_workspaces,
                    "scheduled_reports": p.entitlements.scheduled_reports,
                    "support": p.entitlements.support,
                },
            }
            for p in plans.all_plans()
        ],
        # Entitlement keys that appear in `features` above but have NO
        # implementation behind them yet. Published rather than kept as a
        # code comment because `/pricing` renders these bullets and needs
        # to label them instead of showing a check mark -- and because the
        # two states ("granted" and "granted but not built") are
        # indistinguishable in the payload otherwise. `features` says what
        # the plan grants; this says which of those grants are promises.
        "not_yet_built": list(plans.Entitlements.NOT_YET_BUILT),
        # Drives the currency toggle. A deployment with no Razorpay keys
        # must not offer INR and then 503 the person who picks it.
        "currencies": payments.available_currencies(),
        "gateways": {
            name: gw.available() for name, gw in payments.gateways().items()
        },
    }


@router.get("/me")
def my_billing(ctx: PlanContext = Depends(plan_context)) -> dict:
    """The signed-in caller's plan, usage, and what it allows."""
    row = billing_store.get_subscription(ctx.user_id) or {}
    return {
        "plan_id": ctx.plan_id,
        "plan_name": ctx.plan.name,
        "status": ctx.status,
        "period_end": ctx.period_end,
        "gateway": str(row.get("gateway") or ""),
        "cancellable": bool(row.get("gateway_subscription_id")),
        "usage": entitlements.usage_summary(ctx),
        "limits": {
            "estimates_per_month": ctx.entitlements.estimates_per_month,
            "cloud_accounts": ctx.entitlements.cloud_accounts,
            "saved_projects": ctx.entitlements.saved_projects,
            "bill_audit_mb": ctx.entitlements.bill_audit_mb,
        },
        "features": {
            "terraform_zip": ctx.entitlements.terraform_zip,
            "iac_environments": ctx.entitlements.iac_environments,
            "team_workspaces": ctx.entitlements.team_workspaces,
            "scheduled_reports": ctx.entitlements.scheduled_reports,
        },
        # So the account page can warn that a restart would lose this.
        "storage_durable": billing_store.durable(),
    }


# ----------------------------------------------------------------- checkout


class CheckoutIn(BaseModel):
    plan_id: str = Field(..., description="A plan id from /billing/plans")
    currency: str = Field("usd", description="usd routes to Stripe, inr to Razorpay")
    annual: bool = False


@router.post("/checkout")
def start_checkout(
    body: CheckoutIn,
    ctx: PlanContext = Depends(plan_context),
) -> dict:
    """Begin a hosted checkout and return where to send the browser.

    The client names a plan; the PRICE comes from `plans.py` here. That
    separation is the whole defence against a tampered request -- there is
    no amount field to tamper with.
    """
    plan = plans.get_plan(body.plan_id)
    if plan.id != body.plan_id.strip().lower():
        raise HTTPException(400, f"no plan named {body.plan_id!r}")
    if not plan.checkout_allowed:
        raise HTTPException(
            400,
            f"{plan.name} is not self-serve. "
            + (
                "It is the free tier -- nothing to buy."
                if plan.id == "free"
                else "Contact sales@whichcloud.com; a card cannot buy an SLA."
            ),
        )

    currency = body.currency.strip().lower()
    try:
        gateway = payments.for_currency(currency)
        if not gateway.available():
            raise payments.GatewayUnavailable(
                f"{gateway.name} is not configured in this deployment"
            )
        amount = plan.price_minor(currency, annual=body.annual)
        if amount <= 0:
            raise HTTPException(400, f"{plan.name} has no price in {currency}")

        origin = _app_origin()
        session = gateway.create_checkout(
            payments.CheckoutRequest(
                user_id=ctx.user_id,
                plan_id=plan.id,
                currency=currency,
                amount_minor=amount,
                plan_name=plan.name,
                annual=body.annual,
                success_url=f"{origin}/dashboard?upgraded={plan.id}",
                cancel_url=f"{origin}/pricing?cancelled=1",
            )
        )
    except payments.GatewayUnavailable as exc:
        # 503, not 500: the deployment is missing a secret, and the
        # message says which. Nothing is wrong with the request.
        raise HTTPException(503, str(exc)) from exc
    except payments.GatewayError as exc:
        raise HTTPException(502, str(exc)) from exc

    return {
        "url": session.url,
        "gateway": session.gateway,
        "reference": session.reference,
        "plan_id": plan.id,
        # The entitlement is NOT granted here. It arrives with the signed
        # webhook; saying so stops the frontend from optimistically
        # unlocking anything on redirect.
        "granted": False,
    }


@router.post("/cancel")
def cancel_subscription(owner: str = Depends(current_owner)) -> dict:
    """Cancel at period end. The plan keeps working until then."""
    row = billing_store.get_subscription(owner)
    subscription_id = str((row or {}).get("gateway_subscription_id") or "")
    if not row or not subscription_id:
        raise HTTPException(404, "no active subscription to cancel")

    name = str(row.get("gateway") or "")
    try:
        gw = payments.gateway(name)
        cancel = getattr(gw, "cancel", None)
        if cancel is None:
            raise payments.GatewayUnavailable(f"{name} cannot cancel from here")
        cancel(subscription_id)
    except payments.GatewayUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except payments.GatewayError as exc:
        raise HTTPException(502, str(exc)) from exc

    # Mark it pending, do NOT downgrade. They paid for this period and the
    # gateway will tell us -- signed -- when it actually ends.
    billing_store.set_status(owner, "cancel_at_period_end")
    return {
        "status": "cancel_at_period_end",
        "access_until": int(row.get("period_end") or 0),
        "detail": "Your plan stays active until the end of the period you paid for.",
    }


# ----------------------------------------------------------------- webhooks


async def _handle(request: Request, gateway_name: str) -> dict:
    """The shared webhook path. See the module docstring for the order."""
    raw = await request.body()  # (1) raw bytes, before any parsing
    gw = payments.gateway(gateway_name)

    try:
        event = gw.parse_webhook(raw, dict(request.headers))  # (2) verify
    except payments.SignatureInvalid as exc:
        # 400, never 500: the delivery is forged or corrupt, and a retry
        # of the same bytes will fail identically. 500 would make the
        # gateway retry it for days.
        raise HTTPException(400, f"signature rejected: {exc}") from exc
    except payments.GatewayUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, f"unparseable webhook body: {exc}") from exc

    if event.type == "ignored":
        return {"received": True, "applied": False, "reason": f"{event.raw_type} not actionable"}

    if not billing_store.claim_event(  # (3) atomic claim
        event.event_id, event.gateway, event.raw_type
    ):
        return {"received": True, "applied": False, "reason": "already applied"}

    if not event.user_id:
        # Signed and genuine, but we cannot tell who it belongs to. 200 so
        # the gateway stops retrying; recorded so it can be investigated
        # rather than vanishing.
        return {
            "received": True,
            "applied": False,
            "reason": "no user_id in gateway metadata",
        }

    if event.type == "subscription_active":  # (4) change the plan
        plan = plans.get_plan(event.plan_id)
        billing_store.upsert_subscription(
            user_id=event.user_id,
            plan_id=plan.id,
            gateway=event.gateway,
            gateway_customer_id=event.gateway_customer_id,
            gateway_subscription_id=event.gateway_subscription_id,
            status="active",
            period_end=event.period_end,
        )
        return {"received": True, "applied": True, "plan_id": plan.id}

    if event.type == "subscription_canceled":
        billing_store.downgrade_to_free(event.user_id)
        return {"received": True, "applied": True, "plan_id": "free"}

    if event.type == "payment_failed":
        # Not a downgrade. Gateways retry a failed charge for days, and
        # `entitlements.GRACE_SECONDS` plus the period_end backstop will
        # drop the plan if the retries never succeed.
        billing_store.set_status(event.user_id, "past_due")
        return {"received": True, "applied": True, "status": "past_due"}

    return {"received": True, "applied": False, "reason": event.type}


@router.post("/webhook/stripe")
async def stripe_webhook(request: Request) -> dict:
    return await _handle(request, "stripe")


@router.post("/webhook/razorpay")
async def razorpay_webhook(request: Request) -> dict:
    return await _handle(request, "razorpay")
