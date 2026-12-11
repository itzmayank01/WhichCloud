"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useAuth } from "@clerk/nextjs";
import { api } from "@/lib/api";

/** Shown after the gateway sends the browser back with `?upgraded=<plan>`.
 *
 *  The redirect proves nothing: the plan is granted by the gateway's signed
 *  webhook, which can land a few seconds after the browser does. So this
 *  asks `/billing/me` until the server says the plan changed, and only then
 *  says "active". If it never does, it says so plainly and points at the
 *  account page instead of pretending.
 */
export function UpgradeBanner({ plan }: { plan: string }) {
  const { getToken } = useAuth();
  const [state, setState] = useState<"waiting" | "active" | "slow">("waiting");
  const [open, setOpen] = useState(true);

  useEffect(() => {
    let live = true;
    let tries = 0;
    const tick = async () => {
      tries += 1;
      try {
        const token = await getToken();
        if (token) {
          const me = await api.billingMe(token);
          if (!live) return;
          if (me.plan_id === plan && me.status !== "none") {
            setState("active");
            return;
          }
        }
      } catch {
        /* keep trying; a cold backend is the usual reason */
      }
      if (!live) return;
      if (tries >= 20) setState("slow");
      else timer = window.setTimeout(tick, 3000);
    };
    let timer = window.setTimeout(tick, 500);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [getToken, plan]);

  if (!open) return null;
  const name = plan.charAt(0).toUpperCase() + plan.slice(1);
  return (
    <div
      role="status"
      className="fixed left-1/2 top-20 z-40 w-[min(28rem,calc(100vw-2rem))] -translate-x-1/2 rounded-xl border border-accent-line bg-surface px-4 py-3 shadow-lg"
    >
      <p className="text-[13.5px] font-semibold text-ink">
        {state === "active"
          ? `You're on ${name}. Thank you!`
          : state === "waiting"
            ? `Payment received. Activating ${name}…`
            : `We're still confirming your ${name} payment`}
      </p>
      <p className="mt-0.5 text-[12.5px] text-ink-2">
        {state === "active"
          ? "Your new limits are live."
          : state === "waiting"
            ? "This usually takes a few seconds."
            : "It can take a few minutes. Your account page shows the current status."}{" "}
        <Link href="/account" className="text-accent underline">
          Account
        </Link>
      </p>
      <button
        type="button"
        aria-label="Dismiss"
        onClick={() => setOpen(false)}
        className="absolute right-2 top-2 text-ink-3 hover:text-ink"
      >
        &times;
      </button>
    </div>
  );
}
