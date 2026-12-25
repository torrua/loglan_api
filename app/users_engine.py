"""Async SQLAlchemy engine and session helpers for the isolated users database."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

USERS_DATABASE_URL = os.getenv("USERS_DATABASE_URL")
_ENGINE_ECHO_SQL = os.getenv("LOD_ENGINE_ECHO_SQL", "0")

_engine_kwargs: dict[str, object] = {
    "echo": bool(int(_ENGINE_ECHO_SQL)),
    "pool_pre_ping": True,
    "pool_recycle": 1800,
}
if USERS_DATABASE_URL and not USERS_DATABASE_URL.startswith("sqlite"):
    _engine_kwargs.update(pool_size=5, max_overflow=10, pool_timeout=30)

users_engine: AsyncEngine | None = (
    create_async_engine(USERS_DATABASE_URL, **_engine_kwargs)
    if USERS_DATABASE_URL
    else None
)

_users_session_maker: async_sessionmaker[AsyncSession] | None = (
    async_sessionmaker(bind=users_engine, future=True, expire_on_commit=False)
    if users_engine is not None
    else None
)


async def get_optional_users_db() -> AsyncGenerator[AsyncSession | None, None]:
    """Yield an AsyncSession for USERS_DATABASE_URL if configured, else None."""
    if _users_session_maker is None:
        yield None
        return
    async with _users_session_maker() as session:
        yield session


async def get_users_db() -> AsyncGenerator[AsyncSession, None]:
    """Yield an AsyncSession for USERS_DATABASE_URL or raise 503 if unconfigured."""
    if _users_session_maker is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Users database is not configured (USERS_DATABASE_URL is not set)",
        )
    async with _users_session_maker() as session:
        yield session
