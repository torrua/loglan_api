"""API v2 admin endpoints for managing users, roles, and API tokens."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ApiTokenCreate,
    ApiTokenCreatedResponse,
    ApiTokenItem,
    PaginatedResponse,
    UserAdminCreate,
    UserAdminItem,
    UserAdminUpdate,
)
from app.users_engine import get_users_db
from app.v2.auth import AuthContext
from app.v2.common import require_admin
from app.v2.users import (
    api_tokens_table,
    get_user_by_id,
    get_user_providers,
    get_users_providers_batch,
    hash_token,
    now_iso,
    users_table,
)

router = APIRouter()


async def _to_admin_item(db: AsyncSession, row: dict[str, Any]) -> UserAdminItem:
    uid = int(row["id"])
    providers = await get_user_providers(db, uid)
    return UserAdminItem(
        id=uid,
        username=str(row["username"]),
        display_name=str(row["display_name"]),
        role=str(row["role"]),
        is_active=bool(row["is_active"]),
        providers=providers,
        created_at=str(row["created_at"]),
        last_seen_at=row.get("last_seen_at"),
    )


async def _count_other_active_admins(db: AsyncSession, exclude_user_id: int) -> int:
    stmt = select(users_table.c.id).where(
        users_table.c.role == "admin",
        users_table.c.is_active.is_(True),
        users_table.c.id != exclude_user_id,
    )
    bind = db.get_bind()
    if bind is not None and bind.dialect.name != "sqlite":
        stmt = stmt.with_for_update()
    rows = (await db.execute(stmt)).all()
    return len(rows)


def _normalize_expires_at(raw_value: str | None) -> str | None:
    if raw_value is None:
        return None
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    try:
        parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="expires_at must be a valid ISO-8601 timestamp",
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    if parsed <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="expires_at must be in the future",
        )
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


@router.get(
    "/users",
    response_model=PaginatedResponse[UserAdminItem],
    summary="List users (admin)",
)
async def list_users(
    q: str | None = None,
    role: str | None = Query(default=None, pattern="^(viewer|editor|admin)$"),
    is_active: bool | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    users_db: AsyncSession = Depends(get_users_db),  # noqa: B008
) -> PaginatedResponse[UserAdminItem]:
    conditions: list[Any] = []
    if q and q.strip():
        escaped = (
            q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        conditions.append(
            or_(
                users_table.c.username.ilike(pattern, escape="\\"),
                users_table.c.display_name.ilike(pattern, escape="\\"),
            )
        )
    if role is not None:
        conditions.append(users_table.c.role == role)
    if is_active is not None:
        conditions.append(users_table.c.is_active.is_(is_active))

    count_stmt = select(func.count(users_table.c.id))  # pylint: disable=not-callable
    list_stmt = select(users_table).order_by(users_table.c.id.asc())
    if conditions:
        count_stmt = count_stmt.where(*conditions)
        list_stmt = list_stmt.where(*conditions)

    total = int((await users_db.scalar(count_stmt)) or 0)
    rows = (await users_db.execute(list_stmt.limit(limit).offset(offset))).all()
    row_dicts = [dict(r._mapping) for r in rows]  # pylint: disable=protected-access
    providers_map = await get_users_providers_batch(
        users_db, [int(d["id"]) for d in row_dicts]
    )
    items = [
        UserAdminItem(
            id=int(d["id"]),
            username=str(d["username"]),
            display_name=str(d["display_name"]),
            role=str(d["role"]),
            is_active=bool(d["is_active"]),
            providers=providers_map.get(int(d["id"]), []),
            created_at=str(d["created_at"]),
            last_seen_at=d.get("last_seen_at"),
        )
        for d in row_dicts
    ]
    return PaginatedResponse(
        total=total,
        count=len(items),
        limit=limit,
        offset=offset,
        data=items,
    )


@router.post(
    "/users",
    response_model=UserAdminItem,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user manually (admin)",
)
async def create_user(
    payload: UserAdminCreate,
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    users_db: AsyncSession = Depends(get_users_db),  # noqa: B008
) -> UserAdminItem:
    username = payload.username.strip()
    display_name = payload.display_name.strip()
    if not username or not display_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="username and display_name must not be empty",
        )
    now = now_iso()
    try:
        user_id = int(
            await users_db.scalar(
                insert(users_table)
                .values(
                    username=username,
                    display_name=display_name,
                    role=payload.role,
                    is_active=payload.is_active,
                    created_at=now,
                    updated_at=now,
                )
                .returning(users_table.c.id)
            )
            or 0
        )
        await users_db.commit()
    except IntegrityError as exc:
        await users_db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Username '{username}' is already taken",
        ) from exc

    row = await get_user_by_id(users_db, user_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load created user",
        )
    return await _to_admin_item(users_db, row)


@router.patch(
    "/users/{user_id}",
    response_model=UserAdminItem,
    summary="Update user display_name, role, or is_active (admin)",
)
async def update_user(
    user_id: int,
    payload: UserAdminUpdate,
    auth: AuthContext = Depends(require_admin),  # noqa: B008
    users_db: AsyncSession = Depends(get_users_db),  # noqa: B008
) -> UserAdminItem:
    current = await get_user_by_id(users_db, user_id)
    if current is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )

    updates: dict[str, Any] = {}
    if payload.display_name is not None:
        cleaned_name = payload.display_name.strip()
        if not cleaned_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="display_name must not be empty",
            )
        updates["display_name"] = cleaned_name
    if payload.role is not None:
        updates["role"] = payload.role
    if payload.is_active is not None:
        updates["is_active"] = payload.is_active

    new_role = str(updates.get("role", current["role"]))
    new_active = bool(updates.get("is_active", current["is_active"]))

    if auth.user_id == user_id and not new_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="cannot-demote-last-admin: Cannot deactivate your own account",
        )

    if current["role"] == "admin" and bool(current["is_active"]):
        if new_role != "admin" or not new_active:
            other_admins = await _count_other_active_admins(users_db, user_id)
            if other_admins == 0:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "cannot-demote-last-admin: "
                        "Cannot demote or deactivate the last active admin"
                    ),
                )

    if updates:
        updates["updated_at"] = now_iso()
        await users_db.execute(
            update(users_table).where(users_table.c.id == user_id).values(**updates)
        )
        await users_db.commit()

    refreshed = await get_user_by_id(users_db, user_id)
    if refreshed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    return await _to_admin_item(users_db, refreshed)


@router.get(
    "/users/{user_id}/tokens",
    response_model=list[ApiTokenItem],
    summary="List API tokens for a user (admin)",
)
async def list_user_tokens(
    user_id: int,
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    users_db: AsyncSession = Depends(get_users_db),  # noqa: B008
) -> list[ApiTokenItem]:
    if await get_user_by_id(users_db, user_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    rows = (
        await users_db.execute(
            select(
                api_tokens_table.c.id,
                api_tokens_table.c.token_prefix,
                api_tokens_table.c.label,
                api_tokens_table.c.expires_at,
                api_tokens_table.c.revoked_at,
                api_tokens_table.c.created_at,
                api_tokens_table.c.last_used_at,
            )
            .where(api_tokens_table.c.user_id == user_id)
            .order_by(api_tokens_table.c.id.desc())
        )
    ).all()
    return [
        ApiTokenItem(
            id=int(r.id),
            token_prefix=str(r.token_prefix),
            label=str(r.label),
            expires_at=r.expires_at,
            revoked_at=r.revoked_at,
            created_at=str(r.created_at),
            last_used_at=r.last_used_at,
        )
        for r in rows
    ]


@router.post(
    "/users/{user_id}/tokens",
    response_model=ApiTokenCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Issue a new API token for a user (admin)",
)
async def create_user_token(
    user_id: int,
    payload: ApiTokenCreate,
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    users_db: AsyncSession = Depends(get_users_db),  # noqa: B008
) -> ApiTokenCreatedResponse:
    if await get_user_by_id(users_db, user_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    expires_at = _normalize_expires_at(payload.expires_at)
    raw_token = f"lod_{secrets.token_urlsafe(32)}"
    token_prefix = raw_token[:12]
    token_hash = hash_token(raw_token)
    now = now_iso()
    label = payload.label.strip() or "default"

    token_id = int(
        await users_db.scalar(
            insert(api_tokens_table)
            .values(
                user_id=user_id,
                token_prefix=token_prefix,
                token_hash=token_hash,
                label=label,
                expires_at=expires_at,
                revoked_at=None,
                created_at=now,
                last_used_at=None,
            )
            .returning(api_tokens_table.c.id)
        )
        or 0
    )
    await users_db.commit()
    return ApiTokenCreatedResponse(
        id=token_id,
        token_prefix=token_prefix,
        label=label,
        expires_at=expires_at,
        revoked_at=None,
        created_at=now,
        last_used_at=None,
        token=raw_token,
    )


@router.delete(
    "/users/{user_id}/tokens/{token_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke an API token (admin)",
)
async def revoke_user_token(
    user_id: int,
    token_id: int,
    _auth: AuthContext = Depends(require_admin),  # noqa: B008
    users_db: AsyncSession = Depends(get_users_db),  # noqa: B008
) -> Response:
    exists = await users_db.scalar(
        select(api_tokens_table.c.id).where(
            api_tokens_table.c.id == token_id,
            api_tokens_table.c.user_id == user_id,
        )
    )
    if exists is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Token not found"
        )
    await users_db.execute(
        update(api_tokens_table)
        .where(
            api_tokens_table.c.id == token_id,
            api_tokens_table.c.user_id == user_id,
            api_tokens_table.c.revoked_at.is_(None),
        )
        .values(revoked_at=now_iso())
    )
    await users_db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
