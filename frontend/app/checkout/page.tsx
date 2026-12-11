"use client";

/** Checkout: the last page before the payment gateway.
 *
 *  The price shown here is read from `/billing/plans`, the same catalog the
 *  server charges from, and the request sent on "Pay" carries no amount --
 *  just a plan id, a currency and a cycle. So nothing on this page can make
 *  the charge differ from what it displays.
 *
 *  When no gateway is configured the page still renders in full and the pay
 *  button says why it is inactive, instead of the old behaviour of a dead
 *  "Checkout unavailable" label on the pricing page.
 */

import React, { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Icon } from "@iconify/react";
import { useAuth } from "@clerk/nextjs";
import { ApiError, api, formatMinor } from "@/lib/api";
import type { BillingCatalog, BillingPlan } from "@/lib/api";

type Currency = "usd" | "inr";

const METHODS: Record<Currency, { icon: string; label: string; note: string }[]> = {
  inr: [
    { icon: "heroicons:qr-code", label: "UPI", note: "Scan a QR or pay with any UPI app" },
    { icon: "heroicons:credit-card", label: "Cards", note: "Visa, Mastercard, RuPay" },
    { icon: "heroicons:building-library", label: "Netbanking", note: "All major Indian banks" },
  ],
  usd: [
    { icon: "heroicons:credit-card", label: "Card", note: "Visa, Mastercard, Amex" },
  ],
};

function minorFor(plan: BillingPlan, currency: Currency, annual: boolean): number {
  if (currency === "inr") {
    return annual ? plan.price.inr.annual_paise_per_month : plan.price.inr.monthly_paise;
  }
  return annual ? plan.price.usd.annual_cents_per_month : plan.price.usd.monthly_cents;
}

function CheckoutInner() {
  const params = useSearchParams();
  const router = useRouter();
  const { isSignedIn, isLoaded, getToken } = useAuth();

  const planId = (params.get("plan") ?? "pro").toLowerCase();
  const [annual, setAnnual] = useState(params.get("cycle") !== "monthly");
  const [currency, setCurrency] = useState<Currency>(
    params.get("currency") === "inr" ? "inr" : "usd",
  );
  const [catalog, setCatalog] = useState<BillingCatalog | null>(null);
  const [catalogFailed, setCatalogFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    api
      .billingPlans()
      .then((c) => live && setCatalog(c))
      .catch(() => live && setCatalogFailed(true));
    return () => {
      live = false;
    };
  }, []);

  const plan = catalog?.plans.find((p) => p.id === planId);
  const gatewayReady = (catalog?.currencies ?? []).includes(currency);
  /* The operator's published address, or nothing. This page used to print
     `sales@whichcloud.com`, which is a registered domain with live MX on
     two providers -- every "we'll activate it by hand" enquiry went to a
     stranger's mailbox, and the sender had no way to know. Unset is
     visible; wrong is not. Set it at /account/payments. */
  const contactEmail = catalog?.contact_email ?? "";
  /* The no-merchant rail: a UPI transfer a person confirms. Rupees only, and
     used only when no gateway can take the payment, since a gateway renews
     and unlocks on a signature while this buys a fixed term. */
  const upiOnly =
    !gatewayReady && currency === "inr" && Boolean(catalog?.manual_upi?.available);
  const canPay = gatewayReady || upiOnly;

  const perMonth = plan ? minorFor(plan, currency, annual) : 0;
  const monthlyList = plan ? minorFor(plan, currency, false) : 0;
  const billedNow = annual ? perMonth * 12 : perMonth;
  const savedPerYear = annual ? (monthlyList - perMonth) * 12 : 0;

  const here = useMemo(
    () =>
      `/checkout?plan=${planId}&cycle=${annual ? "annual" : "monthly"}&currency=${currency}`,
    [planId, annual, currency],
  );

  const pay = useCallback(async () => {
    setError("");
    if (!isSignedIn) {
      router.push(`/sign-in?redirect_url=${encodeURIComponent(here)}`);
      return;
    }
    setBusy(true);
    try {
      const token = await getToken();
      if (!token) throw new Error("Your session expired. Please sign in again.");
      if (!gatewayReady) {
        const order = await api.billingUpiOrder({ plan_id: planId, annual }, token);
        router.push(`/checkout/upi/${order.reference}`);
        return;
      }
      const session = await api.billingCheckout(
        { plan_id: planId, currency, annual },
        token,
      );
      /* Nothing is unlocked on return: the plan is granted by the gateway's
         signed webhook, so a closed tab cannot lose a paid upgrade and a
         forged redirect cannot grant one. */
      window.location.assign(session.url);
    } catch (err) {
      setError(
        err instanceof ApiError || err instanceof Error
          ? err.message
          : "Could not start checkout.",
      );
      setBusy(false);
    }
  }, [annual, currency, gatewayReady, getToken, here, isSignedIn, planId, router]);

  if (catalogFailed) {
    return (
      <Shell>
        <p className="rounded-xl border border-line bg-surface p-6 text-[14px] text-ink-2">
          We could not load plan details. The server may be waking up &mdash; try
          again in a few seconds.{" "}
          <button className="text-accent underline" onClick={() => location.reload()}>
            Reload
          </button>
        </p>
      </Shell>
    );
  }

  if (!catalog) {
    return (
      <Shell>
        <div className="h-72 animate-pulse rounded-2xl bg-sunk" aria-label="Loading" />
      </Shell>
    );
  }

  if (!plan || !plan.checkout_allowed) {
    return (
      <Shell>
        <div className="rounded-2xl border border-line bg-surface p-6">
          <h1 className="text-[20px] font-semibold text-ink">
            {plan ? `${plan.name} is not bought online` : "We don't know that plan"}
          </h1>
          <p className="mt-2 text-[14px] text-ink-2">
            {plan?.id === "enterprise"
              ? "Enterprise is a contract with an SLA, so it starts with a conversation."
              : "Pick one of the plans below."}
          </p>
          <div className="mt-4 flex flex-wrap gap-3">
            <Link
              href="/pricing"
              className="rounded-lg bg-accent px-4 py-2 text-[14px] font-semibold text-canvas"
            >
              See plans
            </Link>
            {plan?.id === "enterprise" && contactEmail && (
              <a
                href={`mailto:${contactEmail}`}
                className="rounded-lg border border-line px-4 py-2 text-[14px] font-semibold text-ink"
              >
                Talk to sales
              </a>
            )}
          </div>
        </div>
      </Shell>
    );
  }

  const highlights = [
    `${plan.limits.estimates_per_month} architecture estimates a month`,
    `${plan.limits.cloud_accounts} connected cloud accounts`,
    `${plan.limits.saved_projects} saved projects`,
    plan.features.terraform_zip && "Terraform export (zip)",
    plan.features.iac_environments && "Multiple IaC environments",
    plan.features.team_workspaces && "Team workspaces",
  ].filter(Boolean) as string[];

  return (
    <Shell>
      <div className="grid gap-6 lg:grid-cols-[1fr_380px]">
        <div className="space-y-6">
          {/* 1. Cycle */}
          <Section n={1} title="Billing cycle">
            <div className="grid gap-3 sm:grid-cols-2">
              {([false, true] as const).map((isAnnual) => {
                const m = minorFor(plan, currency, isAnnual);
                const selected = annual === isAnnual;
                return (
                  <button
                    key={String(isAnnual)}
                    type="button"
                    onClick={() => setAnnual(isAnnual)}
                    aria-pressed={selected}
                    className={`rounded-xl border p-4 text-left transition-colors ${
                      selected
                        ? "border-accent bg-accent-wash"
                        : "border-line bg-surface hover:bg-sunk"
                    }`}
                  >
                    <span className="flex items-center justify-between text-[13px] font-semibold text-ink">
                      {isAnnual ? "Yearly" : "Monthly"}
                      {isAnnual && (
                        <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11px] text-emerald-500">
                          Best value
                        </span>
                      )}
                    </span>
                    <span className="mt-1 block text-[22px] font-semibold text-ink">
                      {formatMinor(m, currency)}
                      <span className="text-[13px] font-normal text-ink-3"> /mo</span>
                    </span>
                    <span className="text-[12px] text-ink-3">
                      {isAnnual
                        ? `Billed ${formatMinor(m * 12, currency)} once a year`
                        : "Billed every month"}
                    </span>
                  </button>
                );
              })}
            </div>
          </Section>

          {/* 2. Currency / method */}
          <Section n={2} title="How you'll pay">
            <div
              className="mb-4 inline-flex rounded-lg border border-line bg-surface p-1"
              role="group"
              aria-label="Currency"
            >
              {(["inr", "usd"] as const).map((c) => (
                <button
                  key={c}
                  type="button"
                  onClick={() => setCurrency(c)}
                  aria-pressed={currency === c}
                  className={`rounded-md px-3.5 py-1.5 text-[13.5px] font-semibold transition-colors ${
                    currency === c ? "bg-accent text-canvas" : "text-ink-2 hover:text-ink"
                  }`}
                >
                  {c === "inr" ? "India · ₹ INR" : "International · $ USD"}
                </button>
              ))}
            </div>
            <ul className="grid gap-3 sm:grid-cols-3">
              {METHODS[currency].filter((m) => !upiOnly || m.label === "UPI").map((m) => (
                <li
                  key={m.label}
                  className="flex items-start gap-3 rounded-xl border border-line bg-surface p-3.5"
                >
                  <Icon icon={m.icon} className="mt-0.5 h-5 w-5 shrink-0 text-accent" />
                  <span>
                    <span className="block text-[13.5px] font-semibold text-ink">{m.label}</span>
                    <span className="block text-[12px] text-ink-3">{m.note}</span>
                  </span>
                </li>
              ))}
            </ul>
            <p className="mt-3 text-[12px] text-ink-3">
              {upiOnly
                ? "You pay from your own UPI app. We never see your bank details."
                : <>You choose the method on the secure {currency === "inr" ? "Razorpay" : "Stripe"} page. We never see or store your card, UPI ID or bank details.</>}
            </p>
          </Section>
        </div>

        {/* Summary */}
        <aside className="h-fit rounded-2xl border border-line bg-surface p-5 lg:sticky lg:top-24">
          <p className="text-[12px] font-semibold uppercase tracking-wide text-ink-3">
            Order summary
          </p>
          <h2 className="mt-1 text-[20px] font-semibold text-ink">
            WhichCloud {plan.name}
          </h2>
          <p className="text-[13px] text-ink-2">{plan.tagline}</p>

          <ul className="mt-4 space-y-2">
            {highlights.map((h) => (
              <li key={h} className="flex items-start gap-2 text-[13px] text-ink-2">
                <Icon
                  icon="heroicons:check-20-solid"
                  className="mt-0.5 h-4 w-4 shrink-0 text-emerald-500"
                />
                {h}
              </li>
            ))}
          </ul>

          <dl className="mt-5 space-y-2 border-t border-line pt-4 text-[13.5px]">
            <div className="flex justify-between text-ink-2">
              <dt>{annual ? "Yearly plan" : "Monthly plan"}</dt>
              <dd>{formatMinor(billedNow, currency)}</dd>
            </div>
            {savedPerYear > 0 && (
              <div className="flex justify-between text-emerald-500">
                <dt>You save vs monthly</dt>
                <dd>{formatMinor(savedPerYear, currency)}</dd>
              </div>
            )}
            <div className="flex justify-between border-t border-line pt-3 text-[16px] font-semibold text-ink">
              <dt>Due today</dt>
              <dd>{formatMinor(billedNow, currency)}</dd>
            </div>
          </dl>
          <p className="mt-1 text-[11.5px] text-ink-3">
            {currency === "inr" ? "Taxes (GST) are shown on the Razorpay page if they apply." : "Taxes, if any, are shown on the Stripe page."}
          </p>

          {error && (
            <p
              role="alert"
              className="mt-4 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-[13px] text-red-400"
            >
              {error}
            </p>
          )}

          <button
            type="button"
            onClick={pay}
            disabled={busy || !isLoaded || !canPay}
            className="mt-4 w-full rounded-xl bg-accent py-3 text-[15px] font-semibold text-canvas transition-opacity hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-55"
          >
            {busy
              ? "Opening secure payment…"
              : !canPay
                ? "Payments opening soon"
                : !isSignedIn
                  ? "Sign in to continue"
                  : upiOnly
                    ? `Pay ${formatMinor(billedNow, currency)} by UPI`
                    : `Pay ${formatMinor(billedNow, currency)} securely`}
          </button>

          {upiOnly && (
            <p className="mt-3 rounded-lg bg-sunk px-3 py-2 text-[12.5px] text-ink-2">
              You&apos;ll get a UPI QR code and the exact amount. A person confirms
              the transfer within {catalog?.manual_upi?.review_hours ?? 24} hours,
              then your plan starts. It covers {annual ? "one year" : "one month"} and
              does not auto-renew.
            </p>
          )}

          {!canPay && (
            <p className="mt-3 rounded-lg bg-sunk px-3 py-2 text-[12.5px] text-ink-2">
              {currency === "inr" ? "UPI, card and netbanking payments" : "Card payments"} are
              being switched on for this site.{" "}
              {contactEmail ? (
                <>
                  To get {plan.name} now, email{" "}
                  <a
                    className="text-accent underline"
                    href={`mailto:${contactEmail}?subject=${encodeURIComponent(`WhichCloud ${plan.name} (${annual ? "yearly" : "monthly"})`)}`}
                  >
                    {contactEmail}
                  </a>{" "}
                  and we&apos;ll activate it by hand.
                </>
              ) : (
                <>Nothing is charged until they are.</>
              )}
            </p>
          )}

          <ul className="mt-4 space-y-1.5 text-[12px] text-ink-3">
            <li className="flex gap-2">
              <Icon icon="heroicons:lock-closed-20-solid" className="mt-0.5 h-3.5 w-3.5" />
              {upiOnly ? "Paid from your own UPI app" : `Encrypted payment on ${currency === "inr" ? "Razorpay" : "Stripe"}`}
            </li>
            {!upiOnly && (
              <li className="flex gap-2">
                <Icon icon="heroicons:arrow-path-20-solid" className="mt-0.5 h-3.5 w-3.5" />
                Cancel any time from your account; access stays until the period ends
              </li>
            )}
          </ul>
        </aside>
      </div>
    </Shell>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <main className="mx-auto max-w-5xl px-4 pb-20 pt-10 sm:px-6">
      <Link
        href="/pricing"
        className="inline-flex items-center gap-1 text-[13px] text-ink-3 hover:text-ink"
      >
        <Icon icon="heroicons:arrow-left-20-solid" className="h-4 w-4" /> All plans
      </Link>
      <h1 className="mb-6 mt-3 text-[28px] font-semibold tracking-tight text-ink">
        Checkout
      </h1>
      {children}
    </main>
  );
}

function Section({
  n,
  title,
  children,
}: {
  n: number;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="rounded-2xl border border-line bg-surface p-5">
      <h2 className="mb-4 flex items-center gap-2.5 text-[15px] font-semibold text-ink">
        <span className="flex h-6 w-6 items-center justify-center rounded-full bg-accent text-[12px] text-canvas">
          {n}
        </span>
        {title}
      </h2>
      {children}
    </section>
  );
}

export default function CheckoutPage() {
  return (
    <Suspense fallback={null}>
      <CheckoutInner />
    </Suspense>
  );
}
