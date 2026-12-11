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
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import billing_store, entitlements, payments, plans
from .auth import current_owner
from .entitlements import PlanContext, plan_context
from .payments import upi_manual, upi_settings
from . import site_settings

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


def _not_self_serve(plan) -> str:
    """Why this plan cannot be bought here, and who to ask instead.

    The address used to be `sales@whichcloud.com`, written into two
    refusals a buyer reads at the moment they are trying to pay. That
    domain is registered to somebody else and its mail is live, so the one
    person most likely to act on the message was sent to a stranger. The
    operator's published address is used when there is one; when there is
    not, the refusal says so rather than inventing a mailbox.
    """
    if plan.id == "free":
        return f"{plan.name} is not self-serve. It is the free tier -- nothing to buy."
    where = site_settings.contact_email()
    who = (
        f"Contact {where}"
        if where
        else "Contact whoever runs this deployment; no address is published here yet"
    )
    return f"{plan.name} is not self-serve. {who} -- a card cannot buy an SLA."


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
        # The rail that works when `currencies` is empty: a UPI transfer
        # an operator confirms by hand. Published separately from
        # `currencies` because it is NOT a gateway -- it cannot renew, and
        # the plan arrives when a person approves it rather than when a
        # signature verifies. `/pricing` needs both facts to decide
        # whether a paid tier's button can do anything at all.
        "manual_upi": {
            "available": upi_settings.available(),
            "currency": "inr",
            "review_hours": upi_settings.review_hours(),
            "renews": False,
        },
        # Public on purpose: it is a business contact address, and the
        # pricing page is where it is needed. Empty is normal and means
        # the page must show no address rather than invent one -- the
        # pricing page used to carry `sales@whichcloud.com`, a domain
        # belonging to somebody else, which quietly delivered Enterprise
        # enquiries to a stranger.
        "contact_email": site_settings.contact_email(),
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
        # A UPI transfer of theirs that is waiting on review, or was
        # rejected. Somebody who has sent money needs to see that this
        # service knows about it; somebody refused needs to see why,
        # rather than finding their plan unchanged and no explanation.
        "pending_payment": _pending_payment_view(ctx.user_id),
        # Lets the account page offer the review queue to whoever can
        # actually use it, without a second round trip to find out.
        "is_operator": entitlements.is_operator(ctx.user_id),
    }


def _pending_payment_view(user_id: str) -> dict | None:
    """The person's latest manual payment, if it still means anything.

    An approved one is deliberately dropped: the plan it bought is
    already what `plan_id` above reports, and repeating it as a pending
    item would read like a second charge.
    """
    row = billing_store.latest_manual_payment(user_id)
    if not row:
        return None
    status = str(row.get("status") or "")
    if status not in (upi_manual.AWAITING_PAYMENT, upi_manual.AWAITING_REVIEW,
                      upi_manual.REJECTED):
        return None
    plan = plans.get_plan(str(row.get("plan_id") or ""))
    return {
        "reference": str(row.get("reference") or ""),
        "status": status,
        "plan_id": plan.id,
        "plan_name": plan.name,
        "amount_minor": int(row.get("amount_minor") or 0),
        "currency": str(row.get("currency") or "inr"),
        "annual": bool(row.get("annual")),
        "review_hours": upi_settings.review_hours(),
        "decided_note": str(row.get("decided_note") or ""),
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
        raise HTTPException(400, _not_self_serve(plan))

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


# ------------------------------------------------- UPI, verified by hand
#
# The rail that exists when no gateway is configured. Read
# `payments/upi_manual.py` before changing anything here; the one
# invariant is that the only route below which writes a subscription is
# the operator's approve, and it is gated on `entitlements.is_operator`.
#
# What a payer can do: ask for a payee and an amount, then say they have
# sent it. Neither grants anything. What an operator can do: see the
# queue, and -- having looked at their own bank or UPI app -- approve or
# reject. The approval is this rail's equivalent of a signed webhook,
# with a person where the signature would be.


class UpiOrderIn(BaseModel):
    plan_id: str = Field(..., description="A plan id from /billing/plans")
    annual: bool = False


class UpiSubmitIn(BaseModel):
    payer_ref: str = Field(
        ...,
        description="The UTR or transaction id the payer's UPI app shows",
    )


class UpiDecisionIn(BaseModel):
    decision: str = Field(..., description="approve or reject")
    note: str = Field("", max_length=400)


def _require_operator(user_id: str) -> str:
    if not entitlements.is_operator(user_id):
        raise HTTPException(
            403,
            "Only a configured operator can review payments. Set "
            "WHICHCLOUD_UNLIMITED_OWNERS to your own Clerk user id.",
        )
    return user_id


def _upi_view(row: dict, *, payee: upi_manual.UpiPayee | None = None) -> dict:
    """One payment request as the browser sees it.

    `payee` is passed only for the payer's own view of an unpaid
    request -- the VPA and the `upi://` URI are where money goes, so they
    are served to the one signed-in person who is about to send it and
    are left out of the operator's queue listing, which does not need
    them.
    """
    plan = plans.get_plan(str(row.get("plan_id") or ""))
    annual = bool(row.get("annual"))
    amount = int(row.get("amount_minor") or 0)
    view = {
        "reference": str(row.get("reference") or ""),
        "plan_id": plan.id,
        "plan_name": plan.name,
        "annual": annual,
        "currency": str(row.get("currency") or "inr"),
        "amount_minor": amount,
        "status": str(row.get("status") or ""),
        "payer_ref": str(row.get("payer_ref") or ""),
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
        "decided_note": str(row.get("decided_note") or ""),
        "period_days": upi_manual.period_days(annual),
        "review_hours": upi_settings.review_hours(),
        # Repeated in every response because it is the thing most likely
        # to be forgotten by whoever reads this payload next.
        "granted": False,
    }
    if payee is not None:
        view["payee_name"] = payee.name
        view["vpa"] = payee.vpa
        view["upi_uri"] = upi_manual.payment_uri(
            amount, view["reference"], payee_info=payee
        )
    return view


@router.post("/upi/order")
def start_upi_order(
    body: UpiOrderIn,
    ctx: PlanContext = Depends(plan_context),
) -> dict:
    """Ask where to send a UPI transfer for a plan.

    The amount comes from `plans.py`, exactly as it does for a card
    checkout -- there is no amount field in the request for the same
    reason there is none in `CheckoutIn`.
    """
    try:
        payee = upi_settings.payee()
    except upi_manual.UpiUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc

    plan = plans.get_plan(body.plan_id)
    if plan.id != body.plan_id.strip().lower():
        raise HTTPException(400, f"no plan named {body.plan_id!r}")
    if not plan.checkout_allowed:
        raise HTTPException(400, _not_self_serve(plan))

    amount = plan.price_minor("inr", annual=body.annual)
    if amount <= 0:
        raise HTTPException(400, f"{plan.name} has no price in INR")

    existing = billing_store.find_open_manual_payment(
        ctx.user_id, plan.id, body.annual, amount
    )
    if existing:
        # Pressing Upgrade twice, or reloading, returns the same
        # reference rather than filling the operator's queue with
        # duplicates of one customer. The payee is attached only while
        # the transfer is still to be made -- the same rule `read_upi_order`
        # follows, so the two routes cannot disagree about when "where to
        # send money" is still a useful thing to say.
        return _upi_view(
            existing,
            payee=payee
            if str(existing.get("status")) == upi_manual.AWAITING_PAYMENT
            else None,
        )

    row = None
    for _ in range(5):
        reference = upi_manual.new_reference()
        if billing_store.get_manual_payment(reference):
            continue  # 40 bits of randomness; this does not happen twice
        row = billing_store.create_manual_payment(
            reference=reference,
            user_id=ctx.user_id,
            plan_id=plan.id,
            amount_minor=amount,
            annual=body.annual,
        )
        if row:
            break
    if not row:
        raise HTTPException(500, "could not record the payment request")
    return _upi_view(row, payee=payee)


def _owned_or_404(reference: str, user_id: str) -> dict:
    """A request, if it is this caller's.

    404 rather than 403 for someone else's reference: a 403 would confirm
    that the reference exists, and references are short enough to guess
    at if guessing told you anything.
    """
    if not upi_manual.valid_reference(reference):
        raise HTTPException(404, "no such payment reference")
    row = billing_store.get_manual_payment(reference)
    if not row or str(row.get("user_id") or "") != user_id:
        raise HTTPException(404, "no such payment reference")
    return row


@router.get("/upi/order/{reference}")
def read_upi_order(
    reference: str,
    ctx: PlanContext = Depends(plan_context),
) -> dict:
    row = _owned_or_404(reference, ctx.user_id)
    payee = None
    if str(row.get("status")) == upi_manual.AWAITING_PAYMENT:
        try:
            payee = upi_settings.payee()
        except upi_manual.UpiUnavailable:
            # The rail was switched off between creating this request and
            # opening it. The request is still real and still visible;
            # there is just nowhere to send money, and the page says so
            # rather than rendering a QR code for a blank VPA.
            payee = None
    return _upi_view(row, payee=payee)


@router.post("/upi/order/{reference}/submitted")
def submit_upi_order(
    reference: str,
    body: UpiSubmitIn,
    ctx: PlanContext = Depends(plan_context),
) -> dict:
    """The payer says they have sent it. THIS GRANTS NOTHING.

    It moves the request into the operator's review queue and returns
    `granted: false`, which is the whole of what a payer's word is worth
    on a rail with no signature.
    """
    row = _owned_or_404(reference, ctx.user_id)
    status = str(row.get("status") or "")
    if status != upi_manual.AWAITING_PAYMENT:
        # Already submitted or already decided: report the current state
        # rather than erroring, so a double-tap on a phone is a no-op.
        return _upi_view(row)

    try:
        payer_ref = upi_manual.clean_payer_ref(body.payer_ref)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if not billing_store.claim_manual_payment(reference, payer_ref):
        return _upi_view(billing_store.get_manual_payment(reference) or row)

    updated = billing_store.get_manual_payment(reference) or row
    return _upi_view(updated)


@router.get("/upi/review")
def upi_review_queue(owner: str = Depends(current_owner)) -> dict:
    """Everything waiting on the operator. Operator only."""
    _require_operator(owner)
    rows = billing_store.list_manual_payments(
        (upi_manual.AWAITING_REVIEW, upi_manual.AWAITING_PAYMENT)
    )
    return {
        "payments": [_upi_view(r) for r in rows],
        "awaiting_review": sum(
            1 for r in rows if str(r.get("status")) == upi_manual.AWAITING_REVIEW
        ),
        "payee_configured": upi_settings.available(),
        "unavailable_reason": upi_settings.unavailable_reason(),
    }


@router.post("/upi/review/{reference}")
def decide_upi_payment(
    reference: str,
    body: UpiDecisionIn,
    owner: str = Depends(current_owner),
) -> dict:
    """Confirm or refuse a transfer. Operator only.

    This is the only route in this file that grants a plan, and it exists
    because somebody looked at a bank statement. The period is extended
    from the later of now and any period already paid for, so approving a
    renewal does not throw away days the customer still has.
    """
    _require_operator(owner)
    decision = body.decision.strip().lower()
    if decision not in {"approve", "reject"}:
        raise HTTPException(400, "decision must be 'approve' or 'reject'")

    if not upi_manual.valid_reference(reference):
        raise HTTPException(404, "no such payment reference")
    row = billing_store.get_manual_payment(reference)
    if not row:
        raise HTTPException(404, "no such payment reference")
    if str(row.get("status")) not in upi_manual.OPEN_STATUSES:
        raise HTTPException(
            409,
            f"{reference} was already {row.get('status')}; "
            "nothing further to decide",
        )

    status = upi_manual.APPROVED if decision == "approve" else upi_manual.REJECTED
    if not billing_store.decide_manual_payment(
        reference, status=status, decided_by=owner, note=body.note
    ):
        # Another operator (or another tab) decided it in between.
        raise HTTPException(409, f"{reference} was decided by someone else")

    if decision == "reject":
        return {
            "reference": reference,
            "status": status,
            "granted": False,
            "plan_id": "",
        }

    user_id = str(row.get("user_id") or "")
    plan = plans.get_plan(str(row.get("plan_id") or ""))
    days = upi_manual.period_days(bool(row.get("annual")))
    current = billing_store.get_subscription(user_id) or {}
    start = max(int(time.time()), int(current.get("period_end") or 0))
    period_end = start + days * 86_400

    billing_store.upsert_subscription(
        user_id=user_id,
        plan_id=plan.id,
        gateway="upi",
        gateway_customer_id="",
        # Empty on purpose: there is no subscription object at any
        # gateway to cancel, which is what makes `/billing/me` report
        # `cancellable: false` for this rail. A manual period simply ends.
        gateway_subscription_id="",
        status="active",
        period_end=period_end,
    )
    return {
        "reference": reference,
        "status": status,
        "granted": True,
        "plan_id": plan.id,
        "user_id": user_id,
        "period_end": period_end,
    }


# ------------------------------------------------- the payout address
#
# Switching the UPI rail on used to require a hosting dashboard and a
# redeploy, which is why it stayed off. These two routes let the operator
# set their own payout address from their own settings page.
#
# Both are gated on `_require_operator`, the same gate as the review
# queue, because this is where money goes: whoever can change this
# address can redirect every future payment. The GET is gated too -- not
# because the address is secret (every payer is shown it) but because the
# rest of the payload is operator diagnostics.


class UpiPayeeIn(BaseModel):
    vpa: str = Field("", max_length=120, description="The operator's own UPI address")
    payee_name: str = Field(
        "",
        max_length=80,
        description="The name the payer's UPI app will show as the payee",
    )
    review_hours: int = Field(
        upi_manual.DEFAULT_REVIEW_HOURS,
        description="Hours to promise payers for a manual check",
    )
    clear: bool = Field(
        False,
        description="Forget the saved address and fall back to the environment",
    )


@router.get("/upi/settings")
def get_upi_settings(owner: str = Depends(current_owner)) -> dict:
    """How this deployment is configured to take UPI. Operator only."""
    _require_operator(owner)
    return {
        **upi_settings.status(),
        "vpa_env": upi_manual.VPA_ENV,
        "payee_env": upi_manual.PAYEE_ENV,
    }


@router.post("/upi/settings")
def set_upi_settings(
    body: UpiPayeeIn,
    owner: str = Depends(current_owner),
) -> dict:
    """Save or clear the payout address. Operator only.

    A rejected address changes nothing: `upi_settings.save` validates
    before it writes, and reads back after, so this either returns a
    configuration that works or a 400 explaining what is wrong with the
    one submitted.
    """
    _require_operator(owner)
    if body.clear:
        upi_settings.clear(set_by=owner)
        return {**upi_settings.status(), "cleared": True}
    try:
        upi_settings.save(
            vpa=body.vpa,
            name=body.payee_name,
            hours=body.review_hours,
            set_by=owner,
        )
    except upi_manual.UpiUnavailable as exc:
        raise HTTPException(400, str(exc)) from exc
    return {**upi_settings.status(), "cleared": False}



# -------------------------------------------------- the public contact
#
# Operator-set for the same reason the payout address is: it belongs to
# whoever runs this deployment, not to the environment it runs in. The
# GET is operator-gated because it carries diagnostics; the address
# itself is published to everybody through `/billing/plans`, which is
# the point of it.


class ContactIn(BaseModel):
    contact_email: str = Field("", max_length=160)
    clear: bool = Field(False, description="Show no contact address at all")


@router.get("/site")
def get_site_settings(owner: str = Depends(current_owner)) -> dict:
    """Public-facing site details this operator can change."""
    _require_operator(owner)
    meta = {}
    try:
        meta = billing_store.setting_meta(site_settings.KEY_CONTACT)
    except Exception:
        meta = {}
    return {
        "contact_email": site_settings.contact_email(),
        "set_by": str(meta.get("set_by", "") or ""),
        "updated_at": str(meta.get("updated_at", "") or ""),
    }


@router.post("/site")
def set_site_settings(body: ContactIn, owner: str = Depends(current_owner)) -> dict:
    """Set or clear the published contact address. Operator only."""
    _require_operator(owner)
    if body.clear:
        site_settings.clear_contact_email(set_by=owner)
        return {"contact_email": "", "cleared": True}
    try:
        saved = site_settings.save_contact_email(body.contact_email, set_by=owner)
    except site_settings.InvalidContact as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"contact_email": saved, "cleared": False}
