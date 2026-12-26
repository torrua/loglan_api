"""Pytest integration tests for GET /api/v2/export/db."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from collections.abc import AsyncGenerator
from datetime import date, datetime
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from loglan_core import (
    Author,
    Base as CoreBase,
    Definition,
    Event,
    Key,
    Setting,
    Type,
    Word,
)
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.engine import get_db
from app.v2 import export_db
from app.v2.audit import audit_metadata, change_log_table
from main import app


@pytest_asyncio.fixture
async def export_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncGenerator[AsyncClient, None]:
    monkeypatch.setattr(export_db, "_CACHE_DIR", tmp_path / "export_cache")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    session_maker = async_sessionmaker(bind=engine, future=True, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)
        await conn.run_sync(audit_metadata.create_all)

    async with session_maker() as s:
        ev = Event(
            id=1,
            event_id=1,
            name="Init",
            date=date(2020, 1, 1),
            definition="Initial",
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
        au = Author(id=3, abbreviation="JCB", full_name="James Cooke Brown")
        st = Setting(
            id=1,
            date=datetime(2026, 1, 1, 12, 0, 0),
            db_version=4,
            last_word_id=42,
            db_release="4.5.9",
        )
        w1 = Word(
            id=42,
            name="satci",
            type_id=1,
            event_start_id=1,
            year=1960,
            notes={"author": "JCB", "year": "1960", "rank": "1"},
            id_old=42,
            tid_old=1,
        )
        w1.authors = [au]
        k_en = Key(id=10, word="start", language="en")
        k_ru = Key(id=11, word="начало", language="ru")
        d_en = Definition(
            id=100,
            word_id=42,
            position=1,
            body="to start",
            grammar_code="v",
            slots=2,
            language="en",
            keys=[k_en],
        )
        d_ru = Definition(
            id=101,
            word_id=42,
            position=2,
            body="начинаться",
            grammar_code="v",
            slots=2,
            language="ru",
            keys=[k_ru],
        )
        s.add_all([ev, tp, au, st, w1, k_en, k_ru, d_en, d_ru])
        await s.execute(
            insert(change_log_table).values(
                id=15,
                op_id="op-export-test-15",
                entity_type="word",
                entity_id=42,
                action="update",
                actor="tester",
                source="api",
                created_at="2026-12-26T10:00:00Z",
            )
        )
        await s.commit()

    async def _override_get_db() -> AsyncGenerator[object, None]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()
    await engine.dispose()


def _open_exported_bytes(content: bytes) -> tuple[sqlite3.Connection, Path]:
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.write(content)
    tmp.close()
    path = Path(tmp.name)
    conn = sqlite3.connect(str(path))
    return conn, path


@pytest.mark.asyncio
async def test_export_db_full_headers_ids_no_secrets_and_304(
    export_client: AsyncClient,
) -> None:
    res = await export_client.get(
        "/api/v2/export/db", headers={"X-Forwarded-For": "10.8.8.1"}
    )
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("application/vnd.sqlite3")
    assert res.headers["X-LOD-Latest-Change-Id"] == "15"
    assert res.headers["X-LOD-DB-Version"] == "4"
    assert res.headers["X-LOD-DB-Release"] == "4.5.9"
    assert "X-LOD-Generated-At" in res.headers
    etag = res.headers["ETag"]
    assert etag == '"export-4.5.9-v4-15-all"'

    # Verify SQLite contents
    conn, tmp_path = _open_exported_bytes(res.content)
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        # Canonical tables present
        for expected in (
            "types",
            "authors",
            "events",
            "words",
            "definitions",
            "keys",
            "settings",
            "connect_words",
            "connect_authors",
            "connect_keys",
        ):
            assert expected in tables
        # Secret/service tables absent
        for forbidden in (
            "users",
            "user_identities",
            "api_tokens",
            "user_settings",
            "change_log",
        ):
            assert forbidden not in tables

        # Original IDs and JSON notes preserved
        w_row = conn.execute(
            "SELECT id, name, year, notes FROM words WHERE id = 42"
        ).fetchone()
        assert w_row is not None
        assert w_row[1] == "satci"
        assert w_row[2] == 1960
        assert json.loads(w_row[3])["author"] == "JCB"
        assert conn.execute("SELECT COUNT(*) FROM definitions").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM keys").fetchone()[0] == 2
    finally:
        conn.close()
        tmp_path.unlink(missing_ok=True)

    # Conditional GET returns 304 Not Modified
    r_304 = await export_client.get(
        "/api/v2/export/db",
        headers={"If-None-Match": etag, "X-Forwarded-For": "10.8.8.1"},
    )
    assert r_304.status_code == 304
    assert r_304.headers["ETag"] == etag


@pytest.mark.asyncio
async def test_export_db_language_filter_no_orphaned_keys_and_bad_format(
    export_client: AsyncClient,
) -> None:
    res = await export_client.get(
        "/api/v2/export/db",
        params={"language": "ru"},
        headers={"X-Forwarded-For": "10.8.8.2"},
    )
    assert res.status_code == 200
    conn, tmp_path = _open_exported_bytes(res.content)
    try:
        defs = conn.execute("SELECT id, language FROM definitions").fetchall()
        assert defs == [(101, "ru")]
        keys = conn.execute("SELECT id, word FROM keys").fetchall()
        assert keys == [(11, "начало")]
        cks = conn.execute('SELECT "KID", "DID" FROM connect_keys').fetchall()
        assert cks == [(11, 101)]
    finally:
        conn.close()
        tmp_path.unlink(missing_ok=True)

    r_bad = await export_client.get(
        "/api/v2/export/db",
        params={"format": "csv"},
        headers={"X-Forwarded-For": "10.8.8.3"},
    )
    assert r_bad.status_code == 400
    assert r_bad.json()["type"] == "bad-request"
