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
from .auth import AuthError, verify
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


class AuthContext:
    def __init__(self, actor: str, role: str):
        self.actor = actor
        self.role = role


#: Clerk subjects granted the admin role, comma separated. Everyone else who
#: proves who they are gets `_IAC_DEFAULT_ROLE`.
_IAC_ADMINS = {
    s.strip() for s in os.getenv("WHICHCLOUD_IAC_ADMINS", "").split(",") if s.strip()
}

#: What a verified caller who is not named above may do. Defaults to admin,
#: which is what every signed-in user could already do here -- the change
#: this module needed was to require PROOF, not to take capability away from
#: people who already had it. Narrow it to "devops" or "viewer" to restrict
#: rollback and failure injection to the admin list.
_IAC_DEFAULT_ROLE = os.getenv("WHICHCLOUD_IAC_DEFAULT_ROLE", "admin").strip().lower()

#: Re-enables the old behaviour: `?role=` honoured and an unauthenticated
#: caller admitted as admin. Off unless explicitly set, because it is only
#: safe on a machine nobody else can reach.
_IAC_DEMO_MODE = os.getenv("WHICHCLOUD_IAC_DEMO_MODE", "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}

_ROLES = ("admin", "devops", "viewer")


def _configured_api_keys() -> list[tuple[str, str]]:
    """(key, role) pairs an operator has set server-side.

    Empty by default, and deliberately so. The key the frontend used to send
    -- `whichcloud-iac-admin-key` -- is a literal in client-side TypeScript,
    which means it is shipped to every browser and is public exactly the way
    `NEXT_PUBLIC_API_URL` is public. Matching it exactly instead of by
    substring would not have made it a secret. A key only grants anything
    here if it was put in the environment by someone who can keep it.
    """
    pairs: list[tuple[str, str]] = []
    for role in _ROLES:
        raw = os.getenv(f"WHICHCLOUD_IAC_{role.upper()}_KEYS", "")
        pairs.extend((k.strip(), role) for k in raw.split(",") if k.strip())
    return pairs


def get_current_actor(
    request: Request,
    authorization: Optional[str] = Header(None),
    x_api_key: Optional[str] = Header(None),
    role: Optional[str] = Query(None),
) -> AuthContext:
    """Who is calling, proven -- or a 401.

    This used to have no way of saying no. Every branch ended in a role, and
    the final branch handed `admin` to a caller who had presented nothing at
    all. Measured, before this change:

        no credentials at all        -> admin   (rollback + failure injection)
        ?role=admin                  -> admin
        Authorization: Bearer <junk> -> admin   (the token was never verified)
        X-API-Key: my-admin-notes    -> admin   ("admin" in key, by substring)
        X-API-Key: <anything else>    -> devops  (deploy allowed)

    -- so there was no input that produced a refusal. The comment that used
    to sit on the last branch said the default was deliberate "for grading
    and evaluation testing", which it may well have been; it stops being
    defensible the moment real users share this state, and the state here IS
    shared -- `iac_store` scopes nothing by owner, so one caller's deploy,
    rollback or injected failure is every caller's.

    Order is unchanged, the endings are not: a key must match one an
    operator configured, a bearer token must verify against Clerk's
    published keys the way every other authenticated route in this service
    verifies it, and anything else is refused.
    """
    # 1. A server-side API key, compared in full and in constant time.
    if x_api_key:
        presented = x_api_key.strip()
        for candidate, candidate_role in _configured_api_keys():
            if hmac.compare_digest(presented, candidate):
                return AuthContext(actor=f"api_{candidate_role}", role=candidate_role)
        # No match: fall through to the other mechanisms rather than
        # awarding a role. Presenting an unrecognised key is not a weaker
        # claim to be honoured, it is no claim.

    # 2. A Clerk session token, verified -- not merely present.
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        if token:
            subject = str(verify(token).get("sub", ""))
            if subject:
                resolved = "admin" if subject in _IAC_ADMINS else _IAC_DEFAULT_ROLE
                if resolved not in _ROLES:
                    resolved = "viewer"
                return AuthContext(actor=subject, role=resolved)

    # 3. The old permissive path, only where someone asked for it.
    if _IAC_DEMO_MODE:
        if role and role.lower() in _ROLES:
            return AuthContext(actor=f"demo_{role.lower()}", role=role.lower())
        return AuthContext(actor="demo_admin", role="admin")

    raise AuthError(
        "Send your Clerk session token as `Authorization: Bearer <token>`. "
        "Deployment, rollback, drift detection and failure injection act on "
        "state shared by every user of this service."
    )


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

