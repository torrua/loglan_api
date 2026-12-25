"""Pytest integration tests for admin user and API token management (/api/v2/users/*)."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.users_engine import get_optional_users_db, get_users_db
from app.v2.users import users_metadata
from main import app


@pytest_asyncio.fixture
async def admin_users_client(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[AsyncClient, None]:
    monkeypatch.setenv("LOD_ADMIN_TOKENS", "env-admin-secret")
    monkeypatch.setenv("LOD_EDITOR_TOKENS", "env-editor-secret")

    users_engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    users_maker = async_sessionmaker(
        bind=users_engine, future=True, expire_on_commit=False
    )
    async with users_engine.begin() as conn:
        await conn.run_sync(users_metadata.create_all)

    async def _override_users_db() -> AsyncGenerator[object, None]:
        async with users_maker() as session:
            yield session

    app.dependency_overrides[get_users_db] = _override_users_db
    app.dependency_overrides[get_optional_users_db] = _override_users_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client

    app.dependency_overrides.clear()
    await users_engine.dispose()


_ADMIN = {"Authorization": "Bearer env-admin-secret"}
_EDITOR = {"Authorization": "Bearer env-editor-secret"}


@pytest.mark.asyncio
async def test_users_endpoints_require_admin(admin_users_client: AsyncClient) -> None:
    assert (await admin_users_client.get("/api/v2/users")).status_code == 401
    assert (
        await admin_users_client.get("/api/v2/users", headers=_EDITOR)
    ).status_code == 403


@pytest.mark.asyncio
async def test_create_list_filter_and_duplicate_user(
    admin_users_client: AsyncClient,
) -> None:
    r_create = await admin_users_client.post(
        "/api/v2/users",
        json={"username": "bob", "display_name": "Bob", "role": "editor"},
        headers=_ADMIN,
    )
    assert r_create.status_code == 201
    bob = r_create.json()
    assert bob["username"] == "bob"
    assert bob["role"] == "editor"
    assert bob["is_active"] is True

    # Duplicate username -> 409
    r_dup = await admin_users_client.post(
        "/api/v2/users",
        json={"username": "bob", "display_name": "Bob2", "role": "viewer"},
        headers=_ADMIN,
    )
    assert r_dup.status_code == 409

    r_list = await admin_users_client.get(
        "/api/v2/users?q=bo&role=editor&is_active=true", headers=_ADMIN
    )
    assert r_list.status_code == 200
    assert r_list.json()["total"] == 1
    assert r_list.json()["data"][0]["username"] == "bob"


@pytest.mark.asyncio
async def test_last_admin_protection(admin_users_client: AsyncClient) -> None:
    r_adm = await admin_users_client.post(
        "/api/v2/users",
        json={"username": "adm1", "display_name": "Admin 1", "role": "admin"},
        headers=_ADMIN,
    )
    adm1_id = r_adm.json()["id"]

    # Cannot demote or deactivate the sole active admin
    r_demote = await admin_users_client.patch(
        f"/api/v2/users/{adm1_id}", json={"role": "editor"}, headers=_ADMIN
    )
    assert r_demote.status_code == 409
    assert r_demote.json()["type"] == "cannot-demote-last-admin"

    r_disable = await admin_users_client.patch(
        f"/api/v2/users/{adm1_id}", json={"is_active": False}, headers=_ADMIN
    )
    assert r_disable.status_code == 409
    assert r_disable.json()["type"] == "cannot-demote-last-admin"

    # Once a second admin exists, demoting the first succeeds
    r_adm2 = await admin_users_client.post(
        "/api/v2/users",
        json={"username": "adm2", "display_name": "Admin 2", "role": "admin"},
        headers=_ADMIN,
    )
    assert r_adm2.status_code == 201
    r_ok = await admin_users_client.patch(
        f"/api/v2/users/{adm1_id}", json={"role": "editor"}, headers=_ADMIN
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["role"] == "editor"


@pytest.mark.asyncio
async def test_token_lifecycle_issue_use_list_revoke(
    admin_users_client: AsyncClient,
) -> None:
    r_user = await admin_users_client.post(
        "/api/v2/users",
        json={"username": "desk", "display_name": "Desktop", "role": "editor"},
        headers=_ADMIN,
    )
    uid = r_user.json()["id"]

    r_tok = await admin_users_client.post(
        f"/api/v2/users/{uid}/tokens",
        json={"label": "Windows PC"},
        headers=_ADMIN,
    )
    assert r_tok.status_code == 201
    tok_body = r_tok.json()
    raw_token = tok_body["token"]
    tok_id = tok_body["id"]
    assert raw_token.startswith("lod_")
    assert tok_body["token_prefix"] == raw_token[:12]

    # Token works on /api/v2/me
    r_me = await admin_users_client.get(
        "/api/v2/me", headers={"Authorization": f"Bearer {raw_token}"}
    )
    assert r_me.status_code == 200
    assert r_me.json()["id"] == uid
    assert "api_token" in r_me.json()["providers"]

    # Listing tokens never exposes raw token or token_hash
    r_list = await admin_users_client.get(f"/api/v2/users/{uid}/tokens", headers=_ADMIN)
    assert r_list.status_code == 200
    item = r_list.json()[0]
    assert "token" not in item
    assert "token_hash" not in item
    assert item["revoked_at"] is None

    # Revoke token (idempotent second DELETE keeps original revoked_at)
    r_del = await admin_users_client.delete(
        f"/api/v2/users/{uid}/tokens/{tok_id}", headers=_ADMIN
    )
    assert r_del.status_code == 204
    first_revoked_at = (
        await admin_users_client.get(f"/api/v2/users/{uid}/tokens", headers=_ADMIN)
    ).json()[0]["revoked_at"]
    assert first_revoked_at is not None

    r_del_again = await admin_users_client.delete(
        f"/api/v2/users/{uid}/tokens/{tok_id}", headers=_ADMIN
    )
    assert r_del_again.status_code == 204
    second_revoked_at = (
        await admin_users_client.get(f"/api/v2/users/{uid}/tokens", headers=_ADMIN)
    ).json()[0]["revoked_at"]
    assert second_revoked_at == first_revoked_at

    # Invalid or past expires_at is rejected with 400
    r_bad_exp = await admin_users_client.post(
        f"/api/v2/users/{uid}/tokens",
        json={"label": "Bad", "expires_at": "not-a-date"},
        headers=_ADMIN,
    )
    assert r_bad_exp.status_code == 400
    r_past_exp = await admin_users_client.post(
        f"/api/v2/users/{uid}/tokens",
        json={"label": "Past", "expires_at": "2020-01-01T00:00:00Z"},
        headers=_ADMIN,
    )
    assert r_past_exp.status_code == 400

    # Revoked token is rejected
    r_after = await admin_users_client.get(
        "/api/v2/me", headers={"Authorization": f"Bearer {raw_token}"}
    )
    assert r_after.status_code == 403
    assert r_after.json()["type"] == "auth-invalid"
