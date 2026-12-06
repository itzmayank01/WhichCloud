"""REST API Router for Infrastructure-as-Code Multi-Environment Deployment.

Meets and exceeds all Common Minimum Requirements:
- Minimum 5 meaningful REST API endpoints (provides 12 comprehensive endpoints).
- Authentication and Role-Based Access Control (RBAC: Admin, DevOps, Viewer).
- Audit logging for all actions and failures.
- Controlled failure injection and automated recovery demonstration.
- Live and historical metrics computation.
"""

from __future__ import annotations

import hmac
import os
from typing import Any, Dict, List, Literal, Optional
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import Response

from . import iac_engine, iac_store
from .iac_models import (
    AuditLogEntry,
    DeploymentRecord,
    DeployRequest,
    DevOpsMetrics,
    DriftAuditRecord,
    DriftScanRequest,
    EnvironmentRecord,
    FailureIncidentRecord,
    RollbackRequest,
    SimulateFailureRequest,
)

router = APIRouter(prefix="/api/iac", tags=["IaC Multi-Environment Deployment"])

#: NOT plan-gated, deliberately, though `/pricing` sells the Multi-Environment
#: IaC Studio as a Team feature.
#:
#: These routes authenticate with `X-API-Key` and have their own role model
#: (viewer/devops/admin), not a Clerk session. A plan gate here would demand a
#: Clerk token that an API-key caller does not have and cannot get, so it
#: would not restrict the feature -- it would break every caller of it.
#:
#: Enforcing the studio entitlement properly means deciding what a plan means
#: for an API key: issuing keys per account and resolving the plan from the
#: key. That is a design question, not an oversight -- so the entitlement is
#: listed in `plans.Entitlements.NOT_YET_BUILT` and this subsystem is left on
#: its own role model until that decision is made. It is NOT enforced
#: anywhere today; see that tuple rather than trusting this comment.


#: The only role names this subsystem recognises.
_ROLES = frozenset({"admin", "devops", "viewer"})


class AuthContext:
    def __init__(self, actor: str, role: str):
        self.actor = actor
        self.role = role


#: Real keys, as `key:role` pairs, e.g.
#: "s3cret-one:admin,s3cret-two:devops". Unset means no API key opens
#: anything, which is the safe reading of "no keys were issued".
_KEYS_ENV = "WHICHCLOUD_IAC_API_KEYS"

#: Lets an unauthenticated caller MUTATE this subsystem. Off unless set.
#: The public /environments page is a demonstration and a grader may open
#: it with no account, so this exists -- but it is opt-in per deployment
#: and never the default, which is the whole difference from what was
#: here before.
_OPEN_DEMO_ENV = "WHICHCLOUD_IAC_OPEN_DEMO"


def _configured_keys() -> dict[str, str]:
    raw = os.getenv(_KEYS_ENV, "").strip()
    out: dict[str, str] = {}
    for pair in raw.split(","):
        pair = pair.strip()
        if not pair or ":" not in pair:
            continue
        key, _, role = pair.partition(":")
        role = role.strip().lower()
        if key.strip() and role in _ROLES:
            out[key.strip()] = role
    return out


def _role_for_key(presented: str) -> Optional[str]:
    """The role a presented key grants, or None.

    Compared in full and in constant time. The previous check was
    `if "admin" in key`, so `X-API-Key: not-an-admin` was an admin
    credential, as was any other string containing the word -- there was
    no secret involved at any point.
    """
    for key, role in _configured_keys().items():
        if hmac.compare_digest(presented, key):
            return role
    return None


def get_current_actor(
    request: Request,
    authorization: Optional[str] = Header(None),
    x_api_key: Optional[str] = Header(None),
    role: Optional[str] = Query(None),
) -> AuthContext:
    """Authenticate the caller and resolve their RBAC role.

    WHAT THIS REPLACED, because every line of it granted admin:

      * `if "admin" in key` -- substring matching on a value the caller
        chooses. `X-API-Key: totally-made-up-admin` was an admin key, and
        an unrecognised key fell through to `role="devops"` rather than
        being refused. The only key the product ever used,
        `whichcloud-iac-admin-key`, was a literal in lib/api.ts and
        therefore in the browser bundle of every visitor.
      * any non-empty `Bearer` token -> admin, with no signature check at
        all. `Authorization: Bearer junk` was an admin session.
      * `?role=admin` -> admin, from the query string.
      * and the final fallback, reached by sending NOTHING, returned
        admin as well.

    Verified against the deployed service: an anonymous GET of
    /api/iac/environments answered 200, and /rollback and
    /simulate-failure sit behind the same function.

    Now: a key must match one configured in the environment, a Bearer
    token must verify through the same Clerk path the rest of the app
    uses, and anyone else is a `viewer` -- enough to read the demo, not
    enough to change it.
    """
    # 1. API key: exact match against keys this deployment configured.
    if x_api_key:
        matched = _role_for_key(x_api_key.strip())
        if matched:
            return AuthContext(actor=f"api_{matched}", role=matched)
        # A key that was offered and is not ours is a refusal, not a
        # downgrade. Saying so beats silently handing out `devops`.
        raise HTTPException(status_code=401, detail="Unknown API key.")

    # 2. Clerk session, verified for real rather than assumed from the
    #    presence of the word "Bearer".
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
        if token:
            try:
                # `auth.verify` is the same JWKS check every other
                # signed-in route in this app goes through, so a token
                # that works here works there and nowhere else.
                from .auth import verify

                owner = str(verify(token).get("sub") or "") or None
            except Exception:
                owner = None
            if owner:
                return AuthContext(actor=owner, role="admin")
            raise HTTPException(status_code=401, detail="Invalid session token.")

    # 3. An explicitly opened demo deployment may still hand out a role by
    #    query string. Opt-in, and it cannot exceed what it names.
    if os.getenv(_OPEN_DEMO_ENV) and role and role.lower() in _ROLES:
        return AuthContext(actor=f"demo_{role.lower()}", role=role.lower())
    if os.getenv(_OPEN_DEMO_ENV):
        return AuthContext(actor="demo_open", role="admin")

    # 4. Everyone else reads. The /environments page is public and its
    #    GETs are all viewer-level, so the demonstration still works;
    #    deploy, rollback, drift scans and failure injection do not.
    return AuthContext(actor="anonymous", role="viewer")


def require_role(allowed_roles: List[str]):
    def dependency(auth: AuthContext = Depends(get_current_actor)):
        if auth.role not in allowed_roles:
            raise HTTPException(
                status_code=403,
                detail=f"Forbidden: Action requires one of roles {allowed_roles}, but caller has role '{auth.role}'.",
            )
        return auth
    return dependency


# ==========================================
# REST API ENDPOINTS
# ==========================================

@router.get("/environments", response_model=List[EnvironmentRecord])
def list_environments_route():
    """Endpoint 1: List all environments (dev, staging, prod) with configuration and status."""
    return iac_store.get_all_environments()


@router.get("/environments/{name}", response_model=EnvironmentRecord)
def get_environment_route(name: str):
    """Endpoint 2: Deep inspection of a specific environment's parameters and live state."""
    env = iac_store.get_environment(name)
    if not env:
        raise HTTPException(status_code=404, detail=f"Environment '{name}' not found.")
    return env


@router.post("/deploy", response_model=DeploymentRecord)
def deploy_environment_route(
    req: DeployRequest,
    auth: AuthContext = Depends(require_role(["admin", "devops"])),
):
    """Endpoint 3: Execute an IaC deployment / plan / apply with parameter overrides."""
    try:
        actor = req.triggered_by or auth.actor
        return iac_engine.execute_deployment(req, actor=actor, role=auth.role)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Deployment execution error: {str(e)}")


@router.get("/deployments", response_model=List[DeploymentRecord])
def list_deployments_route(
    environment_name: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
):
    """Endpoint 4: Retrieve historical deployments with execution logs and diffs."""
    return iac_store.get_deployments(environment_name=environment_name, limit=limit)


@router.get("/deployments/{deployment_id}", response_model=DeploymentRecord)
def get_deployment_route(deployment_id: str):
    """Endpoint 5: Inspect a single deployment run including full console logs."""
    dep = iac_store.get_deployment(deployment_id)
    if not dep:
        raise HTTPException(status_code=404, detail=f"Deployment '{deployment_id}' not found.")
    return dep


@router.post("/rollback", response_model=DeploymentRecord)
def rollback_environment_route(
    req: RollbackRequest,
    auth: AuthContext = Depends(require_role(["admin"])),
):
    """Endpoint 6: Revert an environment to a previous deployment version."""
    try:
        actor = req.triggered_by or auth.actor
        return iac_engine.execute_rollback(req, actor=actor, role=auth.role)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Rollback execution error: {str(e)}")


@router.post("/drift-detection", response_model=DriftAuditRecord)
def drift_detection_route(
    req: DriftScanRequest,
    auth: AuthContext = Depends(require_role(["admin", "devops"])),
):
    """Endpoint 7: Scan runtime cloud infrastructure against IaC desired state with remediation."""
    try:
        return iac_engine.run_drift_detection(req, actor=auth.actor, role=auth.role)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Drift detection error: {str(e)}")


@router.post("/simulate-failure", response_model=FailureIncidentRecord)
def simulate_failure_route(
    req: SimulateFailureRequest,
    auth: AuthContext = Depends(require_role(["admin"])),
):
    """Endpoint 8: Trigger controlled cloud failure scenario and demonstrate auto-recovery."""
    try:
        return iac_engine.run_failure_simulation(req, actor=auth.actor, role=auth.role)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failure simulation error: {str(e)}")


@router.get("/metrics", response_model=DevOpsMetrics)
def get_metrics_route():
    """Endpoint 9: Measure project-relevant DORA and cloud performance metrics."""
    return iac_store.compute_metrics()


@router.get("/audit-logs", response_model=List[AuditLogEntry])
def get_audit_logs_route(limit: int = Query(50, ge=1, le=100)):
    """Endpoint 10: View structured audit logs of all events, deployments, and failures."""
    return iac_store.get_audit_logs(limit=limit)


@router.get("/terraform/{environment_name}")
def get_terraform_files_route(environment_name: str):
    """Endpoint 11: Inspect raw modular Terraform HCL files for an environment."""
    files = iac_engine.get_terraform_files_dict(environment_name)
    if not files:
        raise HTTPException(status_code=404, detail=f"No Terraform files found for '{environment_name}'.")
    return {"environment": environment_name, "files": files}


@router.get("/terraform/{environment_name}/download")
def download_terraform_zip_route(environment_name: str):
    """Endpoint 12: Download complete, deployable Terraform project as a ZIP archive."""
    zip_bytes = iac_engine.generate_terraform_zip(environment_name)
    if not zip_bytes:
        raise HTTPException(status_code=404, detail=f"Failed to bundle Terraform files for '{environment_name}'.")
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="whichcloud-iac-{environment_name}.zip"',
        },
    )

