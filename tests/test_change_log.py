"""Pytest integration tests for change_log audit trail, trash, and transactional undo."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import date

import pytest
import pytest_asyncio
from app.engine import get_db
from app.v2.audit import audit_metadata
from httpx import ASGITransport, AsyncClient
from loglan_core import Author, Base as CoreBase, Definition, Event, Key, Type, Word
from main import app
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest_asyncio.fixture
async def audit_client(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[AsyncClient, None]:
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
        parent_word = Word(
            id=1,
            name="satci",
            type_id=1,
            event_start_id=1,
            year=1960,
            id_old=1,
            tid_old=1,
        )
        child_word = Word(
            id=2,
            name="sat",
            type_id=1,
            event_start_id=1,
            year=1960,
            id_old=2,
            tid_old=1,
        )
        parent_word.authors = [author]
        parent_word.derivatives = [child_word]
        key = Key(id=1, word="start", language="en")
        defn = Definition(
            id=10,
            word_id=1,
            position=1,
            body="to start",
            grammar_code="2v",
            slots=2,
            language="en",
            notes="sample note",
            keys=[key],
        )
        session.add_all([ev, tp, author, parent_word, child_word, key, defn])
        await session.commit()

    async def _override_get_db() -> AsyncGenerator[object, None]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()
    await engine.dispose()


_ADMIN = {"Authorization": "Bearer admin-secret"}
_EDITOR = {"Authorization": "Bearer editor-secret"}


@pytest.mark.asyncio
async def test_unauthenticated_changes_and_restore_return_401(
    audit_client: AsyncClient,
) -> None:
    assert (await audit_client.get("/api/v2/changes")).status_code == 401
    assert (await audit_client.post("/api/v2/changes/1/restore")).status_code == 401


@pytest.mark.asyncio
async def test_delete_and_restore_word_preserves_id_defs_links_and_double_restore_409(
    audit_client: AsyncClient,
) -> None:
    del_resp = await audit_client.delete(
        "/api/v2/words/1", headers={**_ADMIN, "X-Actor": "spoofed"}
    )
    assert del_resp.status_code == 200
    change_id = del_resp.json()["change_id"]
    assert isinstance(change_id, int)

    assert (await audit_client.get("/api/v2/words/1")).status_code == 404

    trash = await audit_client.get(
        "/api/v2/changes?action=delete&only_unreverted=true", headers=_EDITOR
    )
    assert trash.status_code == 200
    items = trash.json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == change_id
    assert items[0]["actor"] == "torrua"
    assert items[0]["source"] == "api"
    assert items[0]["before"] is not None
    assert items[0]["after"] is None
    assert items[0]["reverted_by"] is None

    restore_resp = await audit_client.post(
        f"/api/v2/changes/{change_id}/restore", headers=_EDITOR
    )
    assert restore_resp.status_code == 200
    res_body = restore_resp.json()
    assert res_body["entity_type"] == "word"
    assert res_body["entity_id"] == 1
    assert res_body["word_id"] == 1
    restore_change_id = res_body["restore_change_id"]

    word_data = (await audit_client.get("/api/v2/words/1")).json()
    assert word_data["id"] == 1
    assert word_data["name"] == "satci"
    assert len(word_data["definitions"]) == 1
    assert word_data["definitions"][0]["slots"] == 2
    assert word_data["definitions"][0]["grammar_code"] == "2v"
    assert word_data["authors"][0]["abbreviation"] == "JCB"
    assert word_data["derivatives"][0]["id"] == 2

    search_resp = await audit_client.get("/api/v2/search?query=start")
    assert search_resp.status_code == 200
    assert search_resp.json()["total"] >= 1

    restore_again = await audit_client.post(
        f"/api/v2/changes/{change_id}/restore", headers=_ADMIN
    )
    assert restore_again.status_code == 409

    trash_after = await audit_client.get(
        "/api/v2/changes?action=delete&only_unreverted=true", headers=_EDITOR
    )
    assert trash_after.json()["items"] == []

    history = (await audit_client.get("/api/v2/changes", headers=_EDITOR)).json()[
        "items"
    ]
    assert len(history) == 2
    assert history[0]["id"] == restore_change_id
    assert history[0]["action"] == "restore"
    assert history[0]["actor"] == "editor-bot"
    assert history[1]["id"] == change_id
    assert history[1]["reverted_by"] == restore_change_id


@pytest.mark.asyncio
async def test_update_word_records_actor_and_ignores_spoof(
    audit_client: AsyncClient,
) -> None:
    resp = await audit_client.patch(
        "/api/v2/words/1", json={"year": 1975, "actor": "fake-user"}, headers=_EDITOR
    )
    assert resp.status_code == 200
    history = (await audit_client.get("/api/v2/changes", headers=_EDITOR)).json()[
        "items"
    ]
    assert len(history) == 1
    assert history[0]["action"] == "update"
    assert history[0]["actor"] == "editor-bot"
    assert history[0]["before"]["word"]["year"] == 1960
    assert history[0]["after"]["word"]["year"] == 1975

    restore_resp = await audit_client.post(
        f"/api/v2/changes/{history[0]['id']}/restore", headers=_ADMIN
    )
    assert restore_resp.status_code == 200
    assert (await audit_client.get("/api/v2/words/1")).json()["year"] == 1960


@pytest.mark.asyncio
async def test_create_entry_cannot_be_restored(audit_client: AsyncClient) -> None:
    resp = await audit_client.post(
        "/api/v2/words",
        json={"id_old": 99, "name": "norf", "type_id": 1, "event_start_id": 1},
        headers=_EDITOR,
    )
    assert resp.status_code == 201
    history = (await audit_client.get("/api/v2/changes", headers=_EDITOR)).json()[
        "items"
    ]
    create_id = history[0]["id"]
    restore_resp = await audit_client.post(
        f"/api/v2/changes/{create_id}/restore", headers=_ADMIN
    )
    assert restore_resp.status_code == 400
