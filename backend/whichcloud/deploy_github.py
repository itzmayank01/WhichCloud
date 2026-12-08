"""Plan and apply a generated project from the customer's own GitHub Actions.

Why GitHub rather than a runner of ours: running `terraform apply` here
would mean this server holding write access to every customer's cloud --
the opposite of the read-only connections the rest of the product is
built on -- and executing commands next to every other customer's data.
Here nothing runs on WhichCloud's side at all:

    * the project is committed to THEIR repository (a ZIP they push, or a
      pull request the GitHub App opens),
    * the workflow authenticates to THEIR cloud by OIDC -- a deploy role
      they create, trusting only that repository, with no key stored
      anywhere, ours or GitHub's,
    * state lives in THEIR bucket,
    * `plan` runs on every pull request, and `apply` runs only from the
      default branch, through a GitHub environment they can put required
      reviewers on, applying the exact plan file that was reviewed.

The workflow runs Terraform and nothing else: fmt, init, validate, plan,
apply, destroy. There is no free-form command input.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass

import httpx

from .connections.models import SetupStep

#: Pinned so a project generated today behaves the same next year. 1.10 is
#: the first release with S3-native state locking (`use_lockfile`), which
#: removes the DynamoDB table older S3 backends needed.
TERRAFORM_VERSION = "1.10.5"

#: The deploy environment `apply` and `destroy` run in. Required reviewers
#: are set on it in GitHub (Settings → Environments), which is what turns
#: "merged" into "merged and approved by a person".
DEPLOY_ENVIRONMENT = "production"

#: Values that end up inside the workflow YAML or a shell command. Every
#: one of them is an identifier (an ARN, a project id, a bucket name), so a
#: narrow alphabet loses nothing and rules out YAML or shell injection.
_SAFE = re.compile(r"^[A-Za-z0-9:/._@+=-]*$")
_DIRECTORY = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")
_SECRET_HINTS = ("password", "secret", "token", "private_key", "api_key")


class DeployError(ValueError):
    """Something the person can fix, said in their terms."""


@dataclass
class DeploySettings:
    provider: str
    environment: str = "dev"
    #: Where in the repository the project goes. "." is the repo root.
    directory: str = "."
    region: str = ""
    state_bucket: str = ""
    # AWS
    aws_role_arn: str = ""
    # GCP
    gcp_project_id: str = ""
    gcp_workload_identity_provider: str = ""
    gcp_service_account: str = ""
    # Azure
    azure_client_id: str = ""
    azure_tenant_id: str = ""
    azure_subscription_id: str = ""
    azure_state_resource_group: str = ""
    azure_state_storage_account: str = ""
    azure_state_container: str = "tfstate"

    def validate(self) -> None:
        if self.provider not in ("aws", "gcp", "azure"):
            raise DeployError(f"No deploy workflow for {self.provider!r}.")
        if self.environment not in ("dev", "prod"):
            raise DeployError("Environment must be dev or prod.")
        if self.directory != "." and (
            not _DIRECTORY.match(self.directory) or ".." in self.directory.split("/")
        ):
            raise DeployError(f"{self.directory!r} is not a usable folder in a repository.")
        for name, value in vars(self).items():
            if isinstance(value, str) and not _SAFE.match(value):
                raise DeployError(f"{name} contains characters an identifier cannot have.")


def _slug(directory: str, environment: str) -> str:
    """Names the workflow file, its artifact and its concurrency group, so
    two projects in one repository never share state or cancel each other."""
    return re.sub(r"[^a-z0-9]+", "-", f"{directory}-{environment}".lower()).strip("-") or "root"


def _or_var(value: str, name: str) -> str:
    """The value itself (identifiers are not secrets), or a repository
    variable to set later if it was left blank."""
    return value if value else "${{ vars.%s }}" % name


# ── what the project needs from CI ──────────────────────────────────────


def required_variables(files: dict[str, str], environment: str = "") -> list[tuple[str, bool]]:
    """(name, is_secret) for every variable with no default.

    `terraform plan` in CI cannot prompt, so each of these has to arrive as
    a TF_VAR_ environment variable. Read from the files actually being
    committed -- including the person's own edits -- not from a list of
    what the generator usually emits. A variable the environment's tfvars
    file assigns is not asked for: the plan step passes that file.
    """
    import hcl2

    assigned: set[str] = set()
    tfvars = files.get(f"environments/{environment}.tfvars") if environment else None
    if tfvars:
        try:
            assigned = set(hcl2.load(io.StringIO(tfvars)))
        except Exception:
            pass  # unparseable: ask for everything rather than guess
    found: dict[str, bool] = {}
    for path, content in files.items():
        if not path.endswith(".tf") or "/" in path:
            continue  # root module variables only; modules get theirs passed in
        try:
            parsed = hcl2.load(io.StringIO(content))
        except Exception:
            continue  # `terraform validate` in the workflow will say why
        for block in parsed.get("variable", []):
            for raw_name, spec in block.items():
                name = raw_name.strip('"')
                if "default" not in (spec or {}) and name not in assigned:
                    sensitive = bool((spec or {}).get("sensitive")) or any(
                        h in name.lower() for h in _SECRET_HINTS
                    )
                    found[name] = sensitive
    return sorted(found.items())


_BACKEND = re.compile(r'^\s*backend\s+"', re.MULTILINE)


def _with_backend(files: dict[str, str], provider: str) -> dict[str, str]:
    """`files` plus backend.tf -- unless a root file already declares a
    backend, since two would stop `terraform init` outright."""
    out = dict(files)
    if not any(
        path.endswith(".tf") and "/" not in path and _BACKEND.search(content)
        for path, content in files.items()
    ):
        out.setdefault("backend.tf", backend_tf(provider))
    return out


def backend_tf(provider: str) -> str:
    """A partial backend: the kind is fixed here, the location is passed
    to `terraform init` by the workflow, so nothing account-specific is
    committed and a local `terraform init -backend=false` still works."""
    kind = {"aws": "s3", "gcp": "gcs", "azure": "azurerm"}[provider]
    return (
        "# Remote state, configured by the WhichCloud workflow at `terraform init`.\n"
        "# Locally: terraform init -backend=false (or pass the same -backend-config).\n"
        f'terraform {{\n  backend "{kind}" {{}}\n}}\n'
    )


def _auth_steps(s: DeploySettings) -> str:
    if s.provider == "aws":
        return f"""      - name: Authenticate to AWS (OIDC, no stored keys)
        uses: aws-actions/configure-aws-credentials@v4
        with:
          role-to-assume: {_or_var(s.aws_role_arn, "AWS_ROLE_ARN")}
          aws-region: {_or_var(s.region, "AWS_REGION")}
"""
    if s.provider == "gcp":
        return f"""      - name: Authenticate to Google Cloud (Workload Identity, no stored keys)
        uses: google-github-actions/auth@v2
        with:
          workload_identity_provider: {_or_var(s.gcp_workload_identity_provider, "GCP_WORKLOAD_IDENTITY_PROVIDER")}
          service_account: {_or_var(s.gcp_service_account, "GCP_SERVICE_ACCOUNT")}
"""
    return f"""      - name: Authenticate to Azure (OIDC, no stored secret)
        uses: azure/login@v2
        with:
          client-id: {_or_var(s.azure_client_id, "AZURE_CLIENT_ID")}
          tenant-id: {_or_var(s.azure_tenant_id, "AZURE_TENANT_ID")}
          subscription-id: {_or_var(s.azure_subscription_id, "AZURE_SUBSCRIPTION_ID")}
"""


def _init_command(s: DeploySettings, state_key: str) -> str:
    bucket = _or_var(s.state_bucket, "TF_STATE_BUCKET")
    if s.provider == "aws":
        flags = [
            f'-backend-config="bucket={bucket}"',
            f'-backend-config="key={state_key}/terraform.tfstate"',
            f'-backend-config="region={_or_var(s.region, "AWS_REGION")}"',
            '-backend-config="use_lockfile=true"',
        ]
    elif s.provider == "gcp":
        flags = [f'-backend-config="bucket={bucket}"', f'-backend-config="prefix={state_key}"']
    else:
        flags = [
            f'-backend-config="resource_group_name={_or_var(s.azure_state_resource_group, "TF_STATE_RESOURCE_GROUP")}"',
            f'-backend-config="storage_account_name={_or_var(s.azure_state_storage_account, "TF_STATE_STORAGE_ACCOUNT")}"',
            f'-backend-config="container_name={_or_var(s.azure_state_container, "TF_STATE_CONTAINER")}"',
            f'-backend-config="key={state_key}.tfstate"',
            '-backend-config="use_oidc=true"',
        ]
    return "terraform init -input=false \\\n            " + " \\\n            ".join(flags)


def workflow_yaml(s: DeploySettings, required: list[tuple[str, bool]]) -> str:
    """The GitHub Actions workflow. Terraform commands only."""
    s.validate()
    workdir = s.directory
    state_key = f"whichcloud/{'root' if workdir == '.' else workdir}/{s.environment}"
    slug = _slug(workdir, s.environment)
    paths = "**" if workdir == "." else f"{workdir}/**"
    prefix = "" if workdir == "." else workdir + "/"

    env_lines = []
    for name, secret in required:
        source = "secrets" if secret else "vars"
        env_lines.append(f"  TF_VAR_{name}: ${{{{ {source}.TF_VAR_{name} }}}}")
    if s.provider == "gcp" and s.gcp_project_id:
        # Known, and not a secret: set it here rather than asking for it.
        env_lines = [line for line in env_lines if not line.startswith("  TF_VAR_project_id:")]
        env_lines.append(f"  TF_VAR_project_id: {s.gcp_project_id}")
        required = [(n, secret) for n, secret in required if n != "project_id"]
    if s.provider == "azure":
        env_lines += [
            "  ARM_USE_OIDC: \"true\"",
            f"  ARM_CLIENT_ID: {_or_var(s.azure_client_id, 'AZURE_CLIENT_ID')}",
            f"  ARM_TENANT_ID: {_or_var(s.azure_tenant_id, 'AZURE_TENANT_ID')}",
            f"  ARM_SUBSCRIPTION_ID: {_or_var(s.azure_subscription_id, 'AZURE_SUBSCRIPTION_ID')}",
        ]
    env_block = "\n".join(env_lines) if env_lines else "  TF_IN_AUTOMATION: \"true\""
    if env_lines:
        env_block += "\n  TF_IN_AUTOMATION: \"true\""

    checks = "\n".join(
        f'            [ -n "$TF_VAR_{name}" ] || missing="$missing {"secret" if secret else "variable"} TF_VAR_{name},"'
        for name, secret in required
    ) or "            :"

    var_file = f"environments/{s.environment}.tfvars"
    auth = _auth_steps(s)
    init = _init_command(s, state_key)

    checkout = "      - uses: actions/checkout@v4\n"
    setup = f"""{auth}      - uses: hashicorp/setup-terraform@v3
        with:
          terraform_version: {TERRAFORM_VERSION}
          terraform_wrapper: false
      - name: terraform init
        run: |
          {init}
"""

    return f"""# Generated by WhichCloud. Plans on every pull request; applies only from
# the default branch, after approval on the "{DEPLOY_ENVIRONMENT}" environment
# (Settings -> Environments -> {DEPLOY_ENVIRONMENT} -> Required reviewers).
# Runs Terraform commands only.
name: "WhichCloud Terraform ({workdir} / {s.environment})"

on:
  pull_request:
    paths: ["{paths}", ".github/workflows/whichcloud-{slug}.yml"]
  push:
    branches: [main, master]
    paths: ["{paths}", ".github/workflows/whichcloud-{slug}.yml"]
  workflow_dispatch:
    inputs:
      command:
        description: "Terraform command"
        type: choice
        options: [plan, apply, destroy]
        default: plan

permissions:
  id-token: write      # OIDC to the cloud; no stored credentials
  contents: read

# One run per branch at a time. A newer push to a pull request replaces its
# older plan; runs on the default branch queue and are never cancelled, so
# a merge is never silently skipped. Different branches still meet at the
# state lock, which plan and apply wait on (-lock-timeout) rather than fail.
concurrency:
  group: whichcloud-{slug}-${{{{ github.ref }}}}
  cancel-in-progress: ${{{{ github.event_name == 'pull_request' }}}}

env:
{env_block}

defaults:
  run:
    working-directory: {workdir}

jobs:
  plan:
    runs-on: ubuntu-latest
    steps:
{checkout}      - name: Check required inputs
        run: |
          missing=""
{checks}
          if [ -n "$missing" ]; then
            echo "::error::Set these in Settings -> Secrets and variables -> Actions:$missing"
            exit 1
          fi
{setup}      - name: terraform fmt
        # A warning, not a failure: formatting is worth knowing about and
        # never worth blocking a plan over.
        run: terraform fmt -check -recursive || echo "::warning::Run terraform fmt -recursive to tidy formatting."
      - name: terraform validate
        run: terraform validate -no-color
      - name: terraform plan
        run: |
          VAR_FILE=""
          [ -f "{var_file}" ] && VAR_FILE="-var-file={var_file}"
          DESTROY=""
          [ "${{{{ github.event.inputs.command }}}}" = "destroy" ] && DESTROY="-destroy"
          terraform plan -input=false -no-color -lock-timeout=5m $DESTROY $VAR_FILE -out=tfplan
          # Through a file, not a pipe: under the runner's pipefail, `head`
          # closing the pipe early would fail the step on a large plan.
          terraform show -no-color tfplan > plan.full
          head -c 60000 plan.full > plan.txt
          {{ echo '### Terraform plan'; echo '```'; cat plan.txt; echo '```'; }} >> "$GITHUB_STEP_SUMMARY"
      - uses: actions/upload-artifact@v4
        with:
          name: tfplan-{slug}
          # The lock file travels with the plan, so apply initialises the
          # exact provider builds the plan was made with.
          path: |
            {prefix}tfplan
            {prefix}.terraform.lock.hcl
          include-hidden-files: true
          retention-days: 5

  apply:
    needs: plan
    if: >-
      (github.event_name == 'push') ||
      (github.event_name == 'workflow_dispatch' &&
       (github.event.inputs.command == 'apply' || github.event.inputs.command == 'destroy'))
    runs-on: ubuntu-latest
    environment: {DEPLOY_ENVIRONMENT}
    steps:
{checkout}      - uses: actions/download-artifact@v4
        with:
          name: tfplan-{slug}
          path: {workdir}
{setup}      - name: terraform apply (the reviewed plan, nothing else)
        run: terraform apply -input=false -no-color -lock-timeout=5m tfplan
"""


_INPUT = re.compile(r"\$\{\{\s*(secrets|vars)\.([A-Za-z0-9_]+)\s*\}\}")


def repository_inputs(workflow: str) -> list[dict[str, str]]:
    """Every secret and repository variable `workflow` reads, in order:
    what the person still has to set in Settings -> Secrets and variables.
    Read from the workflow itself, so it cannot drift from what runs."""
    seen: dict[str, str] = {}
    for kind, name in _INPUT.findall(workflow):
        seen.setdefault(name, "secret" if kind == "secrets" else "variable")
    return [{"name": name, "kind": kind} for name, kind in seen.items()]


def with_ci(files: dict[str, str], provider: str, environment: str) -> dict[str, str]:
    """`files` plus the workflow and backend, for a project at the repo root.

    The ZIP's version: every identifier is left as a repository variable,
    since nothing about the person's account is known here.
    """
    provider = (provider or "aws").lower()
    if provider not in ("aws", "gcp", "azure"):
        return dict(files)
    settings = DeploySettings(provider=provider, environment=environment)
    out = _with_backend(files, provider)
    out[f".github/workflows/whichcloud-{_slug('.', environment)}.yml"] = workflow_yaml(
        settings, required_variables(files, environment)
    )
    return out


def repository_files(files: dict[str, str], settings: DeploySettings) -> dict[str, str]:
    """The project placed at `settings.directory`, plus the workflow."""
    settings.validate()
    project = _with_backend(files, settings.provider)
    prefix = "" if settings.directory == "." else settings.directory + "/"
    out = {prefix + path: content for path, content in project.items()}
    out[f".github/workflows/whichcloud-{_slug(settings.directory, settings.environment)}.yml"] = workflow_yaml(
        settings, required_variables(files, settings.environment)
    )
    return out


# ── what the person sets up once, in their own account ──────────────────


def setup_steps(settings: DeploySettings, repo: str) -> list[SetupStep]:
    """The deploy identity and state bucket, as commands to paste.

    This identity can CHANGE their infrastructure, unlike the read-only
    connection elsewhere in WhichCloud -- so it is theirs, trusts only this
    one repository, and WhichCloud never holds it.
    """
    repo = repo or "<owner>/<repo>"
    region = settings.region or "<region>"
    bucket = settings.state_bucket or "<state-bucket>"
    steps: list[SetupStep] = []

    if settings.provider == "aws":
        steps.append(SetupStep(
            title="Let GitHub Actions sign in to AWS (once per account)",
            body="Registers GitHub's OIDC issuer. Skip if your account already has it.",
            snippet=(
                "aws iam create-open-id-connect-provider \\\n"
                "  --url https://token.actions.githubusercontent.com \\\n"
                "  --client-id-list sts.amazonaws.com"
            ),
            language="bash",
        ))
        steps.append(SetupStep(
            title="Create the deploy role, trusted by this repository only",
            body=(
                "This role can create and change resources -- that is what apply needs. "
                "It trusts nothing but workflows in this repository. Narrow "
                "AdministratorAccess to the services the project uses once it works."
            ),
            snippet=(
                "ACCOUNT=$(aws sts get-caller-identity --query Account --output text)\n"
                "cat > trust.json <<EOF\n"
                '{"Version":"2012-10-17","Statement":[{"Effect":"Allow",\n'
                ' "Principal":{"Federated":"arn:aws:iam::$ACCOUNT:oidc-provider/token.actions.githubusercontent.com"},\n'
                ' "Action":"sts:AssumeRoleWithWebIdentity",\n'
                ' "Condition":{"StringEquals":{"token.actions.githubusercontent.com:aud":"sts.amazonaws.com"},\n'
                f'  "StringLike":{{"token.actions.githubusercontent.com:sub":"repo:{repo}:*"}}}}}}]}}\n'
                "EOF\n"
                "aws iam create-role --role-name WhichCloudDeploy --assume-role-policy-document file://trust.json\n"
                "aws iam attach-role-policy --role-name WhichCloudDeploy \\\n"
                "  --policy-arn arn:aws:iam::aws:policy/AdministratorAccess"
            ),
            language="bash",
        ))
        steps.append(SetupStep(
            title="Create the state bucket",
            body="Terraform's record of what it built. Versioned, so a bad apply can be rolled back.",
            snippet=(
                # us-east-1 is the one region that refuses a LocationConstraint.
                (f"aws s3api create-bucket --bucket {bucket} --region us-east-1\n"
                 if region == "us-east-1" else
                 f"aws s3api create-bucket --bucket {bucket} --region {region} \\\n"
                 f"  --create-bucket-configuration LocationConstraint={region}\n")
                + f"aws s3api put-bucket-versioning --bucket {bucket} \\\n"
                "  --versioning-configuration Status=Enabled"
            ),
            language="bash",
        ))
    elif settings.provider == "gcp":
        project = settings.gcp_project_id or "<project-id>"
        steps.append(SetupStep(
            title="Let GitHub Actions sign in to Google Cloud",
            body="A workload identity pool that trusts this repository only, and a deploy service account it may act as.",
            snippet=(
                f"PROJECT={project}\n"
                "NUMBER=$(gcloud projects describe $PROJECT --format='value(projectNumber)')\n"
                "gcloud iam workload-identity-pools create github --project=$PROJECT --location=global\n"
                "gcloud iam workload-identity-pools providers create-oidc github \\\n"
                "  --project=$PROJECT --location=global --workload-identity-pool=github \\\n"
                "  --issuer-uri=https://token.actions.githubusercontent.com \\\n"
                "  --attribute-mapping=google.subject=assertion.sub,attribute.repository=assertion.repository \\\n"
                f"  --attribute-condition=\"assertion.repository=='{repo}'\"\n"
                "gcloud iam service-accounts create whichcloud-deploy --project=$PROJECT\n"
                "gcloud projects add-iam-policy-binding $PROJECT \\\n"
                "  --member=serviceAccount:whichcloud-deploy@$PROJECT.iam.gserviceaccount.com --role=roles/editor\n"
                "gcloud iam service-accounts add-iam-policy-binding \\\n"
                "  whichcloud-deploy@$PROJECT.iam.gserviceaccount.com --project=$PROJECT \\\n"
                "  --role=roles/iam.workloadIdentityUser \\\n"
                f"  --member=principalSet://iam.googleapis.com/projects/$NUMBER/locations/global/workloadIdentityPools/github/attribute.repository/{repo}"
            ),
            language="bash",
        ))
        steps.append(SetupStep(
            title="Create the state bucket",
            body="Versioned, so a bad apply can be rolled back.",
            snippet=(
                f"gcloud storage buckets create gs://{bucket} --project={project} --location={region}\n"
                f"gcloud storage buckets update gs://{bucket} --versioning"
            ),
            language="bash",
        ))
    else:
        sub = settings.azure_subscription_id or "<subscription-id>"
        steps.append(SetupStep(
            title="Create the deploy identity, trusted by this repository only",
            body=(
                "An app registration with federated credentials for this repository's pull requests, "
                "its default branch and its approved applies. No client secret is created."
            ),
            snippet=(
                'APP=$(az ad app create --display-name whichcloud-deploy --query appId -o tsv)\n'
                "az ad sp create --id $APP\n"
                f'az role assignment create --assignee $APP --role Contributor --scope /subscriptions/{sub}\n'
                "az ad app federated-credential create --id $APP --parameters '{\n"
                '  "name": "github-main", "issuer": "https://token.actions.githubusercontent.com",\n'
                f'  "subject": "repo:{repo}:environment:{DEPLOY_ENVIRONMENT}",\n'
                '  "audiences": ["api://AzureADTokenExchange"]}\'\n'
                "az ad app federated-credential create --id $APP --parameters '{\n"
                '  "name": "github-pr", "issuer": "https://token.actions.githubusercontent.com",\n'
                f'  "subject": "repo:{repo}:pull_request",\n'
                '  "audiences": ["api://AzureADTokenExchange"]}\'\n'
                "# The plan that runs after a merge, or from Run workflow, signs in as\n"
                "# the branch. Use your default branch's name if it is not main.\n"
                "az ad app federated-credential create --id $APP --parameters '{\n"
                '  "name": "github-branch", "issuer": "https://token.actions.githubusercontent.com",\n'
                f'  "subject": "repo:{repo}:ref:refs/heads/main",\n'
                '  "audiences": ["api://AzureADTokenExchange"]}\'\n'
                "echo \"client id: $APP\""
            ),
            language="bash",
        ))
        steps.append(SetupStep(
            title="Create the state storage",
            body="A storage account and container for Terraform state.",
            snippet=(
                f"az group create -n {settings.azure_state_resource_group or 'tfstate-rg'} -l {region}\n"
                f"az storage account create -n {settings.azure_state_storage_account or '<uniquename>'} "
                f"-g {settings.azure_state_resource_group or 'tfstate-rg'} --sku Standard_LRS\n"
                f"az storage container create -n {settings.azure_state_container or 'tfstate'} "
                f"--account-name {settings.azure_state_storage_account or '<uniquename>'} --auth-mode login"
            ),
            language="bash",
        ))

    steps.append(SetupStep(
        title="Require approval before apply",
        body=(
            f"In the repository: Settings → Environments → New environment “{DEPLOY_ENVIRONMENT}” → "
            "Required reviewers. Every apply and destroy then waits for one of them to approve "
            "the plan shown in the run summary."
        ),
    ))
    return steps


# ── the pull request ─────────────────────────────────────────────────────

_API = "https://api.github.com"
_TIMEOUT = 30.0

_PERMISSIONS_HELP = (
    "WhichCloud's GitHub App can read this repository but not write to it. "
    "Opening a pull request needs the App's Contents, Pull requests and "
    "Workflows permissions set to Read & write, accepted on your "
    "installation (GitHub → Settings → Applications → WhichCloud). Until "
    "then, Download ZIP includes the same workflow -- commit the folder and "
    "push it yourself."
)


def _gh(client: httpx.Client, method: str, url: str, token: str, what: str, **kw) -> dict:
    resp = client.request(
        method, f"{_API}{url}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        **kw,
    )
    if resp.status_code in (403, 404) and method != "GET":
        raise DeployError(_PERMISSIONS_HELP)
    if resp.status_code == 422 and "workflow" in resp.text.lower():
        raise DeployError(_PERMISSIONS_HELP)
    if resp.status_code >= 400:
        try:
            message = resp.json().get("message", "")
        except Exception:
            message = resp.text[:200]
        raise DeployError(f"GitHub refused while {what}: {message or resp.status_code}")
    return resp.json() if resp.content else {}


def open_pull_request(
    token: str,
    repo: str,
    files: dict[str, str],
    branch: str,
    title: str,
    body: str,
) -> dict:
    """Commit `files` on a new branch off the default branch, open a PR.

    The Git Data API rather than one contents call per file: one commit,
    however many files, so the PR's checks run once on the whole project.
    """
    if not re.match(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$", repo or ""):
        raise DeployError(f"{repo!r} is not an owner/name repository.")
    if not re.match(r"^[A-Za-z0-9._/-]+$", branch) or ".." in branch:
        raise DeployError(f"{branch!r} is not a usable branch name.")

    with httpx.Client(timeout=_TIMEOUT) as client:
        info = _gh(client, "GET", f"/repos/{repo}", token, "reading the repository")
        base = info.get("default_branch") or "main"
        ref = _gh(client, "GET", f"/repos/{repo}/git/ref/heads/{base}", token, "reading the default branch")
        base_sha = ref["object"]["sha"]
        commit = _gh(client, "GET", f"/repos/{repo}/git/commits/{base_sha}", token, "reading the base commit")
        tree = _gh(client, "POST", f"/repos/{repo}/git/trees", token, "writing files", json={
            "base_tree": commit["tree"]["sha"],
            "tree": [
                {"path": path, "mode": "100644", "type": "blob", "content": content}
                for path, content in sorted(files.items())
            ],
        })
        new_commit = _gh(client, "POST", f"/repos/{repo}/git/commits", token, "committing", json={
            "message": title,
            "tree": tree["sha"],
            "parents": [base_sha],
        })
        name = branch
        for attempt in range(1, 6):
            resp = client.post(
                f"{_API}/repos/{repo}/git/refs",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                json={"ref": f"refs/heads/{name}", "sha": new_commit["sha"]},
            )
            if resp.status_code == 422 and "already exists" in resp.text:
                name = f"{branch}-{attempt + 1}"
                continue
            if resp.status_code in (403, 404):
                raise DeployError(_PERMISSIONS_HELP)
            if resp.status_code >= 400:
                raise DeployError(f"GitHub refused the branch: {resp.text[:200]}")
            break
        else:
            raise DeployError(f"Branches {branch} to {branch}-5 all exist already.")
        pr = _gh(client, "POST", f"/repos/{repo}/pulls", token, "opening the pull request", json={
            "title": title, "head": name, "base": base, "body": body,
        })
    return {"url": pr.get("html_url", ""), "number": pr.get("number"), "branch": name, "base": base}
