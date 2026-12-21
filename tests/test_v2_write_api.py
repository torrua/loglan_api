"""TDD tests for loglan_api v2 write endpoints (POST/PATCH/DELETE) and API-key auth."""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_v2_write_requires_auth(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOD_API_TOKEN", "secret-token")

    res_no_auth = await client.post(
        "/api/v2/words",
        json={"id_old": 9001, "name": "testw", "type_id": 1, "event_start_id": 1},
    )
    assert res_no_auth.status_code == 401

    res_bad = await client.post(
        "/api/v2/words",
        headers={"Authorization": "Bearer wrong-token"},
        json={"id_old": 9001, "name": "testw", "type_id": 1, "event_start_id": 1},
    )
    assert res_bad.status_code == 403


@pytest.mark.asyncio
async def test_v2_words_and_definitions_crud(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOD_API_TOKEN", "secret-token")
    headers = {"Authorization": "Bearer secret-token"}

    # Create Word
    create_res = await client.post(
        "/api/v2/words",
        headers=headers,
        json={
            "id_old": 9002,
            "name": "newword",
            "type_id": 1,
            "event_start_id": 1,
            "year": 2026,
        },
    )
    assert create_res.status_code == 201
    word_id = create_res.json()["id"]
    assert create_res.json()["year"] == 2026

    # Update Word
    patch_res = await client.patch(
        f"/api/v2/words/{word_id}",
        headers=headers,
        json={"rank": "2.5"},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["rank"] == "2.5"

    # Create Russian Definition with explicit lemma keys
    def_res = await client.post(
        f"/api/v2/words/{word_id}/definitions",
        headers={"X-API-Key": "secret-token"},
        json={
            "position": 1,
            "body": "X — «новое» слово.",
            "language": "ru",
            "keys": ["новый"],
        },
    )
    assert def_res.status_code == 201
    def_id = def_res.json()["id"]
    assert def_res.json()["language"] == "ru"

    # Verify searchable by Russian key
    search_res = await client.get(
        "/api/v2/words", params={"key": "новый", "language": "ru"}
    )
    assert [w["name"] for w in search_res.json()["data"]] == ["newword"]

    # Update & Delete Definition
    patch_def = await client.patch(
        f"/api/v2/definitions/{def_id}",
        headers=headers,
        json={"body": "X — «обновлённое» слово."},
    )
    assert patch_def.status_code == 200
    assert "обновлённое" in patch_def.json()["body"]

    del_def = await client.delete(f"/api/v2/definitions/{def_id}", headers=headers)
    assert del_def.status_code == 200
    assert isinstance(del_def.json()["change_id"], int)

    # Delete Word
    del_word = await client.delete(f"/api/v2/words/{word_id}", headers=headers)
    assert del_word.status_code == 200
    assert isinstance(del_word.json()["change_id"], int)

    get_deleted = await client.get(f"/api/v2/words/{word_id}")
    assert get_deleted.status_code == 404


@pytest.mark.asyncio
async def test_v2_all_entities_crud(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOD_API_TOKEN", "secret-token")
    headers = {"Authorization": "Bearer secret-token"}

    # Author POST / PATCH / DELETE
    a_res = await client.post(
        "/api/v2/authors",
        headers=headers,
        json={"abbreviation": "TST", "full_name": "Test Author"},
    )
    assert a_res.status_code == 201
    aid = a_res.json()["id"]
    a_patch = await client.patch(
        f"/api/v2/authors/{aid}", headers=headers, json={"notes": "upd"}
    )
    assert a_patch.status_code == 200 and a_patch.json()["notes"] == "upd"
    del_author = await client.delete(f"/api/v2/authors/{aid}", headers=headers)
    assert del_author.status_code == 200
    assert isinstance(del_author.json()["change_id"], int)

    # Event POST / PATCH / DELETE
    e_res = await client.post(
        "/api/v2/events",
        headers=headers,
        json={
            "event_id": 99,
            "name": "Ev99",
            "date": "2026-01-01",
            "definition": "d",
            "annotation": "a",
            "suffix": "s",
        },
    )
    assert e_res.status_code == 201
    eid = e_res.json()["id"]
    e_patch = await client.patch(
        f"/api/v2/events/{eid}", headers=headers, json={"name": "Ev99-upd"}
    )
    assert e_patch.status_code == 200 and e_patch.json()["name"] == "Ev99-upd"
    del_event = await client.delete(f"/api/v2/events/{eid}", headers=headers)
    assert del_event.status_code == 200
    assert isinstance(del_event.json()["change_id"], int)

    # Type POST / PATCH / DELETE
    t_res = await client.post(
        "/api/v2/types",
        headers=headers,
        json={
            "type_": "3-Cpx",
            "type_x": "Predicate",
            "group": "Cpx",
            "parentable": True,
        },
    )
    assert t_res.status_code == 201
    tid = t_res.json()["id"]
    t_patch = await client.patch(
        f"/api/v2/types/{tid}", headers=headers, json={"description": "Three-term"}
    )
    assert t_patch.status_code == 200 and t_patch.json()["description"] == "Three-term"
    del_type = await client.delete(f"/api/v2/types/{tid}", headers=headers)
    assert del_type.status_code == 200
    assert isinstance(del_type.json()["change_id"], int)

    # Syllable POST / PATCH / DELETE
    s_res = await client.post(
        "/api/v2/syllables",
        headers=headers,
        json={"name": "ko", "type_": "CV", "allowed": True},
    )
    assert s_res.status_code == 201
    sid = s_res.json()["id"]
    s_patch = await client.patch(
        f"/api/v2/syllables/{sid}", headers=headers, json={"allowed": False}
    )
    assert s_patch.status_code == 200 and s_patch.json()["allowed"] is False
    assert (
        await client.delete(f"/api/v2/syllables/{sid}", headers=headers)
    ).status_code == 204

    # Key POST / PATCH / DELETE
    k_res = await client.post(
        "/api/v2/keys", headers=headers, json={"word": "тест", "language": "ru"}
    )
    assert k_res.status_code == 201
    kid = k_res.json()["id"]
    k_patch = await client.patch(
        f"/api/v2/keys/{kid}", headers=headers, json={"word": "проверка"}
    )
    assert k_patch.status_code == 200 and k_patch.json()["word"] == "проверка"
    assert (
        await client.delete(f"/api/v2/keys/{kid}", headers=headers)
    ).status_code == 204


@pytest.mark.asyncio
async def test_v2_telegram_init_data_auth(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    import hmac
    import json
    import time
    from urllib.parse import urlencode

    bot_token = "123456:ABC-DEF"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", bot_token)
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "42")

    def _sign(auth_date: int) -> str:
        user_json = json.dumps({"id": 42, "first_name": "Admin"})
        params = {"auth_date": str(auth_date), "user": user_json}
        data_check = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        params["hash"] = hmac.new(
            secret, data_check.encode(), hashlib.sha256
        ).hexdigest()
        return urlencode(params)

    fresh_init_data = _sign(int(time.time()))
    res = await client.post(
        "/api/v2/keys",
        headers={"Authorization": f"tma {fresh_init_data}"},
        json={"word": "tmakey", "language": "en"},
    )
    assert res.status_code == 201
    kid = res.json()["id"]

    expired_init_data = _sign(1700000000)
    expired_res = await client.delete(
        f"/api/v2/keys/{kid}", headers={"X-Telegram-Init-Data": expired_init_data}
    )
    assert expired_res.status_code == 403

    assert (
        await client.delete(
            f"/api/v2/keys/{kid}", headers={"X-Telegram-Init-Data": fresh_init_data}
        )
    ).status_code == 204


@pytest.mark.asyncio
async def test_v2_rbac_editor_vs_admin(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOD_API_TOKEN", "admin-secret")
    monkeypatch.setenv("LOD_EDITOR_TOKENS", "editor-secret")
    editor_headers = {"Authorization": "Bearer editor-secret"}
    admin_headers = {"Authorization": "Bearer admin-secret"}

    # Editor can create and update words & definitions
    w_res = await client.post(
        "/api/v2/words",
        headers=editor_headers,
        json={"id_old": 9500, "name": "edword", "type_id": 1, "event_start_id": 1},
    )
    assert w_res.status_code == 201
    wid = w_res.json()["id"]

    w_patch = await client.patch(
        f"/api/v2/words/{wid}", headers=editor_headers, json={"rank": "3.0"}
    )
    assert w_patch.status_code == 200

    # Editor CANNOT delete words or modify system types
    w_del_forbidden = await client.delete(
        f"/api/v2/words/{wid}", headers=editor_headers
    )
    assert w_del_forbidden.status_code == 403

    t_post_forbidden = await client.post(
        "/api/v2/types",
        headers=editor_headers,
        json={
            "type_": "X-Type",
            "type_x": "Pred",
            "group": "Prim",
            "parentable": False,
        },
    )
    assert t_post_forbidden.status_code == 403

    # Admin CAN delete
    w_del_ok = await client.delete(f"/api/v2/words/{wid}", headers=admin_headers)
    assert w_del_ok.status_code == 200
    assert isinstance(w_del_ok.json()["change_id"], int)


@pytest.mark.asyncio
async def test_v2_integrity_error_returns_409(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOD_API_TOKEN", "secret-token")
    headers = {"Authorization": "Bearer secret-token"}

    dup_author = await client.post(
        "/api/v2/authors",
        headers=headers,
        json={"abbreviation": "JCB", "full_name": "Duplicate Author"},
    )
    assert dup_author.status_code == 409


@pytest.mark.asyncio
async def test_v2_event_patch_delete_by_event_id(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOD_API_TOKEN", "secret-token")
    headers = {"Authorization": "Bearer secret-token"}

    e_res = await client.post(
        "/api/v2/events",
        headers=headers,
        json={
            "event_id": 77,
            "name": "Ev77",
            "date": "2026-03-01",
            "definition": "d",
            "annotation": "a",
            "suffix": "s",
        },
    )
    assert e_res.status_code == 201
    assert e_res.json()["id"] != 77

    e_patch = await client.patch(
        "/api/v2/events/77", headers=headers, json={"name": "Ev77-upd"}
    )
    assert e_patch.status_code == 200
    assert e_patch.json()["name"] == "Ev77-upd"

    e_del = await client.delete("/api/v2/events/77", headers=headers)
    assert e_del.status_code == 200
    assert isinstance(e_del.json()["change_id"], int)


@pytest.mark.asyncio
async def test_v2_word_m2m_authors_and_derivatives(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOD_API_TOKEN", "admin-secret")
    monkeypatch.setenv("LOD_EDITOR_TOKENS", "editor-secret")
    editor_headers = {"Authorization": "Bearer editor-secret"}
    admin_headers = {"Authorization": "Bearer admin-secret"}

    w1 = (
        await client.post(
            "/api/v2/words",
            headers=editor_headers,
            json={
                "id_old": 9601,
                "name": "m2mparent",
                "type_id": 1,
                "event_start_id": 1,
            },
        )
    ).json()["id"]
    w2 = (
        await client.post(
            "/api/v2/words",
            headers=editor_headers,
            json={
                "id_old": 9602,
                "name": "m2mchild",
                "type_id": 1,
                "event_start_id": 1,
            },
        )
    ).json()["id"]
    a1 = (
        await client.post(
            "/api/v2/authors",
            headers=editor_headers,
            json={"abbreviation": "M2M", "full_name": "M2M Author"},
        )
    ).json()["id"]

    link_a = await client.post(
        f"/api/v2/words/{w1}/authors/{a1}", headers=editor_headers
    )
    assert link_a.status_code == 204

    link_d = await client.post(
        f"/api/v2/words/{w1}/derivatives/{w2}", headers=editor_headers
    )
    assert link_d.status_code == 204

    detail = (await client.get(f"/api/v2/words/{w1}")).json()
    assert [a["abbreviation"] for a in detail["authors"]] == ["M2M"]
    assert [d["name"] for d in detail["derivatives"]] == ["m2mchild"]

    assert (
        await client.delete(f"/api/v2/words/{w1}/authors/{a1}", headers=admin_headers)
    ).status_code == 204
    assert (
        await client.delete(
            f"/api/v2/words/{w1}/derivatives/{w2}", headers=admin_headers
        )
    ).status_code == 204
