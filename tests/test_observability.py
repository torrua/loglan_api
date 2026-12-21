"""Pytest tests for RFC 9457 Problem Details, X-Request-ID, and rate limiting."""

from __future__ import annotations

import pytest
from httpx import AsyncClient


def _assert_problem_details(
    res_json: dict[str, object], expected_status: int, expected_type: str
) -> None:
    assert res_json["status"] == expected_status
    assert res_json["type"] == expected_type
    assert "title" in res_json
    assert isinstance(res_json["detail"], str)


@pytest.mark.asyncio
async def test_request_id_generated_and_echoed(client: AsyncClient) -> None:
    r1 = await client.get("/api/v2/types")
    assert r1.status_code == 200
    assert r1.headers.get("X-Request-ID")

    r2 = await client.get("/api/v2/types", headers={"X-Request-ID": "trace-abc-123"})
    assert r2.status_code == 200
    assert r2.headers.get("X-Request-ID") == "trace-abc-123"


@pytest.mark.asyncio
async def test_rfc9457_errors_shape_on_404_401_422(client: AsyncClient) -> None:
    r_404 = await client.get("/api/v2/words/999999")
    assert r_404.status_code == 404
    assert r_404.headers["content-type"].startswith("application/problem+json")
    _assert_problem_details(r_404.json(), 404, "not-found")
    assert r_404.json()["request_id"] == r_404.headers["X-Request-ID"]

    r_422 = await client.get("/api/v2/words?limit=9999")
    assert r_422.status_code == 422
    _assert_problem_details(r_422.json(), 422, "validation-error")

    r_401 = await client.get("/api/v2/changes")
    assert r_401.status_code in (401, 503)
    if r_401.status_code == 401:
        _assert_problem_details(r_401.json(), 401, "auth-required")


@pytest.mark.asyncio
async def test_rate_limiting_on_search_returns_429_and_retry_after(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOD_RATE_LIMIT_SEARCH", "2")
    monkeypatch.setenv("LOD_RATE_LIMIT_WINDOW_SECONDS", "60")

    r1 = await client.get(
        "/api/v2/search?query=test", headers={"X-Forwarded-For": "10.9.9.1"}
    )
    r2 = await client.get(
        "/api/v2/search?query=test", headers={"X-Forwarded-For": "10.9.9.1"}
    )
    r3 = await client.get(
        "/api/v2/search?query=test", headers={"X-Forwarded-For": "10.9.9.1"}
    )

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 429
    assert int(r3.headers["Retry-After"]) >= 1
    _assert_problem_details(r3.json(), 429, "rate-limited")

    # /api/v2/words is not throttled by the search bucket (HTML export safe)
    r_words = await client.get("/api/v2/words", headers={"X-Forwarded-For": "10.9.9.1"})
    assert r_words.status_code == 200
