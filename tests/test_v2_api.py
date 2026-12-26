"""Integration tests for loglan_api v2 endpoints powered by loglan_core 0.7.0."""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_v2_words_filters_and_pagination(client: AsyncClient) -> None:
    res = await client.get("/api/v2/words", params={"limit": 2, "offset": 0})
    assert res.status_code == 200
    payload = res.json()
    assert payload["total"] == 3
    assert payload["limit"] == 2
    assert len(payload["data"]) == 2

    # Filter by key + language
    res_ru = await client.get(
        "/api/v2/words", params={"key": "действие", "language": "ru"}
    )
    assert res_ru.status_code == 200
    assert [w["name"] for w in res_ru.json()["data"]] == ["kakto"]

    # Filter by author
    res_auth = await client.get("/api/v2/words", params={"author": "JCB"})
    assert [w["name"] for w in res_auth.json()["data"]] == ["kakto"]

    # Filter by origin_x and search q
    res_orig_x = await client.get("/api/v2/words", params={"origin_x": "*test*"})
    assert [w["name"] for w in res_orig_x.json()["data"]] == ["prukao"]

    res_search = await client.get("/api/v2/words", params={"q": "test act"})
    assert [w["name"] for w in res_search.json()["data"]] == ["prukao"]


@pytest.mark.asyncio
async def test_v2_word_detail_and_derivatives(client: AsyncClient) -> None:
    res = await client.get(
        "/api/v2/words", params={"name": "kakto", "detailed": "true"}
    )
    assert res.status_code == 200
    word = res.json()["data"][0]
    assert word["year"] == 1975
    assert len(word["djifoa"]) == 1
    assert word["djifoa"][0]["name"] == "kak"
    assert len(word["complexes"]) == 1
    assert word["complexes"][0]["name"] == "prukao"

    wid = word["id"]
    detail_res = await client.get(f"/api/v2/words/{wid}")
    assert detail_res.status_code == 200
    assert detail_res.json()["name"] == "kakto"

    deriv_res = await client.get(f"/api/v2/words/{wid}/derivatives")
    assert deriv_res.status_code == 200
    assert {w["name"] for w in deriv_res.json()["data"]} == {"kak", "prukao"}


@pytest.mark.asyncio
async def test_v2_definitions_keys_types_events_syllables(client: AsyncClient) -> None:
    defs_ru = await client.get(
        "/api/v2/definitions", params={"language": "ru", "q": "действие"}
    )
    assert defs_ru.status_code == 200
    assert len(defs_ru.json()["data"]) == 1

    keys_ru = await client.get(
        "/api/v2/keys", params={"language": "ru", "word": "действ*"}
    )
    assert keys_ru.status_code == 200
    assert keys_ru.json()["data"][0]["word"] == "действие"

    types_cpx = await client.get("/api/v2/types", params={"group": "Cpx"})
    assert types_cpx.status_code == 200
    assert types_cpx.json()["data"][0]["type_"] == "2-Cpx"

    latest_ev = await client.get("/api/v2/events/latest")
    assert latest_ev.status_code == 200
    assert latest_ev.json()["event_id"] == 2

    sylls = await client.get("/api/v2/syllables", params={"allowed_only": "true"})
    assert sylls.status_code == 200
    assert [s["name"] for s in sylls.json()["data"]] == ["ba"]

    ev_words = await client.get("/api/v2/events/2/words")
    assert ev_words.status_code == 200
    assert [w["name"] for w in ev_words.json()["appeared"]] == ["prukao"]

    search_ru = await client.get(
        "/api/v2/search", params={"query": "действ", "language": "ru"}
    )
    assert search_ru.status_code == 200
    search_payload = search_ru.json()
    assert search_payload["total"] == 1
    assert search_payload["data"][0]["word_name"] == "kakto"


@pytest.mark.asyncio
async def test_health_cors_and_openapi_security(client: AsyncClient) -> None:
    health_res = await client.get("/health")
    assert health_res.status_code == 200
    assert health_res.json()["status"] == "ok"

    cors_res = await client.options(
        "/api/v2/words",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert cors_res.status_code == 200
    assert "access-control-allow-origin" in cors_res.headers

    openapi_res = await client.get("/openapi.json")
    assert openapi_res.status_code == 200
    schemes = openapi_res.json().get("components", {}).get("securitySchemes", {})
    assert "HTTPBearer" in schemes
    assert "APIKeyHeader" in schemes


@pytest.mark.asyncio
async def test_health_returns_503_when_db_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import engine as app_engine
    from httpx import ASGITransport
    from main import app

    monkeypatch.setattr(app_engine, "_session_maker", None)
    saved_overrides = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as raw_client:
            res = await raw_client.get("/health")
        assert res.status_code == 503
        assert res.json()["status"] == "error"
    finally:
        app.dependency_overrides.update(saved_overrides)


@pytest.mark.asyncio
async def test_v2_words_summary(client: AsyncClient) -> None:
    res = await client.get("/api/v2/words/summary", params={"event_id": 1})
    assert res.status_code == 200
    items = res.json()
    assert len(items) == 2
    by_name = {w["name"]: w for w in items}
    assert by_name["kakto"]["type_name"] == "C-Prim"
    assert by_name["kakto"]["def_count"] == 2


@pytest.mark.asyncio
async def test_v2_languages_and_multi_language_search(client: AsyncClient) -> None:
    res_langs = await client.get("/api/v2/languages")
    assert res_langs.status_code == 200
    langs = res_langs.json()
    assert isinstance(langs, list)
    assert "en" in langs
    assert langs == sorted(set(langs))

    # Multi-language repeated param works and returns normalized language
    res_multi = await client.get(
        "/api/v2/search",
        params=[
            ("query", "act"),
            ("use_keywords", "true"),
            ("use_like", "true"),
            ("language", "EN"),
            ("language", "ru"),
        ],
    )
    assert res_multi.status_code == 200
    data = res_multi.json()["data"]
    assert all(item["language"] in ("en", "ru") for item in data)

    # Non-matching language returns empty page
    res_empty = await client.get(
        "/api/v2/search",
        params={"query": "act", "use_like": "true", "language": "zz"},
    )
    assert res_empty.status_code == 200
    assert res_empty.json()["data"] == []
