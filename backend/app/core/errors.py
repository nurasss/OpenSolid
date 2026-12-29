"""RFC 7807 Problem JSON error responses for OpenSolid (API-03)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, OperationalError

from app.cad.sandbox_parser import SandboxError, SandboxTimeout


class ProblemError(Exception):
    """Structured domain error serialized as application/problem+json."""

    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str,
        allowed_action: str,
        trace_id: str | None = None,
        diagnostics: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.allowed_action = allowed_action
        self.trace_id = trace_id or f"tr-{uuid.uuid4().hex[:12]}"
        self.diagnostics = diagnostics
        self.headers = headers or {}


class FeatureError(ValueError):
    """A feature of a part cannot be read or built. The request is refused as a whole, nothing is written."""

    def __init__(self, code: str, feature_id: str, detail: str) -> None:
        super().__init__(f"Feature '{feature_id}': {detail}")
        self.code, self.feature_id = code, feature_id


def get_trace_id(request: Request) -> str:
    return getattr(request.state, "trace_id", None) or f"tr-{uuid.uuid4().hex[:12]}"


def problem_response(
    status: int,
    code: str,
    title: str,
    detail: str,
    allowed_action: str,
    trace_id: str,
    diagnostics: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": f"https://opensolid.nuraslabs.local/problems/{code.lower()}",
        "title": title,
        "status": status,
        "detail": detail,
        "code": code,
        "traceId": trace_id,
        "allowedAction": allowed_action,
    }
    if diagnostics:
        body["diagnostics"] = diagnostics
    return JSONResponse(
        status_code=status,
        content=body,
        media_type="application/problem+json",
        headers=headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ProblemError)
    async def _handle_problem(request: Request, exc: ProblemError) -> JSONResponse:
        return problem_response(
            status=exc.status,
            code=exc.code,
            title=exc.title,
            detail=exc.detail,
            allowed_action=exc.allowed_action,
            trace_id=exc.trace_id or get_trace_id(request),
            diagnostics=exc.diagnostics,
            headers=exc.headers,
        )

    @app.exception_handler(FeatureError)
    async def _handle_feature(request: Request, exc: FeatureError) -> JSONResponse:
        return problem_response(
            status=422,
            code=exc.code,
            title="Feature cannot be built",
            detail=str(exc),
            allowed_action="Correct the parameters or the references of the feature and send the request again.",
            trace_id=get_trace_id(request),
            diagnostics={"featureId": exc.feature_id},
        )

    @app.exception_handler(SandboxError)
    async def _handle_sandbox(request: Request, exc: SandboxError) -> JSONResponse:
        timeout = isinstance(exc, SandboxTimeout)
        return problem_response(
            status=422,
            code="PARSE_TIMEOUT" if timeout else "PARSE_REFUSED",
            title="File took too long to read" if timeout else "File cannot be read",
            detail=str(exc),
            allowed_action="Simplify or split the file and send it again.",
            trace_id=get_trace_id(request),
        )

    @app.exception_handler(HTTPException)
    async def _handle_http(request: Request, exc: HTTPException) -> JSONResponse:
        code_map = {
            401: "UNAUTHENTICATED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            409: "CONFLICT",
            412: "PRECONDITION_FAILED",
            413: "PAYLOAD_TOO_LARGE",
            422: "UNPROCESSABLE_ENTITY",
            429: "RATE_LIMITED",
        }
        return problem_response(
            status=exc.status_code,
            code=code_map.get(exc.status_code, f"HTTP_{exc.status_code}"),
            title=str(exc.detail),
            detail=str(exc.detail),
            allowed_action="Review request parameters and permissions, then retry.",
            trace_id=get_trace_id(request),
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        return problem_response(
            status=422,
            code="INVALID_SCHEMA",
            title="Request validation failed",
            detail=str(exc.errors()[:3]),
            allowed_action="Correct the invalid fields or units and resubmit.",
            trace_id=get_trace_id(request),
        )

    @app.exception_handler(DataError)
    async def _handle_unstorable(request: Request, exc: DataError) -> JSONResponse:
        # PostgreSQL refuses what a column cannot hold (a text that is too long); SQLite would store it
        return problem_response(
            status=422,
            code="INVALID_VALUE",
            title="A value cannot be stored",
            detail="A text or a number of the request is too long for its field. Nothing was written.",
            allowed_action="Shorten the value and send the request again.",
            trace_id=get_trace_id(request),
        )

    @app.exception_handler(OperationalError)
    async def _handle_db_busy(request: Request, exc: OperationalError) -> JSONResponse:
        # SQLite gives up waiting for another writer after busy_timeout: nothing was written
        if "database is locked" not in str(exc.orig):
            raise exc
        return problem_response(
            status=503,
            code="DATABASE_BUSY",
            title="Database is busy",
            detail="Another write is still in progress. Nothing was written by this request.",
            allowed_action="Repeat the same request with the same Idempotency-Key.",
            trace_id=get_trace_id(request),
            headers={"Retry-After": "1"},
        )
