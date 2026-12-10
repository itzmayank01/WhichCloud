"use client";

/**
 * Where the money goes, set by the operator instead of by a redeploy.
 *
 * WHY THIS PANEL EXISTS. The UPI rail is the only way this deployment can
 * take money, and it was switched off for months — not because anything
 * was broken, but because switching it on meant opening a hosting
 * dashboard, adding two environment variables and waiting for a
 * redeploy. Every paid tier rendered a disabled "Checkout unavailable"
 * button in the meantime. A payout address is the operator's own banking
 * detail: it belongs to a person, it changes without a release, and the
 * person who knows it is the one using the site. So it is set here.
 *
 * WHAT THIS PANEL IS CAREFUL ABOUT.
 *
 *  - It never prefills an address. There is no placeholder that could be
 *    mistaken for a real one and no example to copy by accident, because
 *    a wrong address sends real customers' real rupees to whoever owns
 *    the handle actually typed, with no recourse.
 *  - It shows which copy of the configuration is in force. An operator
 *    whose saved address is being overridden — or who is looking at one
 *    that came from the deploy — cannot fix anything until they know
 *    which one they are editing.
 *  - It says out loud when the store is not durable. On the SQLite
 *    fallback a restart forgets this, and the way an operator would
 *    otherwise discover that is a customer telling them they cannot pay.
 *  - The server is the authority on validity. The hints here are only to
 *    save a round trip; `/billing/upi/settings` validates before it
 *    writes and reads back after, so a rejection leaves the old
 *    configuration exactly as it was.
 */

import React, { useCallback, useEffect, useState } from "react";
import { Icon } from "@iconify/react";
import { ApiError, api } from "@/lib/api";
import type { UpiSettings } from "@/lib/api";

/** The same grammar the backend enforces, for a hint before submitting.
 *  Intentionally a copy and not a shared constant: this one is advisory
 *  and the server's is the rule, and pretending they are one thing
 *  invites someone to relax the server's to match a UI tweak. */
const LOOKS_LIKE_VPA = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}@[A-Za-z][A-Za-z0-9.-]{1,32}$/;

function SourceBadge({ settings }: { settings: UpiSettings }) {
  const map = {
    settings: {
      text: "Set here",
      cls: "border-emerald-500/40 bg-emerald-500/10 text-emerald-400",
      icon: "ph:check-circle-bold",
    },
    env: {
      text: "From deploy config",
      cls: "border-sky-500/40 bg-sky-500/10 text-sky-400",
      icon: "ph:terminal-window-bold",
    },
    "": {
      text: "Not configured",
      cls: "border-amber-500/40 bg-amber-500/10 text-amber-300",
      icon: "ph:warning-bold",
    },
  }[settings.source];
  return (
    <span
      data-testid="payout-source"
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11.5px] font-semibold ${map.cls}`}
    >
      <Icon icon={map.icon} className="text-[13px]" />
      {map.text}
    </span>
  );
}

export default function PayoutSettings({
  getToken,
  onChange,
}: {
  getToken: () => Promise<string | null>;
  onChange?: () => void;
}) {
  const [settings, setSettings] = useState<UpiSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState(false);
  const [vpa, setVpa] = useState("");
  const [payeeName, setPayeeName] = useState("");
  const [hours, setHours] = useState(24);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");

  const load = useCallback(async () => {
    try {
      const token = await getToken();
      if (!token) return;
      const next = await api.billingUpiSettings(token);
      setSettings(next);
      // Prefilled only from what is already stored — never invented.
      setVpa(next.vpa);
      setPayeeName(next.payee_name);
      setHours(next.review_hours || 24);
      // Opened by default when there is nothing configured: an operator
      // landing on a rail that is off should not have to find the form.
      setOpen(!next.available);
    } catch {
      // A 403 means this account is not an operator, and the page above
      // already says so. Nothing to add here.
      setSettings(null);
    } finally {
      setLoading(false);
    }
  }, [getToken]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const submit = useCallback(
    async (clear: boolean) => {
      setBusy(true);
      setError("");
      setSaved("");
      try {
        const token = await getToken();
        if (!token) throw new Error("Your session expired. Sign in again.");
        const next = await api.billingUpiSaveSettings(
          {
            vpa: vpa.trim(),
            payee_name: payeeName.trim(),
            review_hours: hours,
            clear,
          },
          token,
        );
        setSettings(next);
        setVpa(next.vpa);
        setPayeeName(next.payee_name);
        setSaved(
          clear
            ? next.available
              ? "Saved address removed. The deploy configuration is in force again."
              : "Saved address removed. UPI payment is now switched off."
            : "Saved. Payers can start a UPI payment now.",
        );
        setOpen(!next.available);
        onChange?.();
      } catch (err) {
        setError(
          err instanceof ApiError || err instanceof Error
            ? err.message
            : "Could not save that.",
        );
      } finally {
        setBusy(false);
      }
    },
    [getToken, hours, onChange, payeeName, vpa],
  );

  if (loading) {
    return <div className="mt-8 h-24 animate-pulse rounded-2xl bg-sunk" />;
  }
  // Not an operator, or the route is unreachable. Either way this panel
  // has nothing true to show.
  if (!settings) return null;

  const trimmed = vpa.trim();
  const shapeWrong = trimmed.length > 0 && !LOOKS_LIKE_VPA.test(trimmed);
  const canSave =
    !busy && trimmed.length > 0 && payeeName.trim().length > 0 && !shapeWrong;

  return (
    <section
      data-testid="payout-settings"
      className={`mt-8 rounded-2xl border bg-surface p-6 ${
        settings.available ? "border-line" : "border-amber-500/40"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-[17px] font-semibold tracking-tight">
            Where payments arrive
          </h2>
          <p className="mt-1 max-w-lg text-[13.5px] leading-relaxed text-ink-2">
            {settings.available
              ? "Payers are shown this address and this name in their UPI app."
              : "Until this is set, every paid plan shows “Checkout unavailable” and nobody can buy anything."}
          </p>
        </div>
        <SourceBadge settings={settings} />
      </div>

      {settings.available && (
        <dl className="mt-5 grid gap-x-8 gap-y-3 border-t border-line pt-5 text-[13.5px] sm:grid-cols-2">
          <div>
            <dt className="text-ink-3">Payee name</dt>
            <dd className="mt-0.5 font-medium text-ink">
              {settings.payee_name ||
                (settings.source === "env" ? "(from deploy config)" : "—")}
            </dd>
          </div>
          <div>
            <dt className="text-ink-3">UPI address</dt>
            <dd className="mt-0.5 font-mono text-[13px] font-medium text-ink">
              {settings.vpa ||
                (settings.source === "env" ? "(from deploy config)" : "—")}
            </dd>
          </div>
          <div>
            <dt className="text-ink-3">Review window promised</dt>
            <dd className="mt-0.5 font-medium text-ink">
              {settings.review_hours} hours
            </dd>
          </div>
          {settings.updated_at && (
            <div>
              <dt className="text-ink-3">Last changed</dt>
              <dd className="mt-0.5 font-medium text-ink">
                {new Date(settings.updated_at).toLocaleString()}
              </dd>
            </div>
          )}
        </dl>
      )}

      {!settings.available && settings.unavailable_reason && (
        <p className="mt-4 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-2.5 text-[13px] leading-relaxed text-amber-200">
          {settings.unavailable_reason}
        </p>
      )}

      {/* The trap this panel must not walk an operator into. On the
          SQLite fallback the address is forgotten on the next restart,
          and the symptom is a customer who cannot pay. */}
      {!settings.durable && (
        <p className="mt-4 flex items-start gap-2.5 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-[13px] leading-relaxed text-amber-200">
          <Icon icon="ph:warning-bold" className="mt-0.5 shrink-0 text-[15px]" />
          <span>
            This service has no durable database right now, so anything saved
            here is lost when it restarts. Set <code>WHICHCLOUD_DSN</code> to a
            Postgres connection string, or set{" "}
            <code>{settings.vpa_env}</code> and <code>{settings.payee_env}</code>{" "}
            in the deploy configuration instead.
          </span>
        </p>
      )}

      {saved && (
        <p
          role="status"
          className="mt-4 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-[13px] text-emerald-400"
        >
          {saved}
        </p>
      )}

      {!open ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="mt-5 rounded-xl border border-line bg-canvas px-4 py-2 text-[13.5px] font-semibold text-ink transition-colors hover:bg-sunk"
        >
          Change
        </button>
      ) : (
        <div className="mt-5 border-t border-line pt-5">
          <label className="block text-[13px] font-medium text-ink-2" htmlFor="vpa">
            Your UPI ID
          </label>
          <input
            id="vpa"
            data-testid="payout-vpa"
            value={vpa}
            onChange={(e) => setVpa(e.target.value)}
            autoComplete="off"
            spellCheck={false}
            inputMode="email"
            className="mt-1.5 w-full rounded-xl border border-line bg-canvas px-3.5 py-2.5 font-mono text-[14px] text-ink outline-none focus:border-accent-line"
          />
          <p className="mt-1.5 text-[12px] leading-relaxed text-ink-3">
            The address your own UPI app shows as your ID, in the form
            name@bank. Money goes here. Check it character by character — a
            wrong address pays a stranger and cannot be reversed.
          </p>
          {shapeWrong && (
            <p
              role="alert"
              className="mt-1.5 text-[12px] font-medium text-amber-300"
            >
              That is not the shape of a UPI ID. It should look like
              name@bank, with no spaces and no “upi://” in front.
            </p>
          )}

          <label
            className="mt-4 block text-[13px] font-medium text-ink-2"
            htmlFor="payee"
          >
            Name to show the payer
          </label>
          <input
            id="payee"
            data-testid="payout-name"
            value={payeeName}
            onChange={(e) => setPayeeName(e.target.value)}
            autoComplete="off"
            maxLength={80}
            className="mt-1.5 w-full rounded-xl border border-line bg-canvas px-3.5 py-2.5 text-[14px] text-ink outline-none focus:border-accent-line"
          />
          <p className="mt-1.5 text-[12px] leading-relaxed text-ink-3">
            Whatever your bank account is actually held as. A transfer screen
            reading one name when the account belongs to another is how a
            payer decides they are being scammed and stops.
          </p>

          <label
            className="mt-4 block text-[13px] font-medium text-ink-2"
            htmlFor="hours"
          >
            Hours to promise for your check
          </label>
          <input
            id="hours"
            data-testid="payout-hours"
            type="number"
            min={1}
            max={336}
            value={hours}
            onChange={(e) => setHours(Number(e.target.value))}
            className="mt-1.5 w-28 rounded-xl border border-line bg-canvas px-3.5 py-2.5 text-[14px] text-ink outline-none focus:border-accent-line"
          />
          <p className="mt-1.5 text-[12px] leading-relaxed text-ink-3">
            Shown to payers as how long confirmation may take. Promise a
            window you will actually look inside.
          </p>

          {error && (
            <p
              role="alert"
              className="mt-4 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-2.5 text-[13px] text-red-400"
            >
              {error}
            </p>
          )}

          <div className="mt-5 flex flex-wrap items-center gap-3">
            <button
              type="button"
              data-testid="payout-save"
              onClick={() => void submit(false)}
              disabled={!canSave}
              className="rounded-xl bg-accent px-5 py-2.5 text-[14px] font-semibold text-canvas transition-opacity hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy ? "Saving…" : "Save payout address"}
            </button>
            {settings.available && (
              <button
                type="button"
                onClick={() => setOpen(false)}
                disabled={busy}
                className="rounded-xl border border-line bg-canvas px-4 py-2.5 text-[14px] font-semibold text-ink-2 transition-colors hover:bg-sunk"
              >
                Cancel
              </button>
            )}
            {settings.source === "settings" && (
              <button
                type="button"
                onClick={() => void submit(true)}
                disabled={busy}
                className="ml-auto text-[13px] font-medium text-ink-3 underline decoration-line underline-offset-4 hover:text-red-400"
              >
                {settings.env_vpa_set
                  ? "Remove and use deploy config"
                  : "Stop taking UPI payments"}
              </button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
