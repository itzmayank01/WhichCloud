"use client";

/**
 * The address published on the pricing page, set by whoever runs this.
 *
 * The Enterprise tier has no self-serve checkout: a contact link is its
 * entire conversion path. That link was hard-coded to
 * `sales@whichcloud.com`, which is a registered domain with live mail
 * servers belonging to somebody else — so the enquiries it generated
 * were delivered, read by a stranger, and never bounced. The FAQ's
 * discount answer pointed at the same place.
 *
 * There is no default here and no placeholder, for the same reason the
 * payout address has none: an address that is wrong by default is worse
 * than one that is absent, because absent is visible. Left empty, the
 * pricing page shows no address and says so.
 */

import React, { useCallback, useEffect, useState } from "react";
import { ApiError, api } from "@/lib/api";

export default function ContactSettings({
  getToken,
}: {
  getToken: () => Promise<string | null>;
}) {
  const [email, setEmail] = useState("");
  const [current, setCurrent] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");

  const load = useCallback(async () => {
    try {
      const token = await getToken();
      if (!token) return;
      const next = await api.billingSiteSettings(token);
      setCurrent(next.contact_email);
      setEmail(next.contact_email);
    } catch {
      // 403 for a non-operator; the page around this already says so.
      setCurrent(null);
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
        const next = await api.billingSaveSiteSettings(
          { contact_email: email.trim(), clear },
          token,
        );
        setCurrent(next.contact_email);
        setEmail(next.contact_email);
        setSaved(
          next.contact_email
            ? "Saved. This address now appears on the pricing page."
            : "Cleared. The pricing page shows no contact address.",
        );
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
    [email, getToken],
  );

  if (current === null) return null;

  return (
    <section
      data-testid="contact-settings"
      className="mt-6 rounded-2xl border border-line bg-surface p-6"
    >
      <h2 className="text-[17px] font-semibold tracking-tight">
        Contact address on the pricing page
      </h2>
      <p className="mt-1 max-w-lg text-[13.5px] leading-relaxed text-ink-2">
        Shown on the Enterprise tier and in the discounts answer. Enterprise
        has no self-serve checkout, so this link is the only way that tier
        converts &mdash; while it is empty, that card says there is no contact
        address rather than pointing somewhere that does not reach you.
      </p>

      <label
        className="mt-5 block text-[13px] font-medium text-ink-2"
        htmlFor="contact-email"
      >
        Email address
      </label>
      <input
        id="contact-email"
        data-testid="contact-email"
        type="email"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        autoComplete="off"
        spellCheck={false}
        className="mt-1.5 w-full max-w-sm rounded-xl border border-line bg-canvas px-3.5 py-2.5 text-[14px] text-ink outline-none focus:border-accent-line"
      />
      <p className="mt-1.5 text-[12px] leading-relaxed text-ink-3">
        A mailbox you actually read. This is published to everyone who opens
        the pricing page.
      </p>

      {error && (
        <p
          role="alert"
          className="mt-4 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-2.5 text-[13px] text-red-400"
        >
          {error}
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

      <div className="mt-5 flex flex-wrap items-center gap-3">
        <button
          type="button"
          data-testid="contact-save"
          onClick={() => void submit(false)}
          disabled={busy || !email.trim()}
          className="rounded-xl bg-accent px-5 py-2.5 text-[14px] font-semibold text-canvas transition-opacity hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy ? "Saving…" : "Save contact address"}
        </button>
        {current && (
          <button
            type="button"
            onClick={() => void submit(true)}
            disabled={busy}
            className="text-[13px] font-medium text-ink-3 underline decoration-line underline-offset-4 hover:text-red-400"
          >
            Show no address
          </button>
        )}
      </div>
    </section>
  );
}
