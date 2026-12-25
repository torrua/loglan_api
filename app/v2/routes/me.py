"""API v2 current-user profile and settings routes (/api/v2/me, /api/v2/me/settings)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MeResponse, MeUpdate
from app.users_engine import get_optional_users_db, get_users_db
from app.v2.auth import AuthContext, require_role
from app.v2.users import (
    get_permissions_for_role,
    get_user_by_id,
    get_user_providers,
    get_user_settings,
    now_iso,
    patch_user_settings,
    users_table,
)

require_viewer = require_role("viewer")

router = APIRouter()


async def _build_me_response(
    auth: AuthContext, users_db: AsyncSession | None
) -> MeResponse:
    if auth.user_id is None or users_db is None:
        return MeResponse(
            id=0,
            username=auth.username or auth.actor,
            display_name=auth.actor,
            role=auth.role,
            is_active=True,
            permissions=get_permissions_for_role(auth.role),
            providers=["api_token"],
            settings={},
            created_at=None,
            last_seen_at=None,
        )

    user_row = await get_user_by_id(users_db, auth.user_id)
    if user_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    providers = await get_user_providers(users_db, auth.user_id)
    settings = await get_user_settings(users_db, auth.user_id)
    return MeResponse(
        id=int(user_row["id"]),
        username=str(user_row["username"]),
        display_name=str(user_row["display_name"]),
        role=str(user_row["role"]),
        is_active=bool(user_row["is_active"]),
        permissions=get_permissions_for_role(str(user_row["role"])),
        providers=providers,
        settings=settings,
        created_at=user_row.get("created_at"),
        last_seen_at=user_row.get("last_seen_at"),
    )


@router.get("/me", response_model=MeResponse, summary="Get current user profile")
async def get_me(
    auth: AuthContext = Depends(require_viewer),  # noqa: B008
    users_db: AsyncSession | None = Depends(get_optional_users_db),  # noqa: B008
) -> MeResponse:
    return await _build_me_response(auth, users_db)


@router.patch("/me", response_model=MeResponse, summary="Update current user profile")
async def patch_me(
    payload: MeUpdate,
    auth: AuthContext = Depends(require_viewer),  # noqa: B008
    users_db: AsyncSession = Depends(get_users_db),  # noqa: B008
) -> MeResponse:
    if auth.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Profile updates are not available for static env tokens",
        )
    display_name = payload.display_name.strip()
    if not display_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="display_name must not be empty",
        )
    await users_db.execute(
        update(users_table)
        .where(users_table.c.id == auth.user_id)
        .values(display_name=display_name, updated_at=now_iso())
    )
    await users_db.commit()
    return await _build_me_response(auth, users_db)


@router.get(
    "/me/settings",
    response_model=dict[str, Any],
    summary="Get current user settings",
)
async def get_me_settings(
    auth: AuthContext = Depends(require_viewer),  # noqa: B008
    users_db: AsyncSession | None = Depends(get_optional_users_db),  # noqa: B008
) -> dict[str, Any]:
    if auth.user_id is None or users_db is None:
        return {}
    return await get_user_settings(users_db, auth.user_id)


@router.patch(
    "/me/settings",
    response_model=dict[str, Any],
    summary="Shallow-merge current user settings (null deletes key)",
)
async def patch_me_settings(
    updates: dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_viewer),  # noqa: B008
    users_db: AsyncSession = Depends(get_users_db),  # noqa: B008
) -> dict[str, Any]:
    if auth.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Settings updates are not available for static env tokens",
        )
    return await patch_user_settings(users_db, auth.user_id, updates)
