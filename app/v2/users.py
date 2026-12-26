"""Users database schema, token/identity resolution, permissions, and settings helpers."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    delete,
    insert,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

users_metadata = MetaData()

_PK_INT = BigInteger().with_variant(Integer, "sqlite")

users_table = Table(
    "users",
    users_metadata,
    Column("id", _PK_INT, primary_key=True, autoincrement=True),
    Column("username", String(64), nullable=False, unique=True),
    Column("display_name", String(120), nullable=False),
    Column(
        "role",
        String(16),
        nullable=False,
        server_default="viewer",
    ),
    Column("is_active", Boolean, nullable=False, server_default="1"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    Column("last_seen_at", Text, nullable=True),
    CheckConstraint("role IN ('viewer', 'editor', 'admin')", name="ck_users_role"),
    Index("idx_users_role", "role"),
    Index("idx_users_active", "is_active"),
)

user_identities_table = Table(
    "user_identities",
    users_metadata,
    Column("id", _PK_INT, primary_key=True, autoincrement=True),
    Column(
        "user_id",
        _PK_INT,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("provider", String(32), nullable=False),
    Column("external_id", String(255), nullable=False),
    Column("label", String(120), nullable=True),
    Column("meta_json", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("last_used_at", Text, nullable=True),
    CheckConstraint("provider IN ('telegram')", name="ck_user_identities_provider"),
    UniqueConstraint("provider", "external_id", name="uq_user_identities_provider_ext"),
    Index("idx_user_identities_user", "user_id"),
)

api_tokens_table = Table(
    "api_tokens",
    users_metadata,
    Column("id", _PK_INT, primary_key=True, autoincrement=True),
    Column(
        "user_id",
        _PK_INT,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("token_prefix", String(16), nullable=False),
    Column("token_hash", String(64), nullable=False, unique=True),
    Column("label", String(120), nullable=False, server_default="default"),
    Column("expires_at", Text, nullable=True),
    Column("revoked_at", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("last_used_at", Text, nullable=True),
    Index("idx_api_tokens_user", "user_id"),
)

user_settings_table = Table(
    "user_settings",
    users_metadata,
    Column(
        "user_id",
        _PK_INT,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("key", String(64), primary_key=True),
    Column("value_json", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)

ALLOWED_SETTING_KEYS: frozenset[str] = frozenset(
    {"theme", "locale", "prefs", "readonly", "sidebar_width"}
)
MAX_SETTING_VALUE_BYTES = 16 * 1024
MAX_SETTINGS_PER_USER = 50
_LAST_SEEN_THROTTLE = timedelta(minutes=5)

_ROLE_PERMISSIONS: dict[str, list[str]] = {
    "viewer": [],
    "editor": [
        "words:write",
        "authors:write",
        "changes:read",
        "changes:restore",
        "sync:push",
    ],
    "admin": [
        "words:write",
        "words:delete",
        "authors:write",
        "meta:write",
        "changes:read",
        "changes:restore",
        "sync:push",
        "users:manage",
    ],
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def get_permissions_for_role(role: str) -> list[str]:
    return list(_ROLE_PERMISSIONS.get(role, []))


def _is_older_than_throttle(ts_raw: str | None) -> bool:
    if not ts_raw:
        return True
    try:
        parsed = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - parsed >= _LAST_SEEN_THROTTLE
    except ValueError:
        return True


def _row_to_dict(row: Any) -> dict[str, Any]:
    res: dict[str, Any] = dict(row._mapping)  # pylint: disable=protected-access
    return res


def _parse_csv_set(env_name: str) -> set[str]:
    raw = os.getenv(env_name, "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def _default_role_for_telegram(tg_id: int) -> str:
    admin_ids = {int(x) for x in _parse_csv_set("TELEGRAM_ADMIN_IDS") if x.isdigit()}
    if tg_id in admin_ids:
        return "admin"
    editor_ids = {int(x) for x in _parse_csv_set("TELEGRAM_EDITOR_IDS") if x.isdigit()}
    if tg_id in editor_ids:
        return "editor"
    env_default = os.getenv("DEFAULT_USER_ROLE", "viewer").strip().lower()
    return env_default if env_default in _ROLE_PERMISSIONS else "viewer"


async def resolve_or_provision_telegram_user(
    db: AsyncSession,
    tg_id: int,
    username: str | None,
    first_name: str | None = None,
    last_name: str | None = None,
) -> dict[str, Any]:
    """Find or auto-provision a user linked to a Telegram identity."""
    ext_id = str(tg_id)
    now = now_iso()

    stmt = (
        select(
            users_table,
            user_identities_table.c.id.label("identity_id"),
            user_identities_table.c.last_used_at.label("identity_last_used_at"),
        )
        .join(
            user_identities_table, user_identities_table.c.user_id == users_table.c.id
        )
        .where(
            user_identities_table.c.provider == "telegram",
            user_identities_table.c.external_id == ext_id,
        )
    )
    row = (await db.execute(stmt)).first()

    if row is None:
        base_username = f"tg_{tg_id}"
        parts = [p.strip() for p in (first_name, last_name) if p and p.strip()]
        display_name = (
            " ".join(parts)
            if parts
            else (username.strip() if username else base_username)
        )[:120]
        role = _default_role_for_telegram(tg_id)
        meta = {
            "username": username,
            "first_name": first_name,
            "last_name": last_name,
        }
        try:
            async with db.begin_nested():
                user_id = int(
                    await db.scalar(
                        insert(users_table)
                        .values(
                            username=base_username,
                            display_name=display_name,
                            role=role,
                            is_active=True,
                            created_at=now,
                            updated_at=now,
                            last_seen_at=now,
                        )
                        .returning(users_table.c.id)
                    )
                    or 0
                )
                await db.execute(
                    insert(user_identities_table).values(
                        user_id=user_id,
                        provider="telegram",
                        external_id=ext_id,
                        label=f"@{username}" if username else base_username,
                        meta_json=json.dumps(meta, ensure_ascii=False),
                        created_at=now,
                        last_used_at=now,
                    )
                )
            await db.commit()
        except IntegrityError:
            await db.rollback()
        row = (await db.execute(stmt)).first()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to provision Telegram user",
            )
        return _row_to_dict(row)

    user_dict = _row_to_dict(row)
    changed = False
    if _is_older_than_throttle(user_dict.get("last_seen_at")):
        await db.execute(
            update(users_table)
            .where(users_table.c.id == user_dict["id"])
            .values(last_seen_at=now)
        )
        changed = True
    if _is_older_than_throttle(user_dict.get("identity_last_used_at")):
        await db.execute(
            update(user_identities_table)
            .where(user_identities_table.c.id == user_dict["identity_id"])
            .values(last_used_at=now)
        )
        changed = True
    if changed:
        await db.commit()
    return user_dict


async def resolve_api_token_user(
    db: AsyncSession, raw_token: str
) -> dict[str, Any] | None:
    """Resolve an active api_token by SHA-256 hash and return its owner dict, or None."""
    token_hash = hash_token(raw_token)
    stmt = (
        select(
            users_table,
            api_tokens_table.c.id.label("token_id"),
            api_tokens_table.c.expires_at.label("token_expires_at"),
            api_tokens_table.c.revoked_at.label("token_revoked_at"),
            api_tokens_table.c.last_used_at.label("token_last_used_at"),
        )
        .join(api_tokens_table, api_tokens_table.c.user_id == users_table.c.id)
        .where(api_tokens_table.c.token_hash == token_hash)
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        return None
    data = _row_to_dict(row)
    if data.get("token_revoked_at") is not None:
        return None
    expires_raw = data.get("token_expires_at")
    if expires_raw:
        try:
            exp = datetime.fromisoformat(str(expires_raw).replace("Z", "+00:00"))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp <= datetime.now(timezone.utc):
                return None
        except ValueError:
            return None

    now = now_iso()
    changed = False
    if _is_older_than_throttle(data.get("last_seen_at")):
        await db.execute(
            update(users_table)
            .where(users_table.c.id == data["id"])
            .values(last_seen_at=now)
        )
        changed = True
    if _is_older_than_throttle(data.get("token_last_used_at")):
        await db.execute(
            update(api_tokens_table)
            .where(api_tokens_table.c.id == data["token_id"])
            .values(last_used_at=now)
        )
        changed = True
    if changed:
        await db.commit()
    return data


async def get_user_providers(db: AsyncSession, user_id: int) -> list[str]:
    batch = await get_users_providers_batch(db, [user_id])
    return batch.get(user_id, [])


async def get_users_providers_batch(
    db: AsyncSession, user_ids: list[int]
) -> dict[int, list[str]]:
    """Fetch providers for many users in 2 queries (eliminates N+1 in list_users)."""
    result: dict[int, list[str]] = {uid: [] for uid in user_ids}
    if not user_ids:
        return result
    id_rows = (
        await db.execute(
            select(user_identities_table.c.user_id, user_identities_table.c.provider)
            .where(user_identities_table.c.user_id.in_(user_ids))
            .distinct()
        )
    ).all()
    for row in id_rows:
        uid = int(row[0])
        result[uid].append(str(row[1]))
    tok_rows = (
        await db.execute(
            select(api_tokens_table.c.user_id)
            .where(
                api_tokens_table.c.user_id.in_(user_ids),
                api_tokens_table.c.revoked_at.is_(None),
            )
            .distinct()
        )
    ).all()
    for row in tok_rows:
        result[int(row[0])].append("api_token")
    return result


async def get_user_settings(db: AsyncSession, user_id: int) -> dict[str, Any]:
    rows = (
        await db.execute(
            select(user_settings_table.c.key, user_settings_table.c.value_json).where(
                user_settings_table.c.user_id == user_id
            )
        )
    ).all()
    result: dict[str, Any] = {}
    for key, value_json in rows:
        try:
            result[str(key)] = json.loads(str(value_json))
        except json.JSONDecodeError:
            result[str(key)] = None
    return result


async def patch_user_settings(
    db: AsyncSession, user_id: int, updates: dict[str, Any]
) -> dict[str, Any]:
    """Shallow-merge user settings with allowlist, size, and key-count checks."""
    invalid_keys = [k for k in updates if k not in ALLOWED_SETTING_KEYS]
    if invalid_keys:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported setting keys: {', '.join(sorted(invalid_keys))}",
        )

    existing = await get_user_settings(db, user_id)
    now = now_iso()

    for key, value in updates.items():
        if value is None:
            await db.execute(
                delete(user_settings_table).where(
                    user_settings_table.c.user_id == user_id,
                    user_settings_table.c.key == key,
                )
            )
            existing.pop(key, None)
            continue

        encoded = json.dumps(value, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > MAX_SETTING_VALUE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Setting '{key}' exceeds maximum size of {MAX_SETTING_VALUE_BYTES} bytes",
            )
        if key not in existing and len(existing) >= MAX_SETTINGS_PER_USER:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Maximum number of settings ({MAX_SETTINGS_PER_USER}) exceeded",
            )

        if key in existing:
            await db.execute(
                update(user_settings_table)
                .where(
                    user_settings_table.c.user_id == user_id,
                    user_settings_table.c.key == key,
                )
                .values(value_json=encoded, updated_at=now)
            )
        else:
            await db.execute(
                insert(user_settings_table).values(
                    user_id=user_id,
                    key=key,
                    value_json=encoded,
                    updated_at=now,
                )
            )
        existing[key] = value

    await db.commit()
    return existing


async def get_user_by_id(db: AsyncSession, user_id: int) -> dict[str, Any] | None:
    row = (
        await db.execute(select(users_table).where(users_table.c.id == user_id))
    ).first()
    return _row_to_dict(row) if row is not None else None
