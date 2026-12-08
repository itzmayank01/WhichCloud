"use client";

import { useState } from "react";
import { useAuth } from "@clerk/nextjs";
import { Icon } from "@iconify/react";
import { api } from "@/lib/api";
import { CURRENCIES, CurrencyCode, RATES_AS_OF } from "@/lib/currency";

interface FinOpsSettingsViewProps {
  provider: string;
  currency: CurrencyCode;
  onCurrencyChange: (c: CurrencyCode) => void;
  accountId?: string;
}

export function FinOpsSettingsView({
  provider = "aws",
  currency = "USD",
  onCurrencyChange,
  accountId = "1243-9821-4412",
}: FinOpsSettingsViewProps) {
  const { getToken } = useAuth();
  const [testingConnection, setTestingConnection] = useState(false);
  const [connectionSuccess, setConnectionSuccess] = useState(false);
  const [connectionError, setConnectionError] = useState<string | null>(null);
  const [anomalyThreshold, setAnomalyThreshold] = useState("15");
  const [slackWebhook, setSlackWebhook] = useState("https://hooks.slack.com/services/T00/B00/XXXX");
  const [emailAlerts, setEmailAlerts] = useState(true);

  /** Actually ask the cloud, instead of waiting 1.2 seconds and claiming
   *  success.
   *
   *  This used to be a `setTimeout` that always ended in "Telemetry bridge
   *  verified! All CloudWatch and billing metrics responding normally."
   *  It told someone whose role had been deleted, whose External ID was
   *  wrong, or who had never connected an account at all that their
   *  telemetry was healthy -- which is worse than having no test button,
   *  because they would then trust the stale numbers on the dashboard.
   *
   *  `finopsLive(..., sync=true)` is the same call the dashboard makes to
   *  refresh, so a success here means exactly what it says. */
  const handleTest = async () => {
    setTestingConnection(true);
    setConnectionSuccess(false);
    setConnectionError(null);
    try {
      const token = (await getToken()) ?? undefined;
      // A real round trip. If the role is gone, the External ID is wrong
      // or nothing is connected, this throws and the catch below reports
      // what the backend actually said.
      await api.finopsLive(provider, accountId, token, true);
      setConnectionSuccess(true);
      setTimeout(() => setConnectionSuccess(false), 6000);
    } catch (err) {
      setConnectionError(
        err instanceof Error
          ? err.message
          : "Could not reach the telemetry bridge.",
      );
    } finally {
      setTestingConnection(false);
    }
  };

  return (
    <div className="mt-6 max-w-4xl space-y-8">
      {/* SECTION 1: Display Currency Selection */}
      <div className="rounded-2xl border border-line bg-surface p-6 shadow-xs">
        <div className="border-b border-line pb-4">
          <h3 className="text-[17px] font-bold text-ink flex items-center gap-2">
            <Icon icon="mdi:currency-usd" className="h-5 w-5 text-accent" />
            Display Currency & Regional Format
          </h3>
          <p className="mt-0.5 text-[13px] text-ink-3">
            Choose your preferred currency for cost charts, topology estimates, and recommendations.
          </p>
          {/* The rates below are fixed, not fetched. Said plainly here --
              where the choice is actually made -- because every non-USD
              figure in the product is a conversion at them, and they were
              presented to the cent with nothing marking them approximate. */}
          <p className="mt-2 text-[12px] text-ink-3">
            Cloud providers bill in USD. Anything other than USD is converted
            at an indicative rate set in {RATES_AS_OF}, not a live one, so
            treat converted figures as approximate.
          </p>
        </div>

        <div className="mt-5 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {(Object.keys(CURRENCIES) as CurrencyCode[]).map((cCode) => {
            const c = CURRENCIES[cCode];
            const isSelected = currency === cCode;

            return (
              <button
                key={cCode}
                onClick={() => onCurrencyChange(cCode)}
                className={`flex items-center justify-between rounded-xl border p-4 text-left transition-all ${
                  isSelected
                    ? "border-accent bg-accent/5 ring-1 ring-accent shadow-xs"
                    : "border-line bg-surface hover:border-ink-3/40 hover:bg-sunk"
                }`}
              >
                <div>
                  <div className="flex items-center gap-2">
                    <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-sunk font-mono text-[14px] font-bold text-ink">
                      {c.symbol}
                    </span>
                    <span className="font-bold text-[14px] text-ink">{c.code}</span>
                  </div>
                  <div className="mt-1 text-[11.5px] text-ink-3">
                    {c.rate === 1.0 ? "Base Currency (1.0x)" : `Rate: 1 USD = ${c.rate} ${c.code}`}
                  </div>
                </div>

                {isSelected && (
                  <Icon icon="mdi:check-circle" className="h-5 w-5 text-accent shrink-0" />
                )}
              </button>
            );
          })}
        </div>
      </div>

      {/* SECTION 2: Connected Cloud Credentials & Telemetry Link */}
      <div className="rounded-2xl border border-line bg-surface p-6 shadow-xs">
        <div className="flex items-center justify-between border-b border-line pb-4">
          <div>
            <h3 className="text-[17px] font-bold text-ink flex items-center gap-2">
              <Icon icon="mdi:cloud-check-outline" className="h-5 w-5 text-emerald-500" />
              Connected Cloud Telemetry ({provider.toUpperCase()})
            </h3>
            <p className="mt-0.5 text-[13px] text-ink-3">
              IAM cross-account role and read-only telemetry bridge status.
            </p>
          </div>

          <button
            onClick={handleTest}
            disabled={testingConnection}
            className="inline-flex items-center gap-1.5 rounded-xl border border-line bg-surface px-3.5 py-1.5 text-[12.5px] font-medium text-ink hover:bg-sunk transition-colors"
          >
            {testingConnection ? (
              <>
                <Icon icon="line-md:loading-loop" className="h-4 w-4 animate-spin text-accent" />
                <span>Validating...</span>
              </>
            ) : (
              <>
                <Icon icon="mdi:sync" className="h-4 w-4 text-ink-3" />
                <span>Test Telemetry Sync</span>
              </>
            )}
          </button>
        </div>

        {connectionSuccess && (
          <div className="mt-4 flex items-center gap-2 rounded-xl bg-emerald-500/10 p-3 text-[12.5px] text-emerald-500 font-medium">
            <Icon icon="mdi:check-circle" className="h-4 w-4 shrink-0" />
            <span>Telemetry bridge verified — the account answered and costs were refreshed.</span>
          </div>
        )}

        {connectionError && (
          <div role="alert" className="mt-4 flex items-center gap-2 rounded-xl bg-amber-500/10 p-3 text-[12.5px] font-medium text-amber-700 dark:text-amber-300">
            <Icon icon="mdi:alert-circle-outline" className="h-4 w-4 shrink-0" />
            <span>{connectionError}</span>
          </div>
        )}

        <div className="mt-5 space-y-4 text-[13px]">
          <div>
            <label className="text-ink-2 font-medium">Account Identifier</label>
            <div className="mt-1 font-mono text-[13px] text-ink bg-sunk rounded-xl border border-line p-2.5">
              {accountId}
            </div>
          </div>

          <div>
            <label className="text-ink-2 font-medium">Assumed Cross-Account Role ARN</label>
            <div className="mt-1 font-mono text-[13px] text-ink bg-sunk rounded-xl border border-line p-2.5">
              arn:aws:iam::{accountId}:role/WhichCloudFinOpsReadOnlyBridge
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="text-ink-2 font-medium">Data Refresh Cadence</label>
              <select className="mt-1 w-full rounded-xl border border-line bg-sunk p-2 text-[13px] text-ink focus:border-accent focus:outline-none">
                <option>Every 15 minutes (Real-time telemetry)</option>
                <option>Hourly snapshot</option>
                <option>Daily at 00:00 UTC</option>
              </select>
            </div>

            <div>
              <label className="text-ink-2 font-medium">Default Telemetry Region</label>
              <select className="mt-1 w-full rounded-xl border border-line bg-sunk p-2 text-[13px] text-ink focus:border-accent focus:outline-none">
                <option>us-east-1 (N. Virginia)</option>
                <option>us-west-2 (Oregon)</option>
                <option>eu-west-1 (Ireland)</option>
                <option>ap-south-1 (Mumbai)</option>
              </select>
            </div>
          </div>
        </div>
      </div>

      {/* SECTION 3: Cost Anomaly Alerts & Webhooks.

          NOT BUILT, and it now says so. Delivering any of this needs a
          scheduler, and the backend has none -- which is also why
          `scheduled_reports` sits in plans.Entitlements.NOT_YET_BUILT and
          why /pricing labels the weekly digest "coming soon".

          What was here instead: three live-looking inputs and a "Save
          Preferences" button whose entire implementation was
          `setSavedNotice(true)` followed by a green "Settings saved
          successfully." Nothing was sent anywhere and nothing was kept --
          the values were gone on reload. Someone could set a 15% spike
          threshold, paste a real Slack webhook, see the success tick, and
          then never be told about a runaway bill. A control that cannot
          work is disabled and labelled. */}
      <div className="rounded-2xl border border-line bg-surface p-6 shadow-xs opacity-80">
        <div className="border-b border-line pb-4">
          <h3 className="text-[17px] font-bold text-ink flex items-center gap-2">
            <Icon icon="mdi:bell-ring-outline" className="h-5 w-5 text-amber-500" />
            Alerting & Webhook Notifications
            <span className="rounded border border-line bg-sunk px-1.5 py-px text-[10.5px] font-semibold uppercase tracking-wide text-ink-3">
              Coming soon
            </span>
          </h3>
          <p className="mt-0.5 text-[13px] text-ink-3">
            Automated alerts for spend anomalies and idle resources are
            still being built, so nothing is delivered yet. These controls
            are previewed here and do not save.
          </p>
        </div>

        <div className="mt-5 space-y-4 text-[13px]">
          <div>
            <label className="text-ink-2 font-medium">Cost Spike Alert Threshold (%)</label>
            <div className="flex items-center gap-3 mt-1">
              <input
                type="number"
                value={anomalyThreshold}
                onChange={(e) => setAnomalyThreshold(e.target.value)}
                disabled
                className="w-32 rounded-xl border border-line bg-sunk p-2 font-mono text-[13px] text-ink focus:border-accent focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
              />
              <span className="text-ink-3">
                % jump above trailing 7-day baseline
              </span>
            </div>
          </div>

          <div>
            <label className="text-ink-2 font-medium">Slack / Discord Webhook URL</label>
            <input
              type="text"
              value={slackWebhook}
              onChange={(e) => setSlackWebhook(e.target.value)}
              disabled
              className="mt-1 w-full rounded-xl border border-line bg-sunk p-2 font-mono text-[12.5px] text-ink focus:border-accent focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
            />
          </div>

          <div className="flex items-center justify-between pt-2">
            <div>
              <div className="font-semibold text-ink">Daily Digest Email</div>
              <div className="text-[12px] text-ink-3">Send 9:00 AM summary of spend and new waste issues.</div>
            </div>
            <button
              onClick={() => setEmailAlerts(!emailAlerts)}
              disabled
              className={`relative inline-flex h-6 w-11 shrink-0 rounded-full border-2 border-transparent transition-colors duration-200 ease-in-out focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 ${
                emailAlerts ? "bg-accent" : "bg-sunk"
              }`}
            >
              <span
                className={`pointer-events-none inline-block h-5 w-5 transform rounded-full bg-white shadow ring-0 transition duration-200 ease-in-out ${
                  emailAlerts ? "translate-x-5" : "translate-x-0"
                }`}
              />
            </button>
          </div>
        </div>

        <div className="mt-6 flex items-center justify-end gap-3 border-t border-line pt-4">
          <span className="text-[12px] text-ink-3">
            Nothing to save yet — alert delivery is not built.
          </span>
          <button
            type="button"
            disabled
            title="Alert delivery is still being built"
            className="rounded-xl bg-accent px-5 py-2 text-[13px] font-semibold text-canvas opacity-50 shadow-2xs disabled:cursor-not-allowed"
          >
            Save Preferences
          </button>
        </div>
      </div>
    </div>
  );
}
