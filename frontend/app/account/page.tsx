"use client";

/** The account page: what you are on, what you have used, how to stop paying.
 *
 *  This existed nowhere before billing did, which would have been the first
 *  support ticket: someone subscribes and then has no way to see what they
 *  bought or cancel it without emailing. Cancelling is deliberately one
 *  click away rather than hidden behind a contact form.
 *
 *  Everything shown here comes from `/billing/me`, which resolves the plan
 *  server-side. The page never decides entitlements itself -- if it did,
 *  turning off JavaScript or editing state would "upgrade" the account.
 */

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Icon } from "@iconify/react";
import { useAuth } from "@clerk/nextjs";
import { ApiError, api } from "@/lib/api";
import type { BillingMe } from "@/lib/api";

function dateOf(unix: number): string {
  if (!unix) return "";
  return new Date(unix * 1000).toLocaleDateString(undefined, {
    year: "numeric",
    month: "long",
    day: "numeric",
  });
}

const STATUS_COPY: Record<string, { label: string; tone: string }> = {
  active: { label: "Active", tone: "text-emerald-400 bg-emerald-500/10" },
  past_due: { label: "Payment failed", tone: "text-amber-400 bg-amber-500/10" },
  cancel_at_period_end: {
    label: "Cancels at period end",
    tone: "text-amber-400 bg-amber-500/10",
  },
  canceled: { label: "Cancelled", tone: "text-ink-3 bg-sunk" },
  none: { label: "Free plan", tone: "text-ink-2 bg-sunk" },
  anonymous: { label: "Free plan", tone: "text-ink-2 bg-sunk" },
};

export default function AccountPage() {
  const { isSignedIn, isLoaded, getToken } = useAuth();
  const [me, setMe] = useState<BillingMe | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [cancelling, setCancelling] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    try {
      const token = await getToken();
      if (!token) {
        setError("Your session expired. Please sign in again.");
        return;
      }
      setMe(await api.billingMe(token));
      setError("");
    } catch (err) {
      setError(
        err instanceof ApiError || err instanceof Error
          ? err.message
          : "Could not load your plan.",
      );
    } finally {
      setLoading(false);
    }
  }, [getToken]);

  useEffect(() => {
    // Only a signed-in visitor has anything to fetch. The signed-out case
    // does not clear `loading` here -- it is simply not consulted below,
    // which keeps this effect from setting state it does not need to.
    if (!isLoaded || !isSignedIn) return;
    // Fetching on mount is the case the rule cannot distinguish: `load` is
    // async, so nothing is set during this effect's own run, and the plan
    // has to come from the server because the client is not allowed to
    // decide it.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [isLoaded, isSignedIn, load]);

  /** Clerk decides `isLoaded`, and nothing here can make it true.
   *
   *  If its script is blocked, offline, or having an outage, the skeleton
   *  below would otherwise animate forever -- a page that looks like it is
   *  working on something when it has given up. Bound the wait and say so
   *  instead. Ten seconds is long enough that a slow connection is not
   *  accused of being broken. */
  const [clerkStalled, setClerkStalled] = useState(false);
  useEffect(() => {
    if (isLoaded) return;
    const timer = setTimeout(() => setClerkStalled(true), 10_000);
    return () => clearTimeout(timer);
  }, [isLoaded]);

  const cancel = useCallback(async () => {
    setCancelling(true);
    setNotice("");
    try {
      const token = await getToken();
      if (!token) throw new Error("Your session expired. Please sign in again.");
      const result = await api.billingCancel(token);
      setNotice(result.detail);
      await load();
    } catch (err) {
      setError(
        err instanceof ApiError || err instanceof Error
          ? err.message
          : "Could not cancel.",
      );
    } finally {
      setCancelling(false);
      setConfirming(false);
    }
  }, [getToken, load]);

  // Placed below every hook: an early return above `cancel`'s
  // useCallback would skip a hook on exactly the render this branch
  // exists to handle, and React would throw instead of showing it.
  if (!isLoaded && clerkStalled) {
    return (
      <main className="mx-auto max-w-3xl px-6 py-20 text-center">
        <h1 className="text-[26px] font-semibold tracking-tight">Your account</h1>
        <p className="mx-auto mt-3 max-w-md text-[15px] leading-relaxed text-ink-2">
          The sign-in service is not responding, so we cannot tell whether you
          are signed in. Your plan and billing are unaffected &mdash; this page
          just cannot read them right now.
        </p>
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="mt-6 rounded-xl border border-line px-5 py-2.5 text-[14.5px] font-medium text-ink-2 hover:text-ink"
        >
          Try again
        </button>
      </main>
    );
  }

  if (!isLoaded || (isSignedIn && loading)) {
    return (
      <main className="mx-auto max-w-3xl px-6 py-20">
        <div className="h-7 w-44 animate-pulse rounded bg-sunk" />
        <div className="mt-6 h-40 animate-pulse rounded-2xl bg-sunk" />
      </main>
    );
  }

  if (!isSignedIn) {
    return (
      <main className="mx-auto max-w-3xl px-6 py-20 text-center">
        <h1 className="text-[26px] font-semibold tracking-tight">Your account</h1>
        <p className="mt-3 text-[15px] text-ink-2">
          Sign in to see your plan and usage.
        </p>
        <Link
          href="/sign-in?redirect_url=/account"
          className="mt-6 inline-block rounded-xl bg-accent px-5 py-2.5 text-[15px] font-semibold text-canvas"
        >
          Sign in
        </Link>
      </main>
    );
  }

  const status = STATUS_COPY[me?.status ?? "none"] ?? {
    label: me?.status ?? "Unknown",
    tone: "text-ink-2 bg-sunk",
  };
  const estimates = me?.usage.estimates;

  return (
    <main className="mx-auto max-w-3xl px-6 py-16">
      <h1 className="text-[28px] font-semibold tracking-tight">Plan &amp; billing</h1>
      <p className="mt-2 text-[15px] text-ink-2">
        What you are on, what you have used this month, and how to change it.
      </p>

      {error && (
        <p
          role="alert"
          className="mt-6 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-[14px] text-red-400"
        >
          {error}
        </p>
      )}
      {notice && (
        <p className="mt-6 rounded-xl border border-accent/30 bg-accent/10 px-4 py-3 text-[14px] text-accent">
          {notice}
        </p>
      )}

      {/* A deployment running on the SQLite fallback would lose
          subscriptions on restart. Saying so here is cheaper than finding
          out from a customer whose paid plan reverted to free. */}
      {me && !me.storage_durable && (
        <p className="mt-6 flex items-start gap-2.5 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-[13.5px] text-amber-300">
          <Icon icon="ph:warning-bold" className="mt-0.5 shrink-0 text-[16px]" />
          <span>
            This deployment is storing billing state on an ephemeral disk, so a
            restart can reset plans. Set <code className="font-mono">WHICHCLOUD_DSN</code>{" "}
            to a Postgres database before taking real payments.
          </span>
        </p>
      )}

      {/* A transfer of theirs that is waiting, or was refused. Someone who
          has sent money needs to see that this service knows about it;
          someone refused needs to see why, rather than finding their plan
          unchanged and no explanation anywhere. */}
      {me?.pending_payment && (
        <div
          className={`mt-6 rounded-xl border px-4 py-3.5 ${
            me.pending_payment.status === "rejected"
              ? "border-red-500/30 bg-red-500/10"
              : "border-amber-500/30 bg-amber-500/10"
          }`}
        >
          <div className="flex items-start gap-2.5">
            <Icon
              icon={
                me.pending_payment.status === "rejected"
                  ? "ph:x-circle-bold"
                  : "ph:clock-countdown-bold"
              }
              className={`mt-0.5 shrink-0 text-[17px] ${
                me.pending_payment.status === "rejected"
                  ? "text-red-400"
                  : "text-amber-300"
              }`}
            />
            <div className="min-w-0 text-[13.5px] leading-relaxed">
              {me.pending_payment.status === "awaiting_payment" && (
                <p className="text-amber-200">
                  You started a UPI payment for {me.pending_payment.plan_name}{" "}
                  and have not sent it yet.{" "}
                  <Link
                    href={`/checkout/upi/${me.pending_payment.reference}`}
                    className="font-semibold underline underline-offset-2"
                  >
                    Finish it
                  </Link>
                  .
                </p>
              )}
              {me.pending_payment.status === "awaiting_review" && (
                <p className="text-amber-200">
                  Your UPI transfer for {me.pending_payment.plan_name} is being
                  checked &mdash; usually within{" "}
                  {me.pending_payment.review_hours} hours. Nothing is unlocked
                  until someone confirms the money arrived. Reference{" "}
                  <span className="font-mono">{me.pending_payment.reference}</span>.
                </p>
              )}
              {me.pending_payment.status === "rejected" && (
                <p className="text-red-300">
                  Your last UPI payment was not confirmed.{" "}
                  {me.pending_payment.decided_note ||
                    "No matching credit was found for that reference."}{" "}
                  Quote{" "}
                  <span className="font-mono">{me.pending_payment.reference}</span>{" "}
                  if you get in touch.
                </p>
              )}
            </div>
          </div>
        </div>
      )}

      <section className="mt-8 rounded-2xl border border-line bg-surface p-7">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <p className="text-[12.5px] font-medium uppercase tracking-wider text-ink-3">
              Current plan
            </p>
            <p className="mt-1.5 text-[24px] font-bold tracking-tight">
              {me?.plan_name ?? "Starter / Free"}
            </p>
          </div>
          <span
            className={`rounded-full px-3 py-1 text-[12.5px] font-semibold ${status.tone}`}
          >
            {status.label}
          </span>
        </div>

        {me?.period_end ? (
          <p className="mt-4 text-[14px] text-ink-2">
            {me.status === "cancel_at_period_end"
              ? `Access continues until ${dateOf(me.period_end)}.`
              : me.gateway === "upi"
                ? /* A one-off transfer cannot authorise a future one, so
                     this term ends rather than renewing. Saying "renews"
                     would have people expecting to keep their plan. */
                  `Ends ${dateOf(me.period_end)} \u2014 does not auto-renew.`
                : `Renews ${dateOf(me.period_end)}.`}
            {me.gateway && (
              <span className="text-ink-3">
                {" "}
                {me.gateway === "upi"
                  ? "Paid by UPI transfer."
                  : `Billed via ${me.gateway === "razorpay" ? "Razorpay" : "Stripe"}.`}
              </span>
            )}
          </p>
        ) : null}

        {/* Usage. Only meaningful when there is a ceiling -- an unlimited
            plan gets a statement, not a progress bar at 0%. */}
        {estimates && (
          <div className="mt-6 border-t border-line pt-6">
            <div className="flex items-baseline justify-between">
              <p className="text-[14px] font-medium">Architecture estimates</p>
              <p className="font-mono text-[14px] text-ink-2">
                {estimates.unlimited
                  ? `${estimates.used} this month`
                  : `${estimates.used} / ${estimates.limit}`}
              </p>
            </div>
            {!estimates.unlimited && estimates.limit ? (
              <>
                <div className="mt-2.5 h-2 overflow-hidden rounded-full bg-sunk">
                  <div
                    className={`h-full rounded-full transition-all ${
                      (estimates.remaining ?? 0) === 0 ? "bg-amber-500" : "bg-accent"
                    }`}
                    style={{
                      width: `${Math.min(100, (estimates.used / estimates.limit) * 100)}%`,
                    }}
                  />
                </div>
                <p className="mt-2 text-[12.5px] text-ink-3">
                  {estimates.remaining === 0
                    ? `No estimates left. The counter resets at the start of next month.`
                    : `${estimates.remaining} left this month · resets on the 1st`}
                </p>
              </>
            ) : (
              <p className="mt-2 text-[12.5px] text-ink-3">
                Unlimited on your plan.
              </p>
            )}
          </div>
        )}

        {me && (
          <div className="mt-6 grid gap-3 border-t border-line pt-6 sm:grid-cols-2">
            {[
              ["Live cloud accounts", me.limits.cloud_accounts],
              ["Saved projects", me.limits.saved_projects],
              ["Bill audit upload", me.limits.bill_audit_mb],
            ].map(([label, value]) => (
              <div key={String(label)} className="flex items-baseline justify-between">
                <span className="text-[13.5px] text-ink-2">{label}</span>
                <span className="font-mono text-[13.5px] text-ink">
                  {value === -1
                    ? "Unlimited"
                    : label === "Bill audit upload"
                      ? value === 0
                        ? "Not included"
                        : `${value} MB`
                      : String(value)}
                </span>
              </div>
            ))}
            <div className="flex items-baseline justify-between">
              <span className="text-[13.5px] text-ink-2">Terraform ZIP export</span>
              <span className="font-mono text-[13.5px] text-ink">
                {me.features.terraform_zip ? "Included" : "Preview only"}
              </span>
            </div>
          </div>
        )}
      </section>

      <div className="mt-6 flex flex-wrap items-center gap-3">
        <Link
          href="/pricing"
          className="rounded-xl bg-accent px-5 py-2.5 text-[14.5px] font-semibold text-canvas transition-opacity hover:opacity-95"
        >
          {me?.plan_id === "free" ? "See plans" : "Change plan"}
        </Link>

        {me?.is_operator && (
          <Link
            href="/account/payments"
            className="rounded-xl border border-line px-5 py-2.5 text-[14.5px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:text-ink"
          >
            Review UPI payments
          </Link>
        )}

        {me?.cancellable && me.status !== "cancel_at_period_end" && (
          <>
            {confirming ? (
              <div className="flex items-center gap-2.5 rounded-xl border border-line bg-surface px-4 py-2">
                <span className="text-[13.5px] text-ink-2">
                  Cancel at the end of the period you have paid for?
                </span>
                <button
                  type="button"
                  onClick={cancel}
                  disabled={cancelling}
                  className="rounded-lg bg-red-500/90 px-3 py-1.5 text-[13px] font-semibold text-white disabled:opacity-60"
                >
                  {cancelling ? "Cancelling…" : "Yes, cancel"}
                </button>
                <button
                  type="button"
                  onClick={() => setConfirming(false)}
                  className="rounded-lg px-2.5 py-1.5 text-[13px] font-medium text-ink-2 hover:text-ink"
                >
                  Keep it
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => setConfirming(true)}
                className="rounded-xl border border-line px-5 py-2.5 text-[14.5px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:text-ink"
              >
                Cancel subscription
              </button>
            )}
          </>
        )}
      </div>

      <p className="mt-8 text-[12.5px] leading-relaxed text-ink-3">
        Cancelling keeps your plan running until the end of the period you have
        already paid for; nothing is refunded or cut off early. Card details
        are held by Stripe and Razorpay, never by WhichCloud. A UPI transfer
        goes directly from your bank to ours and leaves no card details
        anywhere \u2014 we store only the reference you give us.
      </p>
    </main>
  );
}
