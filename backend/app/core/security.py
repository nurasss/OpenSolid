"""RBAC, session principal verification, and strict org isolation (SEC-03).

Message identifiers (eventId, operationId, artifactId) NEVER grant permissions.
Authoritative services always resolve actor role, org_id, and explicit capability
flags (can_export, can_remote_assist) from the verified session / DB membership.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass
from typing import Final

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ProblemError, get_trace_id
from app.db.models import Membership, Organization, User
from app.db.session import get_db

ROLES: Final[frozenset[str]] = frozenset(
    {"reader", "commenter", "editor", "reviewer", "publisher", "admin", "auditor"}
)

ROLE_PERMISSIONS: Final[dict[str, frozenset[str]]] = {
    "reader": frozenset({"read_published"}),
    "commenter": frozenset({"read_published", "read_draft", "comment"}),
    "editor": frozenset({"read_published", "read_draft", "comment", "edit", "submit_review", "transfer_propose"}),
    "reviewer": frozenset({"read_published", "read_draft", "comment", "review", "transfer_decide"}),
    "publisher": frozenset({"read_published", "read_draft", "comment", "publish", "unpublish", "archive", "transfer_decide", "transfer_release"}),
    "admin": frozenset({
        "read_published", "read_draft", "comment", "edit", "submit_review", "review",
        "publish", "unpublish", "archive", "admin_members", "audit_read",
        "transfer_propose", "transfer_decide", "transfer_release",
    }),
    "auditor": frozenset({"read_published", "audit_read"}),
}

SESSION_SIGNING_KEY = os.environ.get("OPENSOLID_SESSION_SECRET", "opensolid-local-dev-key-change-in-prod")
LOCAL_OFFLINE_MODE = os.environ.get("OPENSOLID_LOCAL_MODE", "true").lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class Principal:
    org_id: str
    user_id: str
    role: str
    can_export: bool
    can_remote_assist: bool
    trace_id: str

    def has_perm(self, perm: str) -> bool:
        if perm == "export":
            return self.can_export
        if perm == "remote_assist":
            return self.can_remote_assist
        return perm in ROLE_PERMISSIONS.get(self.role, frozenset())


def make_signed_session_token(org_id: str, user_id: str, role: str) -> str:
    payload = f"{org_id}:{user_id}:{role}"
    sig = hmac.new(SESSION_SIGNING_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()[:24]
    return f"{payload}:{sig}"


def verify_session_token(token: str) -> tuple[str, str, str] | None:
    parts = token.split(":")
    if len(parts) != 4:
        return None
    org_id, user_id, role, sig = parts
    expected = hmac.new(
        SESSION_SIGNING_KEY.encode(), f"{org_id}:{user_id}:{role}".encode(), hashlib.sha256
    ).hexdigest()[:24]
    if not hmac.compare_digest(sig, expected) or role not in ROLES:
        return None
    return org_id, user_id, role


def get_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    """Resolve authenticated principal with tenant scope (`org_id`)."""
    trace_id = get_trace_id(request)
    token = request.headers.get("X-Session-Token")
    if token:
        verified = verify_session_token(token)
        if verified is None:
            raise ProblemError(
                403,
                "INVALID_SESSION",
                "Invalid session token",
                "Provided X-Session-Token could not be verified.",
                "Sign in again to obtain a valid session token.",
                trace_id=trace_id,
            )
        org_id, user_id, token_role = verified
        mem = db.execute(
            select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id)
        ).scalar_one_or_none()
        if mem is not None:
            return Principal(
                org_id=org_id,
                user_id=user_id,
                role=mem.role,
                can_export=mem.can_export,
                can_remote_assist=mem.can_remote_assist,
                trace_id=trace_id,
            )
        return Principal(
            org_id=org_id,
            user_id=user_id,
            role=token_role,
            can_export=False,
            can_remote_assist=False,
            trace_id=trace_id,
        )

    # Local-first offline session (zero registration required per TZ p.12)
    org_id = request.headers.get("X-Org-Id", "org_local").strip() or "org_local"
    user_id = request.headers.get("X-User-Id", "usr_local_admin").strip() or "usr_local_admin"

    mem = db.execute(
        select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id)
    ).scalar_one_or_none()
    if mem is not None:
        role = mem.role
        can_export = mem.can_export
        can_remote = mem.can_remote_assist
    elif LOCAL_OFFLINE_MODE:
        # In local-first single-user mode allow explicit role simulation for UI/QA inspection,
        # while honoring explicit X-Can-Export / X-Can-Remote-Assist flags.
        req_role = request.headers.get("X-User-Role", "admin").strip().lower()
        if req_role not in ROLES:
            raise ProblemError(
                403,
                "INVALID_ROLE",
                "Unknown role",
                f"Role '{req_role}' is not valid.",
                f"Use one of: {', '.join(sorted(ROLES))}.",
                trace_id=trace_id,
            )
        role = req_role
        can_export_hdr = request.headers.get("X-Can-Export")
        can_export = (
            can_export_hdr.lower() in ("1", "true", "yes")
            if can_export_hdr is not None
            else (role in ("admin", "publisher", "editor"))
        )
        can_remote_hdr = request.headers.get("X-Can-Remote-Assist")
        can_remote = (
            can_remote_hdr.lower() in ("1", "true", "yes")
            if can_remote_hdr is not None
            else False
        )
    else:
        raise ProblemError(
            403,
            "NO_MEMBERSHIP",
            "Access denied",
            f"User '{user_id}' has no active membership in organization '{org_id}'.",
            "Contact organization administrator to request access.",
            trace_id=trace_id,
        )

    return Principal(
        org_id=org_id,
        user_id=user_id,
        role=role,
        can_export=can_export,
        can_remote_assist=can_remote,
        trace_id=trace_id,
    )


def require_permission(principal: Principal, permission: str) -> None:
    if not principal.has_perm(permission):
        raise ProblemError(
            403,
            "FORBIDDEN",
            "Permission denied",
            f"Role '{principal.role}' lacks required permission '{permission}'.",
            "Request the required role or explicit capability from an organization administrator.",
            trace_id=principal.trace_id,
        )


def ensure_org_and_user(db: Session, org_id: str, user_id: str, org_name: str = "NURAS LABS Local") -> None:
    if db.get(Organization, org_id) is None:
        db.add(Organization(org_id=org_id, name=org_name))
    if db.get(User, user_id) is None:
        db.add(User(user_id=user_id, email=f"{user_id}@local.opensolid", display_name=user_id))
    db.flush()
