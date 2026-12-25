"""Pytest integration tests for USERS_DATABASE_URL auth, /api/v2/me, and /api/v2/me/settings."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import AsyncGenerator
from datetime import date
from urllib.parse import urlencode

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from loglan_core import Base as CoreBase, Event, Type, Word
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.engine import get_db
from app.users_engine import get_optional_users_db, get_users_db
from app.v2.audit import audit_metadata, change_log_table
from app.v2.users import (
    api_tokens_table,
    hash_token,
    now_iso,
    users_metadata,
    users_table,
)
from main import app


def _make_tma_init_data(
    bot_token: str,
    user_id: int,
    username: str = "alice",
    first_name: str = "Alice",
    auth_date: int | None = None,
) -> str:
    payload: dict[str, str] = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "user": json.dumps(
            {"id": user_id, "username": username, "first_name": first_name}
        ),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(payload.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    payload["hash"] = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    return urlencode(payload)


@pytest_asyncio.fixture
async def users_env(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[tuple[AsyncClient, async_sessionmaker, async_sessionmaker], None]:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-bot-token")
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "1001")
    monkeypatch.setenv("TELEGRAM_EDITOR_IDS", "1002")
    monkeypatch.setenv("LOD_ADMIN_TOKENS", "env-admin-secret")
    monkeypatch.setenv("LOD_TOKEN_LABELS", json.dumps({"env-admin-secret": "env-adm"}))

    lod_engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    lod_maker = async_sessionmaker(bind=lod_engine, future=True, expire_on_commit=False)
    async with lod_engine.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)
        await conn.run_sync(audit_metadata.create_all)
    async with lod_maker() as s:
        s.add_all(
            [
                Event(
                    id=1,
                    event_id=1,
                    name="Init",
                    date=date(2020, 1, 1),
                    definition="Init",
                    annotation="Init",
                    suffix="",
                ),
                Type(
                    id=1,
                    type_="C-Prim",
                    type_x="Prim",
                    group="Prim",
                    parentable=True,
                ),
                Word(
                    id=1,
                    name="satci",
                    type_id=1,
                    event_start_id=1,
                    year=1960,
                    id_old=1,
                    tid_old=1,
                ),
            ]
        )
        await s.commit()

    users_engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    users_maker = async_sessionmaker(
        bind=users_engine, future=True, expire_on_commit=False
    )
    async with users_engine.begin() as conn:
        await conn.run_sync(users_metadata.create_all)

    async def _override_lod_db() -> AsyncGenerator[object, None]:
        async with lod_maker() as session:
            yield session

    async def _override_users_db() -> AsyncGenerator[object, None]:
        async with users_maker() as session:
            yield session

    app.dependency_overrides[get_db] = _override_lod_db
    app.dependency_overrides[get_users_db] = _override_users_db
    app.dependency_overrides[get_optional_users_db] = _override_users_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, lod_maker, users_maker

    app.dependency_overrides.clear()
    await users_engine.dispose()
    await lod_engine.dispose()


@pytest.mark.asyncio
async def test_me_requires_auth(
    users_env: tuple[AsyncClient, async_sessionmaker, async_sessionmaker],
) -> None:
    client, _, _ = users_env
    res = await client.get("/api/v2/me")
    assert res.status_code == 401
    assert res.json()["type"] == "auth-required"


@pytest.mark.asyncio
async def test_telegram_auto_provisioning_and_roles(
    users_env: tuple[AsyncClient, async_sessionmaker, async_sessionmaker],
) -> None:
    client, _, _ = users_env
    tma_viewer = _make_tma_init_data("test-bot-token", 9999, "bob", "Bob")
    tma_admin = _make_tma_init_data("test-bot-token", 1001, "torrua", "Torrua")

    r_viewer = await client.get(
        "/api/v2/me", headers={"Authorization": f"tma {tma_viewer}"}
    )
    assert r_viewer.status_code == 200
    v_body = r_viewer.json()
    assert v_body["username"] == "tg_9999"
    assert v_body["display_name"] == "Bob"
    assert v_body["role"] == "viewer"
    assert v_body["permissions"] == []
    assert v_body["providers"] == ["telegram"]

    r_admin = await client.get(
        "/api/v2/me", headers={"X-Telegram-Init-Data": tma_admin}
    )
    assert r_admin.status_code == 200
    a_body = r_admin.json()
    assert a_body["role"] == "admin"
    assert "words:delete" in a_body["permissions"]
    assert "users:manage" in a_body["permissions"]

    # Viewer cannot mutate words
    r_forbidden = await client.patch(
        "/api/v2/words/1",
        json={"year": 1970},
        headers={"Authorization": f"tma {tma_viewer}"},
    )
    assert r_forbidden.status_code == 403


@pytest.mark.asyncio
async def test_me_profile_and_settings_merge_and_delete(
    users_env: tuple[AsyncClient, async_sessionmaker, async_sessionmaker],
) -> None:
    client, _, _ = users_env
    tma = _make_tma_init_data("test-bot-token", 1002, "ed", "Ed")
    headers = {"Authorization": f"tma {tma}"}

    p_res = await client.patch(
        "/api/v2/me", json={"display_name": "Editor One"}, headers=headers
    )
    assert p_res.status_code == 200
    assert p_res.json()["display_name"] == "Editor One"
    assert p_res.json()["role"] == "editor"

    s1 = await client.patch(
        "/api/v2/me/settings",
        json={"theme": "dark", "locale": "ru", "prefs": {"showTypeTag": True}},
        headers=headers,
    )
    assert s1.status_code == 200
    assert s1.json()["theme"] == "dark"

    s2 = await client.patch(
        "/api/v2/me/settings",
        json={"theme": "light", "locale": None},
        headers=headers,
    )
    assert s2.status_code == 200
    assert s2.json() == {"theme": "light", "prefs": {"showTypeTag": True}}

    bad = await client.patch(
        "/api/v2/me/settings", json={"evil_key": 123}, headers=headers
    )
    assert bad.status_code == 400


@pytest.mark.asyncio
async def test_env_token_returns_synthetic_profile(
    users_env: tuple[AsyncClient, async_sessionmaker, async_sessionmaker],
) -> None:
    client, _, _ = users_env
    headers = {"Authorization": "Bearer env-admin-secret"}
    res = await client.get("/api/v2/me", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["id"] == 0
    assert body["role"] == "admin"
    assert body["display_name"] == "env-adm"
    assert body["providers"] == ["api_token"]

    patch_res = await client.patch(
        "/api/v2/me", json={"display_name": "X"}, headers=headers
    )
    assert patch_res.status_code == 400


@pytest.mark.asyncio
async def test_db_api_token_actor_user_id_revocation_and_disabled_user(
    users_env: tuple[AsyncClient, async_sessionmaker, async_sessionmaker],
) -> None:
    client, lod_maker, users_maker = users_env
    raw_token = "lod_test_token_value_1234567890"
    now = now_iso()
    async with users_maker() as s:
        uid = int(
            await s.scalar(
                insert(users_table)
                .values(
                    username="alice",
                    display_name="Alice Editor",
                    role="editor",
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                )
                .returning(users_table.c.id)
            )
            or 0
        )
        await s.execute(
            insert(api_tokens_table).values(
                user_id=uid,
                token_prefix="lod_test",
                token_hash=hash_token(raw_token),
                label="Desktop",
                created_at=now,
            )
        )
        await s.commit()

    # Works via X-API-Key and records actor + actor_user_id in change_log
    w_res = await client.patch(
        "/api/v2/words/1",
        json={"year": 1999},
        headers={"X-API-Key": raw_token},
    )
    assert w_res.status_code == 200
    async with lod_maker() as ls:
        row = (
            await ls.execute(
                select(change_log_table.c.actor, change_log_table.c.actor_user_id)
            )
        ).first()
    assert row is not None
    assert row[0] == "Alice Editor"
    assert row[1] == uid

    # Deactivated user gets 403 user-disabled
    async with users_maker() as s:
        await s.execute(
            update(users_table).where(users_table.c.id == uid).values(is_active=False)
        )
        await s.commit()
    disabled_res = await client.get(
        "/api/v2/me", headers={"Authorization": f"Bearer {raw_token}"}
    )
    assert disabled_res.status_code == 403
    assert disabled_res.json()["type"] == "user-disabled"

    # Revoked token stops working (403 auth-invalid)
    async with users_maker() as s:
        await s.execute(
            update(users_table).where(users_table.c.id == uid).values(is_active=True)
        )
        await s.execute(
            update(api_tokens_table)
            .where(api_tokens_table.c.user_id == uid)
            .values(revoked_at=now_iso())
        )
        await s.commit()
    revoked_res = await client.get(
        "/api/v2/me", headers={"Authorization": f"Bearer {raw_token}"}
    )
    assert revoked_res.status_code == 403
    assert revoked_res.json()["type"] == "auth-invalid"
