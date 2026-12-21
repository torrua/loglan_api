from __future__ import annotations

import asyncio
import json
import os
import unittest
from datetime import date

os.environ.setdefault("LOD_DATABASE_URL_ASYNC", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("API_PATH", "api")
os.environ.setdefault("API_VERSION", "v2")
os.environ["LOD_ADMIN_TOKENS"] = "admin-secret"
os.environ["LOD_EDITOR_TOKENS"] = "editor-secret"
os.environ["LOD_TOKEN_LABELS"] = json.dumps(
    {"admin-secret": "torrua", "editor-secret": "editor-bot"}
)

from fastapi.testclient import TestClient  # noqa: E402
from loglan_core import (  # noqa: E402
    Author,
    Base as CoreBase,
    Definition,
    Event,
    Key,
    Type,
    Word,
)
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.engine import get_db  # noqa: E402
from app.v2.audit import audit_metadata  # noqa: E402
from main import app  # noqa: E402


class TestChangeLogAndUndo(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
        self.session_maker = async_sessionmaker(
            bind=self.engine, future=True, expire_on_commit=False
        )
        asyncio.run(self._init_db())

        async def _override_get_db():
            async with self.session_maker() as session:
                yield session

        app.dependency_overrides[get_db] = _override_get_db
        self.client = TestClient(app)
        self.admin_headers = {"Authorization": "Bearer admin-secret"}
        self.editor_headers = {"Authorization": "Bearer editor-secret"}

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        asyncio.run(self.engine.dispose())

    async def _init_db(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(CoreBase.metadata.create_all)
            await conn.run_sync(audit_metadata.create_all)
        async with self.session_maker() as session:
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

    def test_unauthenticated_changes_and_restore_return_401(self) -> None:
        r1 = self.client.get("/api/v2/changes")
        self.assertEqual(r1.status_code, 401)
        r2 = self.client.post("/api/v2/changes/1/restore")
        self.assertEqual(r2.status_code, 401)

    def test_delete_and_restore_word_preserves_id_defs_links_and_double_restore_409(
        self,
    ) -> None:
        # Delete word 1 (admin) with spoofed actor header
        del_resp = self.client.delete(
            "/api/v2/words/1",
            headers={**self.admin_headers, "X-Actor": "spoofed"},
        )
        self.assertEqual(del_resp.status_code, 200)
        change_id = del_resp.json()["change_id"]
        self.assertIsInstance(change_id, int)

        # Verify word is gone
        self.assertEqual(self.client.get("/api/v2/words/1").status_code, 404)

        # Trash endpoint returns only unreverted delete
        trash = self.client.get(
            "/api/v2/changes?action=delete&only_unreverted=true",
            headers=self.editor_headers,
        )
        self.assertEqual(trash.status_code, 200)
        items = trash.json()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], change_id)
        self.assertEqual(items[0]["actor"], "torrua")
        self.assertEqual(items[0]["source"], "api")
        self.assertIsNotNone(items[0]["before_json"])
        self.assertIsNone(items[0]["after_json"])
        self.assertIsNone(items[0]["reverted_by"])

        # Restore word 1
        restore_resp = self.client.post(
            f"/api/v2/changes/{change_id}/restore",
            headers=self.editor_headers,
        )
        self.assertEqual(restore_resp.status_code, 200)
        res_body = restore_resp.json()
        self.assertEqual(res_body["entity_type"], "word")
        self.assertEqual(res_body["entity_id"], 1)
        self.assertEqual(res_body["word_id"], 1)
        restore_change_id = res_body["restore_change_id"]

        # Verify restored word has same id, defs (slots, grammar_code), authors, derivatives
        word_resp = self.client.get("/api/v2/words/1")
        self.assertEqual(word_resp.status_code, 200)
        word_data = word_resp.json()
        self.assertEqual(word_data["id"], 1)
        self.assertEqual(word_data["name"], "satci")
        self.assertEqual(len(word_data["definitions"]), 1)
        self.assertEqual(word_data["definitions"][0]["slots"], 2)
        self.assertEqual(word_data["definitions"][0]["grammar_code"], "2v")
        self.assertEqual(word_data["authors"][0]["abbreviation"], "JCB")
        self.assertEqual(word_data["derivatives"][0]["id"], 2)

        # Search finds restored word again via definition/key
        search_resp = self.client.get("/api/v2/search?query=start")
        self.assertEqual(search_resp.status_code, 200)
        self.assertGreaterEqual(search_resp.json()["total"], 1)

        # Double restore returns 409 Conflict
        restore_again = self.client.post(
            f"/api/v2/changes/{change_id}/restore",
            headers=self.admin_headers,
        )
        self.assertEqual(restore_again.status_code, 409)

        # Trash is now empty
        trash_after = self.client.get(
            "/api/v2/changes?action=delete&only_unreverted=true",
            headers=self.editor_headers,
        )
        self.assertEqual(trash_after.json(), [])

        # History contains both delete (with reverted_by) and restore (with actor editor-bot)
        history = self.client.get("/api/v2/changes", headers=self.editor_headers).json()
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["id"], restore_change_id)
        self.assertEqual(history[0]["action"], "restore")
        self.assertEqual(history[0]["actor"], "editor-bot")
        self.assertEqual(history[1]["id"], change_id)
        self.assertEqual(history[1]["reverted_by"], restore_change_id)

    def test_update_word_records_actor_and_ignores_spoof(self) -> None:
        resp = self.client.patch(
            "/api/v2/words/1",
            json={"year": 1975, "actor": "fake-user"},
            headers=self.editor_headers,
        )
        self.assertEqual(resp.status_code, 200)
        history = self.client.get("/api/v2/changes", headers=self.editor_headers).json()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["action"], "update")
        self.assertEqual(history[0]["actor"], "editor-bot")
        before = json.loads(history[0]["before_json"])
        after = json.loads(history[0]["after_json"])
        self.assertEqual(before["word"]["year"], 1960)
        self.assertEqual(after["word"]["year"], 1975)

        # Revert update
        restore_resp = self.client.post(
            f"/api/v2/changes/{history[0]['id']}/restore",
            headers=self.admin_headers,
        )
        self.assertEqual(restore_resp.status_code, 200)
        self.assertEqual(self.client.get("/api/v2/words/1").json()["year"], 1960)

    def test_create_entry_cannot_be_restored(self) -> None:
        resp = self.client.post(
            "/api/v2/words",
            json={"id_old": 99, "name": "norf", "type_id": 1, "event_start_id": 1},
            headers=self.editor_headers,
        )
        self.assertEqual(resp.status_code, 201)
        history = self.client.get("/api/v2/changes", headers=self.editor_headers).json()
        create_id = history[0]["id"]
        restore_resp = self.client.post(
            f"/api/v2/changes/{create_id}/restore",
            headers=self.admin_headers,
        )
        self.assertEqual(restore_resp.status_code, 400)


if __name__ == "__main__":
    unittest.main()
