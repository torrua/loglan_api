"""RFC 9457 Problem Details error helpers and FastAPI exception handlers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("loglan_api.errors")
PROBLEM_CONTENT_TYPE = "application/problem+json"

_STATUS_META: dict[int, tuple[str, str]] = {
    400: ("bad-request", "Bad Request"),
    401: ("auth-required", "Unauthorized"),
    403: ("forbidden", "Forbidden"),
    404: ("not-found", "Not Found"),
    409: ("conflict", "Conflict"),
    410: ("sync-reset-required", "Gone"),
    422: ("validation-error", "Unprocessable Entity"),
    429: ("rate-limited", "Too Many Requests"),
    500: ("internal-error", "Internal Server Error"),
    503: ("service-unavailable", "Service Unavailable"),
}


def problem_response(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    status_code: int,
    detail: str,
    *,
    problem_type: str | None = None,
    title: str | None = None,
    instance: str | None = None,
    request_id: str | None = None,
    headers: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    """Build an RFC 9457 Problem Details JSONResponse keeping `detail` for compatibility."""
    default_type, default_title = _STATUS_META.get(
        status_code, ("http-error", "HTTP Error")
    )
    body: dict[str, Any] = {
        "type": problem_type or default_type,
        "title": title or default_title,
        "status": status_code,
        "detail": detail,
    }
    if instance:
        body["instance"] = instance
    if request_id:
        body["request_id"] = request_id
    if extra:
        body.update(extra)
    merged_headers = dict(headers) if headers else {}
    if request_id:
        merged_headers.setdefault("X-Request-ID", request_id)
    return JSONResponse(
        status_code=status_code,
        content=body,
        headers=merged_headers,
        media_type=PROBLEM_CONTENT_TYPE,
    )


def _get_request_id(request: Request) -> str | None:
    rid = getattr(request.state, "request_id", None)
    return str(rid) if rid else None


def register_exception_handlers(app: FastAPI) -> None:
    """Register unified RFC 9457 handlers on the FastAPI app."""

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        ptype: str | None = None
        if exc.status_code == 401:
            ptype = "auth-required"
        elif exc.status_code == 403 and "user-disabled" in detail.lower():
            ptype = "user-disabled"
        elif exc.status_code == 403 and "token" in detail.lower():
            ptype = "auth-invalid"
        elif exc.status_code == 409 and "cannot-demote-last-admin" in detail.lower():
            ptype = "cannot-demote-last-admin"
        return problem_response(
            exc.status_code,
            detail,
            problem_type=ptype,
            instance=request.url.path,
            request_id=_get_request_id(request),
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return problem_response(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Request validation failed",
            problem_type="validation-error",
            instance=request.url.path,
            request_id=_get_request_id(request),
            extra={"errors": exc.errors()},
        )

    @app.exception_handler(IntegrityError)
    async def integrity_exception_handler(
        request: Request, _exc: IntegrityError
    ) -> JSONResponse:
        return problem_response(
            status.HTTP_409_CONFLICT,
            "Database integrity conflict",
            problem_type="conflict",
            instance=request.url.path,
            request_id=_get_request_id(request),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        rid = _get_request_id(request)
        logger.exception(
            "Unhandled exception [request_id=%s] %s %s: %s",
            rid,
            request.method,
            request.url.path,
            exc,
        )
        return problem_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Internal server error",
            problem_type="internal-error",
            instance=request.url.path,
            request_id=rid,
        )
