"""RBAC, session principal verification, and strict org isolation (SEC-03).

Message identifiers (eventId, operationId, artifactId) NEVER grant permissions.
Authoritative services always resolve actor role, org_id, and explicit capability
flags (can_export, can_remote_assist) from the verified session / DB membership.

Strictly separates:
- Local single-user offline mode (`OPENSOLID_LOCAL_MODE=true`): allows local role switching
  without cloud registration (TZ p. 12).
- Server mode (`OPENSOLID_LOCAL_MODE=false`): strictly REQUIRES a valid signed
  `X-Session-Token` AND an active DB `Membership` row. Never trusts `X-User-Role`,
  `X-Org-Id`, `X-User-Id`, or `X-Can-Export` headers in server mode.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from typing import Final
from urllib.parse import unquote, urlsplit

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

_DEFAULT_DEV_SECRET = "opensolid-local-dev-key-change-in-prod"
# Values that appear in this repository: anyone can read them, so the server refuses them.
_PUBLISHED_SECRETS: Final[frozenset[str]] = frozenset(
    {_DEFAULT_DEV_SECRET, "change-this-in-production", "strong-secret", "opensolid_change_me"}
)
DEFAULT_TOKEN_TTL_SECONDS = 8 * 3600
_REVOKED_TOKENS: set[str] = set()


def _signing_key() -> str:
    secret = os.environ.get("OPENSOLID_SESSION_SECRET")
    if not is_local_mode():
        if not secret or secret in _PUBLISHED_SECRETS or len(secret) < 16:
            raise RuntimeError(
                "Server mode (OPENSOLID_LOCAL_MODE=false) requires a non-default "
                "OPENSOLID_SESSION_SECRET (>= 16 chars)."
            )
        return secret
    return secret or _DEFAULT_DEV_SECRET


def validate_server_config() -> None:
    """Validate mandatory configuration on startup in server mode (AUTH-03)."""
    if not is_local_mode():
        _ = _signing_key()
        validate_database_password()


def validate_database_password() -> None:
    """Server mode refuses a database password published in this repository (API and worker)."""
    if is_local_mode():
        return
    password = urlsplit(os.environ.get("DATABASE_URL", "")).password
    if password is not None and unquote(password) in _PUBLISHED_SECRETS:
        raise RuntimeError(
            "Server mode refuses a published password in DATABASE_URL. "
            "Set your own POSTGRES_PASSWORD and change it in the database (ALTER ROLE)."
        )


def revoke_session_token(token: str) -> None:
    _REVOKED_TOKENS.add(token)


def is_local_mode() -> bool:
    """Local mode trusts the headers of the caller, so it has to be asked for: a server started without the setting refuses."""
    return os.environ.get("OPENSOLID_LOCAL_MODE", "false").lower() in ("1", "true", "yes")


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


def make_signed_session_token(
    org_id: str,
    user_id: str,
    role: str,
    ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS,
) -> str:
    exp = int(time.time()) + ttl_seconds
    payload = f"{org_id}:{user_id}:{role}:{exp}"
    sig = hmac.new(_signing_key().encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}:{sig}"


def verify_session_token(token: str) -> tuple[str, str, str] | None:
    parts = token.split(":")
    if len(parts) == 5:
        org_id, user_id, role, exp_str, sig = parts
        payload = f"{org_id}:{user_id}:{role}:{exp_str}"
        try:
            exp = int(exp_str)
        except ValueError:
            return None
        if exp < int(time.time()):
            return None
        expected = hmac.new(_signing_key().encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expected) or role not in ROLES:
            return None
        return org_id, user_id, role
    if len(parts) == 4:
        # Legacy v1.0 token format support (kept for backward compatibility in local mode only)
        if not is_local_mode():
            return None
        org_id, user_id, role, sig = parts
        expected = hmac.new(
            _signing_key().encode(), f"{org_id}:{user_id}:{role}".encode(), hashlib.sha256
        ).hexdigest()[:24]
        if not hmac.compare_digest(sig, expected) or role not in ROLES:
            return None
        return org_id, user_id, role
    return None


def rate_limit_key(request: Request) -> str:
    """Bucket of a request. In server mode nothing the client merely claims can choose it."""
    if is_local_mode():
        org = request.headers.get("X-Org-Id", "org_local")
        return f"{org}:{request.headers.get('X-User-Id', 'anon')}"[:256]
    token = request.headers.get("X-Session-Token")
    verified = verify_session_token(token) if token and token not in _REVOKED_TOKENS else None
    if verified is not None:
        return f"session:{verified[0]}:{verified[1]}"
    return f"address:{request.client.host if request.client else 'unknown'}"


def get_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    """Resolve authenticated principal with tenant scope (`org_id`)."""
    principal = _resolve_principal(request, db)
    # A refusal of this caller is written to the audit log of their own organization
    request.state.principal, request.state.db = principal, db
    return principal


def _resolve_principal(request: Request, db: Session) -> Principal:
    trace_id = get_trace_id(request)
    local_mode = is_local_mode()
    token = request.headers.get("X-Session-Token")

    if token:
        if token in _REVOKED_TOKENS:
            raise ProblemError(
                403,
                "SESSION_REVOKED",
                "Session revoked",
                "This session token has been logged out or revoked.",
                "Sign in again to obtain a new session token.",
                trace_id=trace_id,
            )
        verified = verify_session_token(token)
        if verified is None:
            raise ProblemError(
                403,
                "INVALID_SESSION",
                "Invalid or expired session token",
                "Provided X-Session-Token could not be verified or has expired.",
                "Sign in again to obtain a valid session token.",
                trace_id=trace_id,
            )
        org_id, user_id, token_role = verified
        user_row = db.get(User, user_id)
        if user_row is not None and not user_row.is_active:
            raise ProblemError(
                403,
                "USER_DISABLED",
                "Account disabled",
                f"User '{user_id}' is disabled.",
                "Contact organization administrator.",
                trace_id=trace_id,
            )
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
        if not local_mode:
            raise ProblemError(
                403,
                "NO_MEMBERSHIP",
                "Access denied",
                f"User '{user_id}' has no active membership in organization '{org_id}'.",
                "Contact organization administrator to request active membership.",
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

    # Server mode strictly rejects missing session token — NEVER trust client role headers!
    if not local_mode:
        raise ProblemError(
            401,
            "UNAUTHENTICATED",
            "Authentication required",
            "Server mode requires a verified X-Session-Token header.",
            "Authenticate to obtain a signed session token.",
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
    else:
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
