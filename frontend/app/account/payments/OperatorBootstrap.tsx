"use client";

/**
 * What to do when you are the owner but the service does not know it.
 *
 * Everything on the operator side is gated on `WHICHCLOUD_UNLIMITED_OWNERS`
 * containing the caller's Clerk user id — and an unset list means nobody,
 * which is the right default for a route that grants paid plans. The
 * practical problem is that the owner of a deployment has no obvious way
 * to find their own Clerk user id, so the gate reads as a dead end: a 403
 * telling them to set a variable to a value they do not have.
 *
 * It is not a dead end, it is a copy and a paste. This page is where the
 * person who needs the value is already standing, and their own id is the
 * one piece of information the browser has and the server does not need
 * to be asked for. So: show it, make it copyable, and name the variable.
 *
 * This grants nothing and weakens nothing. The gate is unchanged and
 * still server-side; a user id is not a credential, and this one is the
 * viewer's own.
 */

import React, { useState } from "react";
import Link from "next/link";
import { Icon } from "@iconify/react";

export default function OperatorBootstrap({ userId }: { userId: string }) {
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(userId);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard refused — the id is on screen to select by hand, which
      // is why it is rendered as text rather than only copied.
      setCopied(false);
    }
  };

  return (
    <section data-testid="operator-bootstrap" className="mt-3">
      <h1 className="text-[28px] font-semibold tracking-tight">
        You are not set up as an operator
      </h1>
      <p className="mt-3 max-w-xl text-[15px] leading-relaxed text-ink-2">
        Reviewing payments and setting the payout address are limited to
        accounts named in the service&rsquo;s operator list. Nobody is on that
        list until someone is added to it &mdash; including the owner.
      </p>

      <div className="mt-8 rounded-2xl border border-line bg-surface p-6">
        <h2 className="text-[15px] font-semibold">
          If this deployment is yours
        </h2>
        <ol className="mt-4 space-y-5 text-[14px] leading-relaxed text-ink-2">
          <li>
            <span className="font-medium text-ink">1. Copy your user id.</span>
            {userId ? (
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <code
                  data-testid="operator-user-id"
                  className="rounded-lg border border-line bg-canvas px-3 py-2 font-mono text-[13px] text-ink select-all"
                >
                  {userId}
                </code>
                <button
                  type="button"
                  onClick={() => void copy()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-canvas px-3 py-2 text-[13px] font-semibold text-ink transition-colors hover:bg-sunk"
                >
                  <Icon
                    icon={copied ? "ph:check-bold" : "ph:copy-bold"}
                    className="text-[14px]"
                  />
                  {copied ? "Copied" : "Copy"}
                </button>
              </div>
            ) : (
              <p className="mt-2 text-ink-3">
                Still loading your account &mdash; give it a moment and reload.
              </p>
            )}
          </li>
          <li>
            <span className="font-medium text-ink">
              2. Add it to the service&rsquo;s environment
            </span>{" "}
            as{" "}
            <code className="rounded bg-sunk px-1.5 py-0.5 font-mono text-[12.5px]">
              WHICHCLOUD_UNLIMITED_OWNERS
            </code>
            . Comma-separated if there is more than one of you.
          </li>
          <li>
            <span className="font-medium text-ink">3. Reload this page.</span>{" "}
            The review queue and the payout address settings appear here, and
            you can switch on payments without another deploy.
          </li>
        </ol>
      </div>

      <p className="mt-6 text-[13.5px] leading-relaxed text-ink-3">
        If this is not your deployment, there is nothing for you here &mdash;{" "}
        <Link
          href="/account"
          className="text-ink-2 underline decoration-line underline-offset-4 hover:text-ink"
        >
          your plan and billing
        </Link>{" "}
        is the page you want.
      </p>
    </section>
  );
}
