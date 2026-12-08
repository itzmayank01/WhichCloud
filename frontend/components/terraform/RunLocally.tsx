"use client";

import { useState } from "react";
import { Icon } from "@iconify/react";

/**
 * How to actually run the thing, on your own machine.
 *
 * The product generated a complete Terraform project and then said nothing
 * about what to do with it. The one place the commands existed was the
 * README *inside* the ZIP -- which you can only read after downloading, and
 * the download is Pro-gated, so anyone deciding whether this product is for
 * them could not find out what using it would involve. The other route out
 * of this page, DeployPanel, runs plan and apply in the user's GitHub
 * Actions; that is the right answer for a team with a repo and the wrong
 * one for someone who wants to see it work in the next two minutes.
 *
 * So: the exact sequence, for the cloud and environment currently selected,
 * visible before you commit to anything. It mirrors what the generated
 * README says, because the generated project is what these commands run
 * against -- if the export's layout changes, `terraform_export.py::_readme`
 * and this list change together.
 */

type Cloud = "aws" | "gcp" | "azure";

/* Signing in to the provider is the step people get stuck on, and it is
   the one step that differs per cloud. Terraform picks these credentials up
   from the environment on its own -- there is nothing to paste into the
   project, which is also why WhichCloud never asks for them. */
const SIGN_IN: Record<Cloud, { command: string; note: string }> = {
  aws: {
    command: "aws sso login        # or: aws configure",
    note: "Terraform reads the AWS CLI's credentials. Nothing is stored in the project.",
  },
  gcp: {
    command: "gcloud auth application-default login",
    note: "Application Default Credentials. `gcloud auth login` alone is not enough for Terraform.",
  },
  azure: {
    command: "az login",
    note: "Terraform uses the Azure CLI's signed-in session. `az account set --subscription <id>` if you have more than one.",
  },
};

export function RunLocally({
  cloud,
  environment,
  projectName = "whichcloud-infra",
}: {
  cloud: Cloud;
  environment: "dev" | "prod";
  projectName?: string;
}) {
  const [copied, setCopied] = useState<string | null>(null);

  const signIn = SIGN_IN[cloud];
  const varFile = `-var-file=environments/${environment}.tfvars`;

  const steps: { title: string; command: string; note?: string }[] = [
    {
      title: "Sign in to your cloud",
      command: signIn.command,
      note: signIn.note,
    },
    {
      title: "Unpack the project",
      command: `unzip ${projectName}.zip -d ${projectName}\ncd ${projectName}`,
    },
    {
      title: "Fill in the secrets",
      command: "cp terraform.tfvars.example terraform.tfvars",
      note: "The example file lists every value the project needs. terraform.tfvars is gitignored — it is the one file you should never commit.",
    },
    {
      title: "Download the providers",
      command: "terraform init",
      note: "Creates .terraform/ and a lock file. Safe to re-run, changes nothing in your cloud.",
    },
    {
      title: "See exactly what it would create",
      command: `terraform plan ${varFile}`,
      note: "Read this before the next step. It is the complete list of what will be created, and nothing has been created yet.",
    },
    {
      title: "Create it",
      command: `terraform apply ${varFile}`,
      note: "This creates real resources and your provider starts billing for them. Terraform prints the plan again and waits for you to type yes.",
    },
    {
      title: "Tear it all down",
      command: `terraform destroy ${varFile}`,
      note: "Deletes everything this project created, so a trial run does not become a monthly bill you forgot about.",
    },
  ];

  /* The whole sequence, for the people who would rather paste once than
     seven times. Comments carry the step titles so the block still explains
     itself in a terminal. */
  const allCommands = steps
    .map((s) => `# ${s.title}\n${s.command}`)
    .join("\n\n");

  async function copy(text: string, key: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(key);
      setTimeout(() => setCopied((c) => (c === key ? null : c)), 1600);
    } catch {
      /* Clipboard access can be refused (insecure origin, denied
         permission). The commands are selectable text on the page either
         way, so there is nothing to recover -- just don't claim "Copied". */
    }
  }

  return (
    <div className="rounded-xl border border-line bg-surface">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3.5">
        <div>
          <h3 className="flex items-center gap-2 text-[14.5px] font-semibold text-ink">
            <Icon icon="mdi:console" className="h-4 w-4 text-accent" />
            Run it yourself
          </h3>
          <p className="mt-0.5 text-[12.5px] text-ink-3">
            Seven commands, on your machine, against your own{" "}
            {cloud === "aws" ? "AWS" : cloud === "gcp" ? "Google Cloud" : "Azure"}{" "}
            account. Nothing runs on WhichCloud.
          </p>
        </div>
        <button
          type="button"
          onClick={() => copy(allCommands, "__all__")}
          className="shrink-0 rounded-lg border border-line-strong bg-sunk px-3 py-1.5 text-[12.5px] font-medium text-ink-2 transition-colors hover:border-accent/50 hover:text-ink"
        >
          {copied === "__all__" ? "Copied all" : "Copy all"}
        </button>
      </div>

      <ol className="divide-y divide-line">
        {steps.map((step, i) => {
          const key = `${i}`;
          /* The two steps that cost money or delete things are marked. The
             rest are safe to run and re-run, and saying so is the point --
             someone who cannot tell `init` from `apply` will not run any of
             them. */
          const destructive = step.title === "Create it" || step.title === "Tear it all down";
          return (
            <li key={step.title} className="px-5 py-3.5">
              <div className="flex items-baseline gap-2.5">
                <span className="font-mono text-[11.5px] text-ink-3">
                  {String(i + 1).padStart(2, "0")}
                </span>
                <span className="text-[13.5px] font-medium text-ink">{step.title}</span>
                {destructive && (
                  <span className="rounded-full border border-caution/40 bg-caution-wash px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wide text-caution">
                    changes your cloud
                  </span>
                )}
              </div>

              <div className="group relative mt-2">
                <pre className="overflow-x-auto rounded-lg border border-line bg-sunk px-3 py-2.5 pr-20 font-mono text-[12.5px] leading-relaxed text-ink-2">
                  {step.command}
                </pre>
                <button
                  type="button"
                  onClick={() => copy(step.command, key)}
                  aria-label={`Copy: ${step.title}`}
                  className="absolute right-2 top-2 rounded border border-line-strong bg-surface px-2 py-1 font-mono text-[11px] text-ink-3 opacity-0 transition-opacity hover:text-ink focus-visible:opacity-100 group-hover:opacity-100"
                >
                  {copied === key ? "Copied" : "Copy"}
                </button>
              </div>

              {step.note && (
                <p className="mt-1.5 text-[12px] leading-relaxed text-ink-3">{step.note}</p>
              )}
            </li>
          );
        })}
      </ol>

      <div className="border-t border-line px-5 py-3 text-[12px] leading-relaxed text-ink-3">
        <strong className="font-medium text-ink-2">State lives in this folder.</strong>{" "}
        `terraform.tfstate` is written next to the project and is how Terraform
        knows what it already made. Keep it — losing it means Terraform no
        longer knows it owns those resources. For anything beyond a trial, move
        it to remote state, which is what the GitHub Actions route below sets up
        for you.
      </div>
    </div>
  );
}
