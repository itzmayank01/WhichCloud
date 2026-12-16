"use client";

import Link from "next/link";
import { CloudShellLink } from "@/components/ui/CloudShellLink";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { useAuth } from "@clerk/nextjs";
import { Icon } from "@iconify/react";
import { api } from "@/lib/api";
import { setStoredAccount } from "@/lib/connectedAccount";

export default function ConnectGcpPage() {
  const router = useRouter();
  const { getToken, userId } = useAuth();
  const [showModal, setShowModal] = useState(false);
  const [projectId, setProjectId] = useState("");
  const [datasetId, setDatasetId] = useState("");
  const [verifying, setVerifying] = useState(false);
  const [copiedSa, setCopiedSa] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");

  /* The deployment's own identity, from the backend. This was a hard-coded
     address belonging to nobody, so a customer who followed the page exactly
     granted access to an account WhichCloud does not hold. */
  const [serviceAccount, setServiceAccount] = useState("");
  const [setupProblem, setSetupProblem] = useState("");
  const [ownershipLabel, setOwnershipLabel] = useState("");

  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const token = await getToken();
        if (!token) return;
        const res = await api.connectionSetup("gcp", {}, token);
        if (!mounted) return;
        setServiceAccount(res.service_account_email ?? "");
        setSetupProblem(res.identity_problem ?? "");
        setOwnershipLabel(res.ownership_label ?? "");
      } catch (err) {
        if (mounted) {
          setSetupProblem(
            err instanceof Error
              ? `Could not load WhichCloud's service account: ${err.message}`
              : "Could not load WhichCloud's service account.",
          );
        }
      }
    })();
    return () => {
      mounted = false;
    };
  }, [getToken]);

  const sa = serviceAccount || "<WHICHCLOUD_SERVICE_ACCOUNT>";
  const grantCmd = `bq add-iam-policy-binding \\
  --member='serviceAccount:${sa}' \\
  --role='roles/bigquery.dataViewer' \\
  ${projectId.trim() || "<PROJECT_ID>"}:${datasetId.trim() || "<DATASET>"}

gcloud projects add-iam-policy-binding ${projectId.trim() || "<PROJECT_ID>"} \\
  --member='serviceAccount:${sa}' \\
  --role='roles/bigquery.jobUser'

# Marks the dataset as yours to connect
bq update --set_label ${ownershipLabel || "<YOUR_WHICHCLOUD_LABEL>"}:reader \\
  ${projectId.trim() || "<PROJECT_ID>"}:${datasetId.trim() || "<DATASET>"}`;
  const viewerCmd = `gcloud projects add-iam-policy-binding <PROJECT_TO_SCAN> \\
  --member='serviceAccount:${sa}' \\
  --role='roles/viewer'`;

  const handleVerify = async (e: React.FormEvent) => {
    e.preventDefault();
    setVerifying(true);
    setErrorMsg("");

    /* The project is the user's own. This used to fall back to a fixed
       project id and billing dataset, so a blank submit verified -- and then
       stored -- a project the user had never named. */
    if (!projectId.trim() || !datasetId.trim()) {
      setErrorMsg("Enter your own GCP project ID and billing export dataset.");
      setVerifying(false);
      return;
    }

    try {
      const token = await getToken();
      const res = await api.connectionVerify("gcp", {
        project_id: projectId,
        dataset: datasetId,
      }, token ?? undefined);

      if (res.ok) {
        const accId = res.account_id || projectId;
        setStoredAccount({
          ownerId: userId ?? undefined,
          provider: "gcp",
          id: accId,
          name: `Google Cloud project (${accId})`,
          region: "",
        });
        router.push(
          `/finops?provider=gcp&account_id=${encodeURIComponent(accId)}`
        );
      } else {
        setErrorMsg(res.message || "Failed to verify GCP project credentials.");
        setVerifying(false);
      }
    } catch (err) {
      // A failed verification must not read as a successful one.
      setErrorMsg(
        err instanceof Error
          ? `Could not reach the verification service: ${err.message}`
          : "Could not reach the verification service. Please try again.",
      );
      setVerifying(false);
    }
  };

  return (
    <main className="mx-auto flex w-full max-w-4xl flex-col px-6 py-12">
      {/* Breadcrumb & Header matching Screenshot 4 */}
      <div className="flex items-center justify-between border-b border-line pb-6">
        <div className="flex items-center gap-3.5">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-line bg-surface p-2 shadow-xs">
            <Icon icon="logos:google-cloud" width={28} height={28} />
          </div>
          <div>
            <div className="flex items-center gap-2 text-[12.5px] font-medium text-ink-3">
              <Link href="/connect" className="hover:text-ink">
                Onboarding
              </Link>
              <span>/</span>
              <span>Connect GCP</span>
            </div>
            <div className="flex items-center gap-2">
              <h2 className="text-[20px] font-bold text-ink">GCP</h2>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2.5">
          <Link
            href="/#provenance"
            className="rounded-lg border border-line bg-surface px-3 py-1.5 text-[13px] font-medium text-ink-2 hover:bg-sunk hover:text-ink"
          >
            Support
          </Link>
          <a
            href="https://cloud.google.com/billing/docs/how-to/export-data-bigquery"
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 rounded-lg border border-line bg-surface px-3 py-1.5 text-[13px] font-medium text-ink-2 hover:bg-sunk hover:text-ink"
          >
            Docs <Icon icon="mdi:arrow-top-right" className="h-3.5 w-3.5" />
          </a>
        </div>
      </div>

      <div className="mt-8">
        <h1 className="text-[26px] font-bold tracking-tight text-ink">
          Connect Your Account
        </h1>

        <div className="mt-4">
          <h3 className="text-[17px] font-semibold text-ink">Summary</h3>
          <p className="mt-1.5 text-[14.5px] leading-relaxed text-ink-2">
            WhichCloud integrates with your GCP account using a service account. During the integration workflow, you will grant this service account read access to your BigQuery billing dataset. This GCP service account is operated by WhichCloud and is the only link between GCP and WhichCloud. This set of IAM roles guarantees WhichCloud only has visibility to billing export data and nothing else.
          </p>
        </div>

        {/* Service account copy box */}
        <div className="mt-6">
          <p className="text-[13.5px] font-semibold text-ink">
            WhichCloud GCP Service Account
          </p>
          <div className="relative mt-2 flex items-center justify-between rounded-xl border border-line bg-canvas p-3.5">
            <code className="font-mono text-[13.5px] text-ink break-all">
              {serviceAccount || (setupProblem ? "Unavailable" : "Loading…")}
            </code>
            <button
              disabled={!serviceAccount}
              onClick={() => {
                navigator.clipboard.writeText(serviceAccount);
                setCopiedSa(true);
                setTimeout(() => setCopiedSa(false), 2000);
              }}
              className="rounded-md border border-line bg-surface p-1.5 text-ink-3 hover:text-ink"
              title="Copy to clipboard"
            >
              {copiedSa ? <span className="text-[11px] font-mono text-emerald-500">Copied!</span> : <Icon icon="mdi:content-copy" className="h-4 w-4" />}
            </button>
          </div>
          <p className="mt-2 text-[13px] text-ink-3">
            You will use the above service account in the steps below.
          </p>
          {setupProblem && (
            <div className="mt-3 rounded-lg border border-caution/40 bg-caution-wash p-3 text-[13.5px] text-caution">
              {setupProblem}
            </div>
          )}
        </div>

        {/* Prerequisite & steps */}
        <div className="mt-8">
          <h3 className="text-[18px] font-semibold text-ink">
            Prerequisite: Export Billing Data to BigQuery
          </h3>
          <p className="mt-1.5 text-[14px] leading-relaxed text-ink-2">
            If you have not exported billing data to BigQuery yet, follow the Google Cloud Billing documentation. Once you have set up Cloud Billing exports, you can continue with the steps below.
          </p>

          {/* Parity with the AWS page: a shell that is already signed in,
              rather than "install gcloud, then authenticate it". */}
          <div className="mt-3 flex flex-wrap items-center gap-2.5">
            <CloudShellLink
              href="https://shell.cloud.google.com"
              label="Google Cloud Shell"
            />
            <span className="text-[12.5px] text-ink-3">
              already signed in as you — gcloud is installed there, and no
              credentials are left on your machine
            </span>
          </div>

          <div className="mt-5 flex gap-3.5 rounded-xl border border-line bg-sunk p-4">
            <Icon icon="mdi:lightbulb-outline" className="h-5 w-5 shrink-0 text-amber-500 mt-0.5" />
            <p className="text-[13.5px] leading-relaxed text-ink-2">
              If your organization has multiple billing accounts, you will need to complete the instructions below for each account.
            </p>
          </div>
        </div>

        {/* Step 1 */}
        <div className="mt-8">
          <h3 className="text-[17px] font-semibold text-ink">
            Step 1: Add BigQuery Permissions
          </h3>
          <ol className="mt-3 space-y-2 text-[14px] leading-relaxed text-ink-2 list-decimal list-inside">
            <li>Navigate to <strong>BigQuery</strong> in the GCP Console. Ensure you are in the project set up for your billing data.</li>
            <li>In the <strong>Explorer</strong> panel, select the project to expand it.</li>
            <li>Select the vertical three dots (⋮) next to the dataset name, then click <strong>Share</strong>.</li>
            <li>On the right, click <strong>+ ADD PRINCIPAL</strong>.</li>
            <li>Under <strong>New principals</strong>, add your WhichCloud GCP service account.</li>
            <li>Attach the <strong>BigQuery Data Viewer</strong> role, and save the permission.</li>
            <li>In <strong>IAM</strong> for the same project, grant the service account <strong>BigQuery Job User</strong>. Data Viewer lets it read the table; Job User lets it run the query that reads it. Without it, every query is refused.</li>
            <li>
              Add the label <code className="font-mono text-[12.5px] text-ink">{ownershipLabel || "…"}</code> with value{" "}
              <code className="font-mono text-[12.5px] text-ink">reader</code> to the dataset (dataset details → Edit labels).
              The service account is shared by every WhichCloud customer, so the label is what shows this dataset is yours
              to connect. Only your dataset&apos;s admins can set it.
            </li>
          </ol>
          <p className="mt-3 text-[13.5px] text-ink-2">Or with the CLI:</p>
          <pre className="mt-2 overflow-x-auto rounded-xl border border-line bg-canvas p-4 font-mono text-[12.5px] text-ink">{grantCmd}</pre>
          <p className="mt-2 text-[13px] text-ink-3">
            Queries run as BigQuery jobs in your project and appear on its bill. Each reads only the last six months of the export.
          </p>
        </div>

        {/* Step 2 */}
        <div className="mt-8">
          <h3 className="text-[17px] font-semibold text-ink">
            Step 2 (optional): Find Idle Resources
          </h3>
          <ol className="mt-3 space-y-2 text-[14px] leading-relaxed text-ink-2 list-decimal list-inside">
            <li>Open the <strong>IAM Console</strong>.</li>
            <li>On the top left of the console, select your organization or project.</li>
            <li>In the center of the page, under Permissions, click <strong>+ GRANT ACCESS</strong>.</li>
            <li>Under <strong>Add principals</strong>, add the WhichCloud GCP service account displayed above.</li>
            <li>Under <strong>Assign roles</strong>, click Basic and select the <strong>Viewer</strong> role from the Roles list. Then click <strong>SAVE</strong>.</li>
          </ol>
          <p className="mt-3 text-[13.5px] text-ink-2">
            Costs work without this. With Viewer on a project, WhichCloud also finds unattached disks, unused static IPs and stopped VMs that still pay for storage there. Viewer reads configuration only. Per project:
          </p>
          <pre className="mt-2 overflow-x-auto rounded-xl border border-line bg-canvas p-4 font-mono text-[12.5px] text-ink">{viewerCmd}</pre>
        </div>

        {/* Add Project Info Button */}
        <div className="mt-8">
          <p className="text-[14px] text-ink-2">
            Click the <strong>Add Project Info</strong> button below, and add your project details.
          </p>

          <button
            type="button"
            onClick={() => setShowModal(true)}
            className="mt-4 inline-flex items-center gap-2 rounded-lg bg-[#6b21a8] px-5 py-2.5 text-[14px] font-semibold text-white shadow-xs hover:bg-[#581c87]"
          >
            Add Project Info
          </button>
        </div>
      </div>

      {/* Project Info Modal matching Screenshot 4 */}
      {showModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs">
          <div className="w-full max-w-lg rounded-2xl border border-line bg-surface p-6 shadow-2xl">
            <div className="flex items-center justify-between border-b border-line pb-4">
              <h3 className="text-[18px] font-bold text-ink">
                Google Cloud Project & Dataset Details
              </h3>
              <button
                onClick={() => setShowModal(false)}
                className="text-ink-3 hover:text-ink"
              >
                <Icon icon="mdi:close" className="h-5 w-5" />
              </button>
            </div>

            <form onSubmit={handleVerify} className="mt-5 space-y-4">
              <div>
                <label className="block text-[13px] font-medium text-ink-2">
                  GCP Project ID
                </label>
                <input
                  type="text"
                  placeholder="e.g. whichcloud-prod-123"
                  value={projectId}
                  onChange={(e) => setProjectId(e.target.value)}
                  className="mt-1.5 w-full rounded-lg border border-line bg-canvas px-3.5 py-2 font-mono text-[13px] text-ink placeholder:text-ink-3 outline-none focus:border-accent"
                />
              </div>

              <div>
                <label className="block text-[13px] font-medium text-ink-2">
                  BigQuery Billing Dataset ID
                </label>
                <input
                  type="text"
                  placeholder="e.g. gcp_billing_export"
                  value={datasetId}
                  onChange={(e) => setDatasetId(e.target.value)}
                  className="mt-1.5 w-full rounded-lg border border-line bg-canvas px-3.5 py-2 font-mono text-[13px] text-ink placeholder:text-ink-3 outline-none focus:border-accent"
                />
              </div>

              {errorMsg && (
                <div className="rounded-lg border border-caution/40 bg-caution-wash p-3 text-[13.5px] text-caution">
                  {errorMsg}
                </div>
              )}

              <div className="flex justify-end gap-3 pt-3">
                <button
                  type="button"
                  onClick={() => setShowModal(false)}
                  className="rounded-lg border border-line px-4 py-2 text-[13px] font-medium text-ink-2 hover:bg-sunk"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={verifying}
                  className="inline-flex items-center gap-2 rounded-lg bg-accent px-5 py-2 text-[13px] font-medium text-canvas hover:opacity-95 disabled:opacity-50"
                >
                  {verifying ? (
                    <>
                      <Icon icon="mdi:loading" className="h-4 w-4 animate-spin" />
                      Verifying...
                    </>
                  ) : (
                    "Save & Launch FinOps"
                  )}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </main>
  );
}
