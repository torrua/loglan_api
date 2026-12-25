"""Role-based (viewer / editor / admin) Bearer, API-Key, and Telegram Mini App auth."""

from __future__ import annotations

import hmac
import json
import os
import time
import hashlib
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from urllib.parse import parse_qsl

from fastapi import Depends, Header, HTTPException, Security, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.users_engine import get_optional_users_db
from app.v2.users import (
    resolve_api_token_user,
    resolve_or_provision_telegram_user,
)

bearer_scheme = HTTPBearer(auto_error=False)
api_key_scheme = APIKeyHeader(
    name="X-API-Key", scheme_name="APIKeyHeader", auto_error=False
)
telegram_init_data_scheme = APIKeyHeader(
    name="X-Telegram-Init-Data", scheme_name="TelegramInitData", auto_error=False
)

Role = Literal["viewer", "editor", "admin"]
_ROLE_RANK: dict[Role, int] = {"viewer": 0, "editor": 1, "admin": 2}


@dataclass(frozen=True)
class AuthContext:
    role: Role
    actor: str
    source: str
    user_id: int | None = None
    username: str | None = None


@dataclass(frozen=True)
class _TelegramUser:
    user_id: int
    username: str | None
    first_name: str | None
    last_name: str | None


def _parse_csv_set(env_name: str) -> set[str]:
    raw = os.getenv(env_name, "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def _verify_telegram_init_data(
    init_data: str, bot_token: str, max_age_seconds: int = 3600
) -> _TelegramUser | None:
    """Validate Telegram WebApp initData HMAC-SHA256, TTL, and return _TelegramUser."""
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        return None
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calculated_hash = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(calculated_hash, received_hash):
        return None
    auth_date_raw = parsed.get("auth_date")
    if not auth_date_raw:
        return None
    try:
        auth_ts = int(auth_date_raw)
    except ValueError:
        return None
    now = int(time.time())
    if now - auth_ts > max_age_seconds or auth_ts - now > 60:
        return None
    user_raw = parsed.get("user")
    if not user_raw:
        return None
    try:
        user_obj = json.loads(user_raw)
        uid = user_obj.get("id")
        if uid is None:
            return None
        username = user_obj.get("username")
        first_name = user_obj.get("first_name")
        last_name = user_obj.get("last_name")
        return _TelegramUser(
            user_id=int(uid),
            username=str(username).strip() if username else None,
            first_name=str(first_name).strip() if first_name else None,
            last_name=str(last_name).strip() if last_name else None,
        )
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def _resolve_token_role(provided: str) -> Role | None:
    admin_tokens = _parse_csv_set("LOD_API_TOKEN") | _parse_csv_set("LOD_ADMIN_TOKENS")
    editor_tokens = _parse_csv_set("LOD_EDITOR_TOKENS")
    for token in admin_tokens:
        if hmac.compare_digest(provided, token):
            return "admin"
    for token in editor_tokens:
        if hmac.compare_digest(provided, token):
            return "editor"
    return None


def _resolve_token_label(provided: str, fallback_role: Role) -> str:
    raw = os.getenv("LOD_TOKEN_LABELS", "").strip()
    if raw:
        try:
            labels = json.loads(raw)
            if isinstance(labels, dict):
                for token, label in labels.items():
                    if isinstance(token, str) and hmac.compare_digest(provided, token):
                        cleaned = str(label).strip()
                        if cleaned:
                            return cleaned
        except json.JSONDecodeError:
            pass
    return fallback_role


def _enforce_min_role(role: Role, min_role: Role) -> None:
    if _ROLE_RANK[role] < _ROLE_RANK[min_role]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Forbidden: requires '{min_role}' role",
        )


async def _resolve_telegram_auth(
    tma_raw: str, min_role: Role, users_db: AsyncSession | None
) -> AuthContext:
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    admin_ids = {int(x) for x in _parse_csv_set("TELEGRAM_ADMIN_IDS") if x.isdigit()}
    editor_ids = {int(x) for x in _parse_csv_set("TELEGRAM_EDITOR_IDS") if x.isdigit()}
    if not bot_token or (users_db is None and not admin_ids and not editor_ids):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telegram Mini App auth is not configured",
        )
    ttl_raw = os.getenv("TELEGRAM_INIT_DATA_TTL_SECONDS", "3600").strip()
    max_age = int(ttl_raw) if ttl_raw.isdigit() else 3600
    tg_user = _verify_telegram_init_data(tma_raw, bot_token, max_age_seconds=max_age)
    if tg_user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: invalid Telegram initData or insufficient role",
        )

    if users_db is not None:
        user_row = await resolve_or_provision_telegram_user(
            users_db,
            tg_user.user_id,
            tg_user.username,
            tg_user.first_name,
            tg_user.last_name,
        )
        if not bool(user_row.get("is_active", True)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="user-disabled: Account is deactivated",
            )
        role_raw = str(user_row["role"])
        role: Role = (
            "admin"
            if role_raw == "admin"
            else ("editor" if role_raw == "editor" else "viewer")
        )
        _enforce_min_role(role, min_role)
        return AuthContext(
            role=role,
            actor=str(user_row["display_name"]),
            source="web",
            user_id=int(user_row["id"]),
            username=str(user_row["username"]),
        )

    env_role: Role | None = None
    if tg_user.user_id in admin_ids:
        env_role = "admin"
    elif tg_user.user_id in editor_ids:
        env_role = "editor"
    if env_role is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: invalid Telegram initData or insufficient role",
        )
    _enforce_min_role(env_role, min_role)
    actor = f"tg:{tg_user.username}" if tg_user.username else f"tg:{tg_user.user_id}"
    return AuthContext(role=env_role, actor=actor, source="web")


def require_role(
    min_role: Role = "admin",
) -> Callable[..., Coroutine[Any, Any, AuthContext]]:
    """FastAPI dependency enforcing at least `min_role` ('viewer', 'editor', or 'admin')."""

    async def _dependency(
        bearer: Annotated[
            HTTPAuthorizationCredentials | None, Security(bearer_scheme)
        ] = None,
        x_api_key: Annotated[str | None, Security(api_key_scheme)] = None,
        x_telegram_init_data: Annotated[
            str | None, Security(telegram_init_data_scheme)
        ] = None,
        authorization: Annotated[str | None, Header(include_in_schema=False)] = None,
        users_db: AsyncSession | None = Depends(get_optional_users_db),  # noqa: B008
    ) -> AuthContext:
        tma_raw: str | None = x_telegram_init_data
        if not tma_raw and authorization and authorization.lower().startswith("tma "):
            tma_raw = authorization[4:].strip()

        if tma_raw:
            return await _resolve_telegram_auth(tma_raw, min_role, users_db)

        has_env_tokens = bool(
            _parse_csv_set("LOD_API_TOKEN")
            | _parse_csv_set("LOD_ADMIN_TOKENS")
            | _parse_csv_set("LOD_EDITOR_TOKENS")
        )
        if not has_env_tokens and users_db is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Write operations are disabled (no API tokens configured)",
            )

        provided: str | None = None
        if bearer and bearer.credentials:
            provided = bearer.credentials.strip()
        elif x_api_key:
            provided = x_api_key.strip()

        if not provided:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing Bearer token, X-API-Key, or Telegram initData",
            )

        if users_db is not None:
            user_row = await resolve_api_token_user(users_db, provided)
            if user_row is not None:
                if not bool(user_row.get("is_active", True)):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="user-disabled: Account is deactivated",
                    )
                role_raw = str(user_row["role"])
                db_role: Role = (
                    "admin"
                    if role_raw == "admin"
                    else ("editor" if role_raw == "editor" else "viewer")
                )
                _enforce_min_role(db_role, min_role)
                return AuthContext(
                    role=db_role,
                    actor=str(user_row["display_name"]),
                    source="api",
                    user_id=int(user_row["id"]),
                    username=str(user_row["username"]),
                )

        role = _resolve_token_role(provided)
        if role is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid API token",
            )
        _enforce_min_role(role, min_role)
        actor = _resolve_token_label(provided, role)
        return AuthContext(role=role, actor=actor, source="api", username=actor)

    return _dependency


require_api_token = require_role("admin")
