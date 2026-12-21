"""Pytest integration tests for two-way sync (/api/v2/sync/*)."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import date

import pytest
import pytest_asyncio
from app.engine import get_db
from app.v2.audit import audit_metadata, change_log_table
from httpx import ASGITransport, AsyncClient
from loglan_core import Author, Base as CoreBase, Event, Type, Word
from main import app
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest_asyncio.fixture
async def sync_env(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[tuple[AsyncClient, async_sessionmaker], None]:
    monkeypatch.setenv("LOD_ADMIN_TOKENS", "admin-secret")
    monkeypatch.setenv("LOD_EDITOR_TOKENS", "editor-secret")
    monkeypatch.setenv(
        "LOD_TOKEN_LABELS",
        json.dumps({"admin-secret": "torrua", "editor-secret": "editor-bot"}),
    )

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    session_maker = async_sessionmaker(bind=engine, future=True, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)
        await conn.run_sync(audit_metadata.create_all)

    async with session_maker() as session:
        ev = Event(
            id=1,
            event_id=1,
            name="Init",
            date=date(2020, 1, 1),
            definition="Initial event",
            annotation="Init",
            suffix="",
        )
        tp = Type(
            id=1,
            type_="C-Prim",
            type_x="Prim",
            group="Prim",
            parentable=True,
            description="Primitive",
        )
        author = Author(id=1, abbreviation="JCB", full_name="James Cooke Brown")
        word = Word(
            id=42,
            name="satci",
            type_id=1,
            event_start_id=1,
            year=1989,
            id_old=42,
            tid_old=1,
        )
        session.add_all([ev, tp, author, word])
        await session.commit()

    async def _override_get_db() -> AsyncGenerator[object, None]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, session_maker
    app.dependency_overrides.clear()
    await engine.dispose()


_EDITOR = {"Authorization": "Bearer editor-secret"}


@pytest.mark.asyncio
async def test_sync_status_empty(
    sync_env: tuple[AsyncClient, async_sessionmaker]
) -> None:
    client, _ = sync_env
    s0 = (await client.get("/api/v2/sync/status")).json()
    assert s0["latest_change_id"] == 0
    assert s0["min_available_change_id"] == 0


@pytest.mark.asyncio
async def test_push_requires_auth(
    sync_env: tuple[AsyncClient, async_sessionmaker]
) -> None:
    client, _ = sync_env
    resp = await client.post(
        "/api/v2/sync/push",
        json={"client_id": "test", "base_change_id": 0, "operations": []},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_idempotent_push_and_id_remapping_and_legacy_keys(
    sync_env: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, _ = sync_env
    payload = {
        "client_id": "desktop-1",
        "base_change_id": 0,
        "operations": [
            {
                "op_id": "op-word-1",
                "entity_type": "word",
                "entity_id": 9999,
                "action": "create",
                "after": {
                    "word": {
                        "id": 9999,
                        "name": "kreni",
                        "type": 1,
                        "event_start": 1,
                        "id_old": 9999,
                        "TID_old": 1,
                    },
                    "definitions": [
                        {
                            "id": 8888,
                            "word_id": 9999,
                            "position": 0,
                            "body": "to test",
                            "language": "en",
                        }
                    ],
                    "word_affixes": [],
                    "word_spellings": [],
                },
            },
            {
                "op_id": "op-def-1",
                "entity_type": "definition",
                "entity_id": 8889,
                "action": "create",
                "after": {
                    "definition": {
                        "id": 8889,
                        "word_id": 9999,
                        "position": 0,
                        "body": "to test",
                        "language": "en",
                    }
                },
            },
        ],
    }
    r1 = await client.post("/api/v2/sync/push", json=payload, headers=_EDITOR)
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["applied_count"] == 1
    assert b1["duplicate_count"] == 1
    server_word_id = b1["id_map"]["word"]["9999"]
    assert server_word_id != 9999

    r2 = await client.post("/api/v2/sync/push", json=payload, headers=_EDITOR)
    assert r2.json()["duplicate_count"] == 2
    assert r2.json()["applied_count"] == 0

    w = (await client.get(f"/api/v2/words/{server_word_id}")).json()
    assert len(w["definitions"]) == 1


@pytest.mark.asyncio
async def test_conflict_detection_clock_skew_and_force_overwrite(
    sync_env: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, _ = sync_env
    p_resp = await client.patch(
        "/api/v2/words/42", json={"year": 1991}, headers=_EDITOR
    )
    assert p_resp.status_code == 200

    conflict_payload = {
        "client_id": "desktop-2",
        "base_change_id": 0,
        "operations": [
            {
                "op_id": "op-upd-42",
                "entity_type": "word",
                "entity_id": 42,
                "action": "update",
                "created_at": "2099-01-01T00:00:00Z",
                "after": {
                    "word": {
                        "id": 42,
                        "name": "satci",
                        "type": 1,
                        "event_start": 1,
                        "year": 1990,
                        "id_old": 42,
                        "TID_old": 1,
                    }
                },
            }
        ],
    }
    r_conflict = await client.post(
        "/api/v2/sync/push", json=conflict_payload, headers=_EDITOR
    )
    assert r_conflict.status_code == 200
    res = r_conflict.json()["results"][0]
    assert res["status"] == "conflict"
    assert "year" in res["conflict_fields"]
    assert res["remote"]["word"]["year"] == 1991

    conflict_payload["operations"][0]["force"] = True
    r_force = await client.post(
        "/api/v2/sync/push", json=conflict_payload, headers=_EDITOR
    )
    assert r_force.json()["applied_count"] == 1
    assert (await client.get("/api/v2/words/42")).json()["year"] == 1990


@pytest.mark.asyncio
async def test_unique_constraint_conflict_and_missing_delete(
    sync_env: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, _ = sync_env
    resp = await client.post(
        "/api/v2/sync/push",
        json={
            "client_id": "desktop-3",
            "base_change_id": 0,
            "operations": [
                {
                    "op_id": "op-dup-type",
                    "entity_type": "type",
                    "entity_id": 999,
                    "action": "create",
                    "after": {
                        "type": {
                            "type": "C-Prim",
                            "type_x": "Prim",
                            "group": "Prim",
                            "parentable": True,
                        }
                    },
                },
                {
                    "op_id": "op-del-missing",
                    "entity_type": "word",
                    "entity_id": 77777,
                    "action": "delete",
                },
            ],
        },
        headers=_EDITOR,
    )
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert results[0]["status"] == "conflict"
    assert results[0]["reason"] == "unique_constraint"
    assert results[0]["server_entity_id"] == 1
    assert results[1]["status"] == "duplicate"


@pytest.mark.asyncio
async def test_pruned_cursor_returns_410_gone(
    sync_env: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, session_maker = sync_env
    await client.patch("/api/v2/words/42", json={"year": 1992}, headers=_EDITOR)
    await client.patch("/api/v2/words/42", json={"year": 1993}, headers=_EDITOR)
    await client.patch("/api/v2/words/42", json={"year": 1994}, headers=_EDITOR)

    async with session_maker() as s:
        await s.execute(delete(change_log_table).where(change_log_table.c.id <= 2))
        await s.commit()

    r_gone = await client.get("/api/v2/sync/pull?since_id=1", headers=_EDITOR)
    assert r_gone.status_code == 410
    assert r_gone.headers.get("X-Sync-Reset-Required") == "true"
    assert r_gone.json()["reset_required"] is True

    r_ok = await client.get("/api/v2/sync/pull?since_id=2", headers=_EDITOR)
    assert r_ok.status_code == 200
    assert len(r_ok.json()["items"]) == 1
