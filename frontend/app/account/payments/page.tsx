"use client";

/**
 * The operator's review queue: the human half of the UPI rail.
 *
 * There is no webhook on a bank transfer, so this page is where a
 * payment becomes a plan. Approving is the equivalent of a verified
 * signature, with a person in the place of the signature — which means
 * the page's whole job is to make the comparison easy and the
 * consequence explicit: the amount WhichCloud asked for, the reference
 * it asked to be quoted, the transaction id the payer gave back.
 *
 * Gated server-side on `WHICHCLOUD_UNLIMITED_OWNERS`, not here. A page
 * that hides a button is not access control; `/billing/upi/review`
 * returns 403 to everybody else whatever this renders.
 */

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Icon } from "@iconify/react";
import { useAuth, useUser } from "@clerk/nextjs";
import { ApiError, api, formatMinor } from "@/lib/api";
import type { UpiOrder, UpiReviewQueue } from "@/lib/api";
import PayoutSettings from "./PayoutSettings";
import ContactSettings from "./ContactSettings";
import OperatorBootstrap from "./OperatorBootstrap";

function ago(iso: string): string {
  if (!iso) return "";
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "";
  const mins = Math.round((Date.now() - then) / 60000);
  if (mins < 60) return `${Math.max(1, mins)} min ago`;
  const hours = Math.round(mins / 60);
  if (hours < 48) return `${hours} h ago`;
  return `${Math.round(hours / 24)} days ago`;
}

export default function PaymentReviewPage() {
  const { isLoaded, isSignedIn, getToken } = useAuth();
  const { user } = useUser();
  const [queue, setQueue] = useState<UpiReviewQueue | null>(null);
  /** True once the review route has answered 403. Distinguished from a
   *  generic error because it is not a failure: it is the normal answer
   *  for a signed-in account that is not an operator, and the useful
   *  response is to show them how to become one rather than an alarm. */
  const [notOperator, setNotOperator] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [done, setDone] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    try {
      const token = await getToken();
      if (!token) {
        setError("Your session expired. Please sign in again.");
        return;
      }
      setQueue(await api.billingUpiReview(token));
      setNotOperator(false);
      setError("");
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) {
        setNotOperator(true);
        setError("");
      } else {
        setError(
          err instanceof ApiError || err instanceof Error
            ? err.message
            : "Could not load the queue.",
        );
      }
    } finally {
      setLoading(false);
    }
  }, [getToken]);

  useEffect(() => {
    if (!isLoaded || !isSignedIn) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [isLoaded, isSignedIn, load]);

  const decide = useCallback(
    async (row: UpiOrder, decision: "approve" | "reject") => {
      setBusy(row.reference);
      try {
        const token = await getToken();
        if (!token) throw new Error("Your session expired.");
        const result = await api.billingUpiDecide(
          row.reference,
          decision,
          token,
          notes[row.reference] ?? "",
        );
        setDone((d) => ({
          ...d,
          [row.reference]: result.granted
            ? `${row.plan_name} is now active for this account.`
            : "Marked as not confirmed. Nothing was granted.",
        }));
        await load();
      } catch (err) {
        setError(
          err instanceof ApiError || err instanceof Error
            ? err.message
            : "Could not record that decision.",
        );
      } finally {
        setBusy(null);
      }
    },
    [getToken, load, notes],
  );

  if (!isLoaded || (isSignedIn && loading)) {
    return (
      <main className="mx-auto max-w-3xl px-6 py-20">
        <div className="h-7 w-56 animate-pulse rounded bg-sunk" />
        <div className="mt-6 h-40 animate-pulse rounded-2xl bg-sunk" />
      </main>
    );
  }

  if (!isSignedIn) {
    return (
      <main className="mx-auto max-w-3xl px-6 py-20 text-center">
        <h1 className="text-[26px] font-semibold tracking-tight">Payment review</h1>
        <Link
          href="/sign-in?redirect_url=/account/payments"
          className="mt-6 inline-block rounded-xl bg-accent px-5 py-2.5 text-[15px] font-semibold text-canvas"
        >
          Sign in
        </Link>
      </main>
    );
  }

  if (notOperator) {
    return (
      <main className="mx-auto max-w-3xl px-6 py-16">
        <Link href="/account" className="text-[13px] text-ink-3 hover:text-ink-2">
          &larr; Plan &amp; billing
        </Link>
        <OperatorBootstrap userId={user?.id ?? ""} />
      </main>
    );
  }

  const awaiting = (queue?.payments ?? []).filter(
    (p) => p.status === "awaiting_review",
  );
  const unsent = (queue?.payments ?? []).filter(
    (p) => p.status === "awaiting_payment",
  );

  return (
    <main className="mx-auto max-w-3xl px-6 py-16">
      <Link href="/account" className="text-[13px] text-ink-3 hover:text-ink-2">
        &larr; Plan &amp; billing
      </Link>
      <h1 className="mt-3 text-[28px] font-semibold tracking-tight">
        UPI payments to review
      </h1>
      <p className="mt-2 max-w-xl text-[15px] leading-relaxed text-ink-2">
        Check each transaction id against the credits in your bank or UPI app,
        then approve. Approving is what grants the plan &mdash; nothing the
        payer does on their own unlocks anything.
      </p>

      {error && (
        <p
          role="alert"
          className="mt-6 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-[14px] text-red-400"
        >
          {error}
        </p>
      )}

      {/* This used to be a warning that no payee was configured. A
          warning was the wrong thing to show somebody who is both the
          only person who can fix it and already standing in front of
          the setting, so it is the setting itself now. */}
      <PayoutSettings getToken={getToken} onChange={load} />
      <ContactSettings getToken={getToken} />

      {queue && awaiting.length === 0 && (
        <p className="mt-8 rounded-2xl border border-line bg-surface px-5 py-8 text-center text-[14px] text-ink-3">
          Nothing is waiting on you.
        </p>
      )}

      <div className="mt-8 space-y-4">
        {awaiting.map((row) => (
          <div key={row.reference} className="rounded-2xl border border-line bg-surface p-6">
            <div className="flex flex-wrap items-baseline justify-between gap-3">
              <div>
                <p className="text-[17px] font-semibold tracking-tight">
                  {formatMinor(row.amount_minor, row.currency)}{" "}
                  <span className="text-[14px] font-normal text-ink-2">
                    for {row.plan_name}, {row.annual ? "one year" : "one month"}
                  </span>
                </p>
                <p className="mt-1 text-[12.5px] text-ink-3">
                  Sent {ago(row.updated_at)} &middot; grants {row.period_days} days
                </p>
              </div>
              <span className="rounded-full bg-amber-500/10 px-2.5 py-1 font-mono text-[12px] font-semibold text-amber-300">
                {row.reference}
              </span>
            </div>

            <div className="mt-4 rounded-xl bg-sunk px-4 py-3">
              <p className="text-[12px] font-medium uppercase tracking-wider text-ink-3">
                Transaction id the payer gave
              </p>
              <p className="mt-1 font-mono text-[16px] font-semibold text-ink">
                {row.payer_ref || "—"}
              </p>
            </div>

            {done[row.reference] ? (
              <p className="mt-4 text-[13.5px] font-medium text-emerald-400">
                {done[row.reference]}
              </p>
            ) : (
              <>
                <input
                  value={notes[row.reference] ?? ""}
                  onChange={(e) =>
                    setNotes((n) => ({ ...n, [row.reference]: e.target.value }))
                  }
                  placeholder="Note (shown to the payer if you reject)"
                  className="mt-4 w-full rounded-xl border border-line bg-canvas px-3.5 py-2.5 text-[13.5px] text-ink outline-none transition-colors focus:border-accent-line"
                />
                <div className="mt-3 flex flex-wrap gap-2.5">
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() => decide(row, "approve")}
                    className="rounded-xl bg-emerald-500 px-5 py-2.5 text-[14px] font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-50"
                  >
                    {busy === row.reference ? "Working…" : "Money arrived — approve"}
                  </button>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() => decide(row, "reject")}
                    className="rounded-xl border border-line px-5 py-2.5 text-[14px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:text-ink disabled:opacity-50"
                  >
                    Not found &mdash; reject
                  </button>
                </div>
              </>
            )}
          </div>
        ))}
      </div>

      {unsent.length > 0 && (
        <>
          <h2 className="mt-12 text-[13px] font-semibold uppercase tracking-wider text-ink-3">
            Started but not sent ({unsent.length})
          </h2>
          <p className="mt-1.5 text-[13px] leading-relaxed text-ink-3">
            These opened a payment page and have not reported a transfer. They
            are here so a transfer that arrives without anybody telling you can
            still be matched by amount.
          </p>
          <div className="mt-4 space-y-2">
            {unsent.map((row) => (
              <div
                key={row.reference}
                className="flex flex-wrap items-baseline justify-between gap-2 rounded-xl border border-line px-4 py-2.5 text-[13.5px]"
              >
                <span className="font-mono text-ink-3">{row.reference}</span>
                <span className="text-ink-2">
                  {formatMinor(row.amount_minor, row.currency)} &middot; {row.plan_name}
                </span>
                <span className="text-ink-3">{ago(row.created_at)}</span>
              </div>
            ))}
          </div>
        </>
      )}
    </main>
  );
}
