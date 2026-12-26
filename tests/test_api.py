"""Pytest tests for API v2 parity endpoints (/health, /stats, /types, /words/{id})."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.engine import get_db
from fastapi.testclient import TestClient
from main import app


def test_health_ok() -> None:
    mock_db = AsyncMock()
    mock_db.execute = AsyncMock(return_value=None)
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        resp = TestClient(app).get("/api/v2/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok", "database": "ok"}
    finally:
        app.dependency_overrides.clear()


def test_stats_endpoint() -> None:
    mock_db = AsyncMock()
    mock_db.scalar = AsyncMock(side_effect=[100, 200, 10, 17, 45, 12])
    setting_obj = SimpleNamespace(
        db_version=1,
        db_release="4.6",
        last_word_id=100,
        date=datetime(2026, 1, 1, 0, 0, 0),
    )
    scalars_result = MagicMock()
    scalars_result.first.return_value = setting_obj
    mock_db.scalars = AsyncMock(return_value=scalars_result)
    def_lang_result = MagicMock()
    def_lang_result.all.return_value = [("en", 120), ("ru", 80)]
    key_lang_result = MagicMock()
    key_lang_result.all.return_value = [("en", 90), ("ru", 70)]
    mock_db.execute = AsyncMock(side_effect=[def_lang_result, key_lang_result])
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        resp = TestClient(app).get("/api/v2/stats")
        assert resp.status_code == 200
        body = resp.json()
        assert body["word_count"] == 100
        assert body["definition_count"] == 200
        assert body["event_count"] == 10
        assert body["type_count"] == 17
        assert body["author_count"] == 45
        assert body["affix_count"] == 12
        assert body["spelling_count"] == 0
        assert body["definitions_by_language"] == {"en": 120, "ru": 80}
        assert body["key_count"] == 160
        assert body["keys_by_language"] == {"en": 90, "ru": 70}
        assert body["settings"]["db_release"] == "4.6"
    finally:
        app.dependency_overrides.clear()


def test_types_word_count_and_pagination() -> None:
    mock_db = AsyncMock()
    mock_db.scalar = AsyncMock(return_value=1)
    type_obj = SimpleNamespace(
        id=1,
        type_="C-Prim",
        type_x="Prim",
        group="Prim",
        parentable=True,
        description=None,
    )
    scalars_result = MagicMock()
    scalars_result.all.return_value = [type_obj]
    mock_db.scalars = AsyncMock(return_value=scalars_result)
    exec_result = MagicMock()
    exec_result.all.return_value = [(1, 974)]
    mock_db.execute = AsyncMock(return_value=exec_result)
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        resp = TestClient(app).get("/api/v2/types?limit=10&offset=0")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert body["limit"] == 10
        assert body["offset"] == 0
        assert body["data"][0]["word_count"] == 974
    finally:
        app.dependency_overrides.clear()


def test_word_by_id_detailed_fields() -> None:
    mock_db = AsyncMock()
    type_obj = SimpleNamespace(
        id=1,
        type_="C-Prim",
        type_x="Prim",
        group="Prim",
        parentable=True,
        description=None,
    )
    event_obj = SimpleNamespace(
        id=1,
        event_id=1,
        name="Init",
        date=date(2020, 1, 1),
        definition="Initial",
        annotation="Init",
        suffix="",
    )
    def_2 = SimpleNamespace(
        id=2,
        word_id=10,
        position=2,
        body="second",
        usage=None,
        grammar_code=None,
        slots=None,
        case_tags=None,
        language="en",
        notes="note 2",
    )
    def_1 = SimpleNamespace(
        id=1,
        word_id=10,
        position=1,
        body="first",
        usage=None,
        grammar_code=None,
        slots=None,
        case_tags=None,
        language="en",
        notes="note 1",
    )
    word_obj = SimpleNamespace(
        id=10,
        name="pruci",
        type_id=1,
        event_start_id=1,
        event_end_id=None,
        origin=None,
        origin_x=None,
        match=None,
        rank=None,
        year=1975,
        notes=None,
        authors=[],
        type=type_obj,
        event_start=event_obj,
        event_end=None,
        definitions=[def_2, def_1],
        derivatives=[],
        djifoa=[],
        complexes=[],
        parents=[],
    )
    mock_db.scalar = AsyncMock(return_value=word_obj)
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        resp = TestClient(app).get("/api/v2/words/10")
        assert resp.status_code == 200
        word_data = resp.json()
        assert word_data["spellings"] == []
        assert word_data["djifoa"] == []
        assert word_data["parents"] == []
        assert [d["position"] for d in word_data["definitions"]] == [1, 2]
        assert word_data["definitions"][0]["notes"] == "note 1"
    finally:
        app.dependency_overrides.clear()
