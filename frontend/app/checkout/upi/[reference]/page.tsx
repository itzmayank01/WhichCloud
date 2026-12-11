"use client";

/**
 * Paying by UPI: where to send it, and what happens after.
 *
 * This page exists because no card gateway is configured and the paid
 * tiers were therefore unbuyable -- every button on /pricing read
 * "Checkout unavailable". A transfer needs no merchant onboarding, so it
 * is the rail that can work today.
 *
 * What it must never do is imply that sending money unlocked anything.
 * There is no webhook on this rail and no signature to check, so the
 * page says, in the flow rather than in the small print, that an
 * operator confirms the transfer and that the plan arrives when they do.
 * The server agrees: `granted` is false on every response it returns.
 */

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { Icon } from "@iconify/react";
import { useAuth } from "@clerk/nextjs";
import { ApiError, api, formatMinor } from "@/lib/api";
import type { UpiOrder } from "@/lib/api";
import { QrCode } from "./QrCode";

/** UPI apps, by the deep link each one answers.
 *
 *  Android resolves `upi://` to a chooser, which is the right experience
 *  and needs none of this. iOS does not: each app registers its own
 *  scheme and an unhandled `upi://` silently does nothing, so the named
 *  buttons are the difference between a working page and a dead one on
 *  an iPhone. */
const APPS: { name: string; scheme: (q: string) => string }[] = [
  { name: "Google Pay", scheme: (q) => `tez://upi/pay?${q}` },
  { name: "PhonePe", scheme: (q) => `phonepe://pay?${q}` },
  { name: "Paytm", scheme: (q) => `paytmmp://pay?${q}` },
];

function Step({ n, title, children }: { n: number; title: string; children?: React.ReactNode }) {
  return (
    <li className="flex gap-3.5">
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-line bg-sunk font-mono text-[12px] font-semibold text-ink-2">
        {n}
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-[14.5px] font-medium text-ink">{title}</p>
        {children && <div className="mt-1.5 text-[13.5px] leading-relaxed text-ink-2">{children}</div>}
      </div>
    </li>
  );
}

function CopyButton({ value, label }: { value: string; label: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      onClick={() => {
        void navigator.clipboard?.writeText(value).then(
          () => {
            setDone(true);
            setTimeout(() => setDone(false), 1600);
          },
          () => {},
        );
      }}
      className="rounded-lg border border-line px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:text-ink"
      aria-label={`Copy ${label}`}
    >
      {done ? "Copied" : "Copy"}
    </button>
  );
}

export default function UpiCheckoutPage() {
  const params = useParams<{ reference: string }>();
  const reference = String(params?.reference ?? "");
  const { isLoaded, isSignedIn, getToken } = useAuth();

  const [order, setOrder] = useState<UpiOrder | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [payerRef, setPayerRef] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState("");
  /** The operator's published contact address, or empty. Only needed on
   *  the dead-end branch below, but fetched up front because that branch
   *  is where someone is already stuck and should not wait. */
  const [contactEmail, setContactEmail] = useState("");

  useEffect(() => {
    let live = true;
    void api
      .billingPlans()
      .then((c) => {
        if (live) setContactEmail(c.contact_email ?? "");
      })
      // No address is the correct fallback: this page used to print
      // `sales@whichcloud.com`, a mailbox belonging to somebody else.
      .catch(() => {});
    return () => {
      live = false;
    };
  }, []);

  const load = useCallback(async () => {
    try {
      const token = await getToken();
      if (!token) {
        setError("Your session expired. Please sign in again.");
        return;
      }
      setOrder(await api.billingUpiOrderGet(reference, token));
      setError("");
    } catch (err) {
      setError(
        err instanceof ApiError || err instanceof Error
          ? err.message
          : "Could not load this payment.",
      );
    } finally {
      setLoading(false);
    }
  }, [getToken, reference]);

  useEffect(() => {
    if (!isLoaded || !isSignedIn) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [isLoaded, isSignedIn, load]);

  const submit = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      setFormError("");
      setSubmitting(true);
      try {
        const token = await getToken();
        if (!token) throw new Error("Your session expired. Please sign in again.");
        setOrder(await api.billingUpiSubmitted(reference, payerRef, token));
      } catch (err) {
        setFormError(
          err instanceof ApiError || err instanceof Error
            ? err.message
            : "Could not record that.",
        );
      } finally {
        setSubmitting(false);
      }
    },
    [getToken, payerRef, reference],
  );

  if (!isLoaded || (isSignedIn && loading)) {
    return (
      <main className="mx-auto max-w-2xl px-6 py-20">
        <div className="h-7 w-52 animate-pulse rounded bg-sunk" />
        <div className="mt-6 h-72 animate-pulse rounded-2xl bg-sunk" />
      </main>
    );
  }

  if (!isSignedIn) {
    return (
      <main className="mx-auto max-w-2xl px-6 py-20 text-center">
        <h1 className="text-[26px] font-semibold tracking-tight">Complete your payment</h1>
        <p className="mt-3 text-[15px] text-ink-2">
          Sign in to see the payment details for this order.
        </p>
        <Link
          href={`/sign-in?redirect_url=/checkout/upi/${reference}`}
          className="mt-6 inline-block rounded-xl bg-accent px-5 py-2.5 text-[15px] font-semibold text-canvas"
        >
          Sign in
        </Link>
      </main>
    );
  }

  if (error || !order) {
    return (
      <main className="mx-auto max-w-2xl px-6 py-20 text-center">
        <h1 className="text-[26px] font-semibold tracking-tight">Payment not found</h1>
        <p className="mx-auto mt-3 max-w-md text-[15px] leading-relaxed text-ink-2">
          {error || "This payment reference does not belong to your account."}
        </p>
        <Link
          href="/pricing"
          className="mt-6 inline-block rounded-xl border border-line px-5 py-2.5 text-[15px] font-medium text-ink-2 hover:text-ink"
        >
          Back to plans
        </Link>
      </main>
    );
  }

  const amount = formatMinor(order.amount_minor, order.currency);
  const query = order.upi_uri ? order.upi_uri.split("?")[1] ?? "" : "";

  /* ----------------------------------------------------- submitted ---- */
  if (order.status === "awaiting_review") {
    return (
      <main className="mx-auto max-w-2xl px-6 py-16">
        <div className="rounded-2xl border border-line bg-surface p-7">
          <div className="flex items-start gap-3">
            <Icon icon="ph:clock-countdown-bold" className="mt-0.5 shrink-0 text-[22px] text-amber-400" />
            <div className="min-w-0">
              <h1 className="text-[22px] font-semibold tracking-tight">
                Thanks &mdash; we&rsquo;re checking for your transfer
              </h1>
              <p className="mt-2 text-[14.5px] leading-relaxed text-ink-2">
                You told us you sent {amount} for {order.plan_name}. Nothing is
                unlocked yet: someone has to see the money arrive in the account
                before the plan is switched on. That is usually within{" "}
                {order.review_hours} hours.
              </p>
            </div>
          </div>

          <dl className="mt-6 grid gap-3 border-t border-line pt-6 text-[13.5px] sm:grid-cols-2">
            {[
              ["Reference", order.reference],
              ["Your transaction id", order.payer_ref],
              ["Plan", `${order.plan_name}${order.annual ? ", yearly" : ", monthly"}`],
              ["Amount", amount],
            ].map(([k, v]) => (
              <div key={k} className="flex items-baseline justify-between gap-3">
                <dt className="text-ink-3">{k}</dt>
                <dd className="truncate font-mono text-ink">{v}</dd>
              </div>
            ))}
          </dl>
        </div>

        {/* No email is promised here, because nothing in this service
            sends one -- there is no mail path in the backend at all. The
            account page is the thing that actually updates, so that is
            what this points at. */}
        <p className="mt-6 text-[13px] leading-relaxed text-ink-3">
          Your plan appears on{" "}
          <Link href="/account" className="text-accent underline underline-offset-2">
            your account page
          </Link>{" "}
          as soon as it is approved &mdash; check back there. If something is
          wrong with the transfer you will see the reason there rather than
          silence. Quote{" "}
          <span className="font-mono text-ink-2">{order.reference}</span> in any
          message about it.
        </p>
      </main>
    );
  }

  /* ------------------------------------------------------- decided ---- */
  if (order.status === "approved" || order.status === "rejected") {
    const ok = order.status === "approved";
    return (
      <main className="mx-auto max-w-2xl px-6 py-16">
        <div className="rounded-2xl border border-line bg-surface p-7">
          <Icon
            icon={ok ? "ph:check-circle-bold" : "ph:x-circle-bold"}
            className={`text-[26px] ${ok ? "text-emerald-400" : "text-red-400"}`}
          />
          <h1 className="mt-3 text-[22px] font-semibold tracking-tight">
            {ok ? `${order.plan_name} is active` : "This payment was not confirmed"}
          </h1>
          <p className="mt-2 text-[14.5px] leading-relaxed text-ink-2">
            {ok
              ? `Your transfer of ${amount} was confirmed. The plan runs for ${order.period_days} days from when it was approved, and does not renew by itself.`
              : order.decided_note ||
                "No matching credit was found for this reference. If you believe the transfer went through, reply to us with the transaction id."}
          </p>
          <Link
            href={ok ? "/account" : "/pricing"}
            className="mt-6 inline-block rounded-xl bg-accent px-5 py-2.5 text-[14.5px] font-semibold text-canvas"
          >
            {ok ? "See your plan" : "Back to plans"}
          </Link>
        </div>
      </main>
    );
  }

  /* -------------------------------------------------- awaiting pay ---- */
  return (
    <main className="mx-auto max-w-3xl px-6 py-14">
      <Link
        href="/pricing"
        className="text-[13px] text-ink-3 transition-colors hover:text-ink-2"
      >
        &larr; Plans
      </Link>
      <h1 className="mt-3 text-[28px] font-semibold tracking-tight">
        Pay {amount} by UPI
      </h1>
      <p className="mt-2 max-w-xl text-[15px] leading-relaxed text-ink-2">
        {order.plan_name}, {order.annual ? "one year" : "one month"}. Scan the
        code with any UPI app, or open yours directly on a phone.
      </p>

      {!order.upi_uri ? (
        <div className="mt-8 rounded-2xl border border-line bg-surface p-7 text-[14px] leading-relaxed text-ink-2">
          <p className="font-medium text-ink">There is nowhere to send this right now.</p>
          <p className="mt-1.5 text-ink-3">
            UPI payment was switched off after this request was created, so the
            payee details cannot be shown. Nothing has been charged.
            {contactEmail ? (
              <>
                {" "}
                Email{" "}
                <a className="text-accent underline" href={`mailto:${contactEmail}`}>
                  {contactEmail}
                </a>{" "}
                quoting <span className="font-mono">{order.reference}</span>.
              </>
            ) : (
              <>
                {" "}
                Quote <span className="font-mono">{order.reference}</span> if you
                get in touch.
              </>
            )}
          </p>
        </div>
      ) : (
        <div className="mt-8 grid gap-6 lg:grid-cols-[auto_minmax(0,1fr)]">
          {/* ---- the code ---- */}
          <div className="flex flex-col items-center gap-3 rounded-2xl border border-line bg-surface p-6">
            <QrCode value={order.upi_uri} />
            <p className="text-center text-[12.5px] leading-relaxed text-ink-3">
              Paying {order.payee_name}
              <br />
              <span className="font-mono text-ink-2">{order.vpa}</span>
            </p>
            <div className="flex flex-wrap items-center justify-center gap-2">
              <CopyButton value={order.vpa ?? ""} label="UPI address" />
              <span className="font-mono text-[12.5px] font-semibold text-ink">
                {amount}
              </span>
            </div>
          </div>

          {/* ---- what to do ---- */}
          <div className="rounded-2xl border border-line bg-surface p-6">
            <ol className="space-y-5">
              <Step n={1} title="Send the transfer">
                Scan the code, or on a phone tap one of these:
                <div className="mt-2.5 flex flex-wrap gap-2">
                  <a
                    href={order.upi_uri}
                    className="rounded-lg bg-accent px-3 py-1.5 text-[13px] font-semibold text-canvas transition-opacity hover:opacity-95"
                  >
                    Open any UPI app
                  </a>
                  {APPS.map((app) => (
                    <a
                      key={app.name}
                      href={app.scheme(query)}
                      className="rounded-lg border border-line px-3 py-1.5 text-[13px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:text-ink"
                    >
                      {app.name}
                    </a>
                  ))}
                </div>
              </Step>

              <Step n={2} title="Keep the reference on it">
                The amount and the note are already filled in. If your app lets
                you edit the note, leave{" "}
                <span className="whitespace-nowrap font-mono text-ink">
                  {order.reference}
                </span>{" "}
                in it &mdash; it is how your payment is matched to your account.
              </Step>

              <Step n={3} title="Tell us the transaction id">
                Your app shows a UTR or transaction id once it is done. Paste it
                below. It is what we check against the bank statement.
              </Step>
            </ol>

            <form onSubmit={submit} className="mt-6 border-t border-line pt-5">
              <label
                htmlFor="utr"
                className="text-[12.5px] font-medium uppercase tracking-wider text-ink-3"
              >
                UPI transaction id / UTR
              </label>
              <div className="mt-2 flex flex-wrap gap-2">
                <input
                  id="utr"
                  value={payerRef}
                  onChange={(e) => setPayerRef(e.target.value)}
                  inputMode="numeric"
                  autoComplete="off"
                  placeholder="e.g. 412345678901"
                  className="min-w-0 flex-1 rounded-xl border border-line bg-canvas px-3.5 py-2.5 font-mono text-[14px] text-ink outline-none transition-colors focus:border-accent-line"
                />
                <button
                  type="submit"
                  disabled={submitting || payerRef.trim().length < 6}
                  className="rounded-xl bg-accent px-5 py-2.5 text-[14.5px] font-semibold text-canvas transition-opacity hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {submitting ? "Sending…" : "I’ve paid"}
                </button>
              </div>
              {formError && (
                <p role="alert" className="mt-2.5 text-[13px] text-red-400">
                  {formError}
                </p>
              )}
            </form>
          </div>
        </div>
      )}

      {/* The two things somebody is entitled to know before they send
          money to a stranger's UPI address, said plainly rather than in
          a footer nobody reads. */}
      <div className="mt-6 grid gap-3 sm:grid-cols-2">
        <p className="rounded-xl border border-line bg-sunk px-4 py-3 text-[13px] leading-relaxed text-ink-2">
          <strong className="font-semibold text-ink">
            This does not unlock instantly.
          </strong>{" "}
          A transfer carries no proof we can verify automatically, so someone
          checks the account and switches the plan on &mdash; usually within{" "}
          {order.review_hours} hours. You are not charged twice if you wait.
        </p>
        <p className="rounded-xl border border-line bg-sunk px-4 py-3 text-[13px] leading-relaxed text-ink-2">
          <strong className="font-semibold text-ink">It does not auto-renew.</strong>{" "}
          A one-off transfer cannot authorise a future one. The plan runs{" "}
          {order.period_days} days and then stops, and you come back here if you
          want another term.
        </p>
      </div>
    </main>
  );
}
