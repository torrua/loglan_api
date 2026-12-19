from __future__ import annotations

import os
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import unittest

os.environ.setdefault(
    "LOD_DATABASE_URL_ASYNC", "postgresql+asyncpg://user:pass@localhost:5432/db"
)
os.environ.setdefault("API_PATH", "api")
os.environ.setdefault("API_VERSION", "v2")

from fastapi.testclient import TestClient  # noqa: E402

from app.engine import get_db  # noqa: E402
from main import app  # noqa: E402


class TestApiV2Parity(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_health_ok(self) -> None:
        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=None)
        app.dependency_overrides[get_db] = lambda: mock_db

        resp = self.client.get("/api/v2/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok", "database": "ok"})

    def test_stats_endpoint(self) -> None:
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
        app.dependency_overrides[get_db] = lambda: mock_db

        resp = self.client.get("/api/v2/stats")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["word_count"], 100)
        self.assertEqual(body["definition_count"], 200)
        self.assertEqual(body["event_count"], 10)
        self.assertEqual(body["type_count"], 17)
        self.assertEqual(body["author_count"], 45)
        self.assertEqual(body["affix_count"], 12)
        self.assertEqual(body["spelling_count"], 0)
        self.assertEqual(body["settings"]["db_release"], "4.6")

    def test_types_word_count_and_pagination(self) -> None:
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

        resp = self.client.get("/api/v2/types/?limit=10&offset=0")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["limit"], 10)
        self.assertEqual(body["offset"], 0)
        self.assertEqual(body["data"][0]["word_count"], 974)

    def test_word_by_id_detailed_fields(self) -> None:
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
        unique_result = MagicMock()
        unique_result.first.return_value = word_obj
        scalars_result = MagicMock()
        scalars_result.unique.return_value = unique_result
        mock_db.scalars = AsyncMock(return_value=scalars_result)
        app.dependency_overrides[get_db] = lambda: mock_db

        resp = self.client.get("/api/v2/words/10")
        self.assertEqual(resp.status_code, 200)
        word_data = resp.json()["data"][0]
        self.assertEqual(word_data["spellings"], [])
        self.assertEqual(word_data["djifoa"], [])
        self.assertEqual(word_data["parents"], [])
        self.assertEqual([d["position"] for d in word_data["definitions"]], [1, 2])
        self.assertEqual(word_data["definitions"][0]["notes"], "note 1")


if __name__ == "__main__":
    unittest.main()
