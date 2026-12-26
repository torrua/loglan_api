"""Request ID middleware with structured JSON logging and sliding-window rate limiting."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any

from fastapi import Request, Response, status
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from app.v2.errors import problem_response

logger = logging.getLogger("loglan_api.access")

_MAX_RATE_LIMIT_KEYS = 10_000
_SWEEP_INTERVAL_SECONDS = 60.0
_NO_STORE_PREFIXES = ("/api/v2/me", "/api/v2/users")


def _client_ip(request: Request) -> str:
    """Extract client IP safely; behind a single trusted proxy use the right-most XFF hop."""
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "unknown"


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Attach X-Request-ID, security headers, and emit a structured JSON access log."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        incoming = request.headers.get("X-Request-ID", "").strip()
        request_id = incoming[:128] if incoming else uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()

        response = await call_next(request)
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        if request.url.path.startswith(_NO_STORE_PREFIXES):
            response.headers.setdefault("Cache-Control", "no-store")

        log_record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": "INFO" if response.status_code < 500 else "ERROR",
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status": response.status_code,
            "duration_ms": duration_ms,
            "client_ip": _client_ip(request),
        }
        logger.info(json.dumps(log_record, ensure_ascii=False))
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Bounded in-memory sliding-window rate limiter for /search and /sync/push."""

    def __init__(self, app: Any) -> None:
        super().__init__(app)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._last_sweep: float = time.monotonic()

    def reset(self) -> None:
        self._hits.clear()
        self._last_sweep = time.monotonic()

    def _sweep_stale(self, now: float, window: int) -> None:
        if (
            now - self._last_sweep < _SWEEP_INTERVAL_SECONDS
            and len(self._hits) < _MAX_RATE_LIMIT_KEYS
        ):
            return
        cutoff = now - window
        stale_keys = [k for k, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
        for k in stale_keys:
            del self._hits[k]
        if len(self._hits) >= _MAX_RATE_LIMIT_KEYS:
            # Drop oldest entries if still over bound under spoofed flood
            overflow = len(self._hits) - _MAX_RATE_LIMIT_KEYS + 1
            for k in list(self._hits.keys())[:overflow]:
                del self._hits[k]
        self._last_sweep = now

    def _rule_for_path(self, method: str, path: str) -> tuple[str, int, int] | None:
        window = max(1, int(os.getenv("LOD_RATE_LIMIT_WINDOW_SECONDS", "60")))
        if method == "GET" and path.rstrip("/") == "/api/v2/search":
            limit = int(os.getenv("LOD_RATE_LIMIT_SEARCH", "60"))
            return ("search", limit, window) if limit > 0 else None
        if method == "POST" and path.rstrip("/") == "/api/v2/sync/push":
            limit = int(os.getenv("LOD_RATE_LIMIT_SYNC_PUSH", "30"))
            return ("sync_push", limit, window) if limit > 0 else None
        if method == "GET" and path.rstrip("/") == "/api/v2/export/db":
            limit = int(os.getenv("LOD_RATE_LIMIT_EXPORT_DB", "4"))
            return ("export_db", limit, window) if limit > 0 else None
        return None

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        rule = self._rule_for_path(request.method, request.url.path)
        if rule is None:
            return await call_next(request)

        bucket_name, limit, window = rule
        now = time.monotonic()
        self._sweep_stale(now, window)

        key = f"{bucket_name}:{_client_ip(request)}"
        cutoff = now - window
        bucket = self._hits[key]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= limit:
            retry_after = max(1, int(window - (now - bucket[0])) + 1)
            rid = getattr(request.state, "request_id", None)
            return problem_response(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"Rate limit exceeded ({limit} requests per {window}s). "
                f"Retry after {retry_after}s.",
                problem_type="rate-limited",
                instance=request.url.path,
                request_id=str(rid) if rid else None,
                headers={"Retry-After": str(retry_after)},
                extra={"retry_after": retry_after},
            )

        bucket.append(now)
        return await call_next(request)
