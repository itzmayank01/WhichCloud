"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useAuth } from "@clerk/nextjs";
import { Icon } from "@iconify/react";
import { api, ApiError, type ConnectionSetupStep, type GitHubDeployResult, type GitHubRepo } from "@/lib/api";
import { AllowanceNotice } from "@/components/ui/AllowanceNotice";

/* Plan and apply from the user's own GitHub Actions.

   Nothing runs on WhichCloud's servers: the project goes to their repository
   as a pull request, the workflow signs in to their cloud with a deploy
   identity they create (OIDC, no stored keys), `plan` runs on the pull
   request, and `apply` of that same plan runs after merge and approval. */

type Cloud = "aws" | "gcp" | "azure";

type Field = { key: string; label: string; placeholder: string; help?: string };

const FIELDS: Record<Cloud, Field[]> = {
  aws: [
    { key: "aws_role_arn", label: "Deploy role ARN", placeholder: "arn:aws:iam::123456789012:role/WhichCloudDeploy", help: "Created in step 2 below." },
    { key: "region", label: "Region", placeholder: "ap-south-1" },
    { key: "state_bucket", label: "State bucket", placeholder: "acme-terraform-state" },
  ],
  gcp: [
    { key: "gcp_project_id", label: "Project ID", placeholder: "acme-prod" },
    { key: "gcp_workload_identity_provider", label: "Workload identity provider", placeholder: "projects/123/locations/global/workloadIdentityPools/github/providers/github" },
    { key: "gcp_service_account", label: "Deploy service account", placeholder: "whichcloud-deploy@acme-prod.iam.gserviceaccount.com" },
    { key: "region", label: "Region", placeholder: "asia-south1" },
    { key: "state_bucket", label: "State bucket", placeholder: "acme-terraform-state" },
  ],
  azure: [
    { key: "azure_client_id", label: "Deploy app (client) ID", placeholder: "00000000-0000-0000-0000-000000000000" },
    { key: "azure_tenant_id", label: "Tenant ID", placeholder: "00000000-0000-0000-0000-000000000000" },
    { key: "azure_subscription_id", label: "Subscription ID", placeholder: "00000000-0000-0000-0000-000000000000" },
    { key: "region", label: "Location", placeholder: "centralindia" },
    { key: "azure_state_resource_group", label: "State resource group", placeholder: "tfstate-rg" },
    { key: "azure_state_storage_account", label: "State storage account", placeholder: "acmetfstate" },
  ],
};

const COMMANDS: { when: string; runs: string }[] = [
  { when: "Every push to the pull request", runs: "terraform fmt · init · validate · plan  (plan shown in the run summary)" },
  { when: "Merge to main", runs: "terraform plan, then apply of exactly that plan once a reviewer approves it" },
  { when: "Actions → Run workflow", runs: "plan, apply or destroy, chosen from a list" },
];

export function DeployPanel({
  cloud,
  environment,
  description,
  option,
  workspace,
  removed,
  onClose,
}: {
  cloud: Cloud;
  environment: "dev" | "prod";
  description: string;
  option: string;
  workspace: Record<string, string>;
  removed: string[];
  onClose: () => void;
}) {
  const { getToken, isSignedIn } = useAuth();
  const [repos, setRepos] = useState<GitHubRepo[]>([]);
  const [installed, setInstalled] = useState<boolean | null>(null);
  const [repo, setRepo] = useState("");
  const [directory, setDirectory] = useState(`infra/${cloud}`);
  const [settings, setSettings] = useState<Record<string, string>>({});
  const [steps, setSteps] = useState<ConnectionSetupStep[]>([]);
  const [showSetup, setShowSetup] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<GitHubDeployResult | null>(null);
  const [error, setError] = useState("");
  const [upgrade, setUpgrade] = useState<ApiError["upgrade"] | null>(null);
  const [copied, setCopied] = useState<number | null>(null);
  const [setupError, setSetupError] = useState("");

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    if (!isSignedIn) return;
    let mounted = true;
    (async () => {
      try {
        const token = (await getToken()) ?? undefined;
        const res = await api.githubRepos(token);
        if (!mounted) return;
        setInstalled(res.installed);
        setRepos(res.repos);
        setRepo((prev) => prev || res.repos[0]?.full_name || "");
      } catch {
        if (mounted) setInstalled(false);
      }
    })();
    return () => {
      mounted = false;
    };
  }, [getToken, isSignedIn]);

  // The setup commands name the repository and the identifiers typed above,
  // so they are fetched again whenever those change.
  useEffect(() => {
    if (!showSetup || !isSignedIn) return;
    let mounted = true;
    const timer = setTimeout(async () => {
      try {
        const token = (await getToken()) ?? undefined;
        const res = await api.githubDeploySetup({ provider: cloud, repo, environment, settings }, token);
        if (mounted) {
          setSteps(res.steps);
          setSetupError("");
        }
      } catch (err) {
        if (mounted) setSetupError(err instanceof Error ? err.message : "Could not load the setup steps.");
      }
    }, 300);
    return () => {
      mounted = false;
      clearTimeout(timer);
    };
  }, [showSetup, cloud, repo, environment, settings, getToken, isSignedIn]);

  const openPullRequest = async () => {
    setBusy(true);
    setError("");
    setUpgrade(null);
    setResult(null);
    try {
      const token = (await getToken()) ?? undefined;
      const res = await api.githubDeploy(
        { description, option, provider: cloud, environment, workspace, removed, repo, directory, settings },
        token,
      );
      setResult(res);
    } catch (err) {
      if (err instanceof ApiError && err.needsUpgrade && err.upgrade) setUpgrade(err.upgrade);
      else setError(err instanceof Error ? err.message : "Could not open the pull request.");
    } finally {
      setBusy(false);
    }
  };

  const input =
    "mt-1 w-full rounded-lg border border-line bg-canvas px-3 py-1.5 font-mono text-[12.5px] text-ink placeholder:text-ink-3 outline-none focus:border-accent";

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/50 p-4 backdrop-blur-xs" role="dialog" aria-modal="true" aria-label="Deploy with GitHub Actions">
      <div className="my-6 w-full max-w-2xl rounded-2xl border border-line bg-surface p-5 shadow-2xl sm:p-6">
        <div className="flex items-start justify-between gap-4 border-b border-line pb-4">
          <div>
            <h3 className="text-[18px] font-bold text-ink">Deploy with GitHub Actions</h3>
            <p className="mt-1 text-[13px] leading-relaxed text-ink-2">
              Opens a pull request with this project and a workflow that runs Terraform in your repository,
              against your {cloud.toUpperCase()} account. Nothing runs on WhichCloud, and WhichCloud never
              holds a credential that can change your infrastructure.
            </p>
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="text-ink-3 hover:text-ink">
            <Icon icon="mdi:close" className="h-5 w-5" />
          </button>
        </div>

        {/* What runs, and when */}
        <div className="mt-4 rounded-xl border border-line bg-sunk p-3.5">
          <p className="text-[12px] font-semibold uppercase tracking-wider text-ink-3">Terraform commands it runs</p>
          <ul className="mt-2 space-y-1.5">
            {COMMANDS.map((c) => (
              <li key={c.when} className="text-[12.5px] leading-relaxed">
                <span className="font-medium text-ink">{c.when}:</span>{" "}
                <code className="font-mono text-[12px] text-ink-2">{c.runs}</code>
              </li>
            ))}
          </ul>
        </div>

        {!isSignedIn ? (
          <p className="mt-4 text-[13.5px] text-ink-2">Sign in to deploy to your repository.</p>
        ) : installed === false ? (
          <div className="mt-4 rounded-xl border border-line p-4 text-[13.5px] text-ink-2">
            Install the WhichCloud GitHub App on the repository you want to deploy from.{" "}
            <Link href="/connect/github-app" className="font-semibold text-accent hover:underline">
              Connect GitHub →
            </Link>
          </div>
        ) : (
          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            <label className="block text-[12.5px] font-medium text-ink-2 sm:col-span-2">
              Repository
              <select value={repo} onChange={(e) => setRepo(e.target.value)} className={input}>
                {installed === null && <option>Loading…</option>}
                {repos.map((r) => (
                  <option key={r.full_name} value={r.full_name}>
                    {r.full_name}
                    {r.private ? " (private)" : ""}
                  </option>
                ))}
              </select>
              {installed && repos.length === 0 && (
                <span className="mt-1 block text-[11.5px] font-normal text-ink-3">
                  The App is installed but can reach no repository.{" "}
                  <Link href="/connect/github-app" className="text-accent hover:underline">Choose repositories →</Link>
                </span>
              )}
            </label>
            <label className="block text-[12.5px] font-medium text-ink-2">
              Folder in the repository
              <input value={directory} onChange={(e) => setDirectory(e.target.value)} className={input} placeholder="infra/aws" />
            </label>
            <div className="block text-[12.5px] font-medium text-ink-2">
              Environment
              <p className="mt-1 rounded-lg border border-line bg-canvas px-3 py-1.5 font-mono text-[12.5px] text-ink">{environment}</p>
            </div>
            {FIELDS[cloud].map((f) => (
              <label key={f.key} className="block text-[12.5px] font-medium text-ink-2">
                {f.label}
                <input
                  value={settings[f.key] ?? ""}
                  onChange={(e) => setSettings((prev) => ({ ...prev, [f.key]: e.target.value }))}
                  placeholder={f.placeholder}
                  className={input}
                />
                {f.help && <span className="mt-0.5 block text-[11px] font-normal text-ink-3">{f.help}</span>}
              </label>
            ))}
            <p className="text-[11.5px] leading-relaxed text-ink-3 sm:col-span-2">
              These are identifiers, not secrets. Leave any blank to set it later as a repository variable.
              Passwords the project needs (e.g. <code className="font-mono">TF_VAR_database_password</code>) go in
              the repository&apos;s Actions secrets; the first run lists any that are missing.
            </p>
          </div>
        )}

        {/* One-time setup in their account */}
        {isSignedIn && installed !== false && (
          <div className="mt-4">
            <button
              type="button"
              onClick={() => setShowSetup((v) => !v)}
              aria-expanded={showSetup}
              className="inline-flex items-center gap-1.5 text-[13px] font-semibold text-accent hover:underline"
            >
              <Icon icon={showSetup ? "mdi:chevron-down" : "mdi:chevron-right"} className="h-4 w-4" />
              One-time setup in your {cloud.toUpperCase()} account
            </button>
            {showSetup && setupError && (
              <p className="mt-2 text-[12.5px] text-caution">{setupError}</p>
            )}
            {showSetup && (
              <ol className="mt-3 space-y-3">
                {steps.map((step, i) => (
                  <li key={step.title} className="rounded-xl border border-line p-3">
                    <p className="text-[13px] font-semibold text-ink">
                      {i + 1}. {step.title}
                    </p>
                    <p className="mt-1 text-[12.5px] leading-relaxed text-ink-2">{step.body}</p>
                    {step.snippet && (
                      <div className="relative mt-2">
                        <pre className="overflow-x-auto rounded-lg border border-line bg-canvas p-3 pr-16 font-mono text-[11.5px] text-ink">{step.snippet}</pre>
                        <button
                          type="button"
                          onClick={() => {
                            navigator.clipboard.writeText(step.snippet);
                            setCopied(i);
                            setTimeout(() => setCopied(null), 1500);
                          }}
                          className="absolute right-2 top-2 rounded-md border border-line bg-surface px-2 py-0.5 text-[11px] text-ink-2 hover:text-ink"
                        >
                          {copied === i ? "Copied" : "Copy"}
                        </button>
                      </div>
                    )}
                  </li>
                ))}
              </ol>
            )}
          </div>
        )}

        {upgrade && (
          <div className="mt-4">
            <AllowanceNotice upgrade={upgrade} />
          </div>
        )}
        {error && (
          <div className="mt-4 rounded-lg border border-caution/40 bg-caution-wash p-3 text-[13px] leading-relaxed text-caution">{error}</div>
        )}
        {result && (
          <div className="mt-4 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-[13px] text-ink">
            Pull request #{result.number} opened on <code className="font-mono">{result.branch}</code> with {result.files.length} files.{" "}
            <a href={result.url} target="_blank" rel="noreferrer" className="font-semibold text-accent hover:underline">
              Review the plan on GitHub →
            </a>
            {result.inputs.length > 0 && (
              <div className="mt-3">
                <p className="text-[12.5px] text-ink-2">
                  Before the plan can run, add these in the repository under Settings → Secrets and variables → Actions:
                </p>
                <ul className="mt-1.5 space-y-1">
                  {result.inputs.map((i) => (
                    <li key={i.name} className="flex items-center gap-2 text-[12.5px]">
                      <span className="rounded border border-line bg-surface px-1.5 py-px text-[10.5px] uppercase tracking-wider text-ink-3">
                        {i.kind}
                      </span>
                      <code className="font-mono text-ink">{i.name}</code>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}

        <div className="mt-5 flex justify-end gap-2 border-t border-line pt-4">
          <button type="button" onClick={onClose} className="rounded-lg border border-line px-4 py-2 text-[13px] font-medium text-ink-2 hover:bg-sunk">
            Close
          </button>
          <button
            type="button"
            onClick={openPullRequest}
            disabled={busy || !isSignedIn || !repo || installed === false}
            className="inline-flex items-center gap-2 rounded-lg bg-[#5C4EE5] px-4 py-2 text-[13px] font-semibold text-white hover:bg-[#4d3fd4] disabled:opacity-50"
          >
            <Icon icon={busy ? "mdi:loading" : "mdi:source-pull"} className={`h-4 w-4 ${busy ? "animate-spin" : ""}`} />
            {busy ? "Opening…" : "Open pull request"}
          </button>
        </div>
      </div>
    </div>
  );
}
