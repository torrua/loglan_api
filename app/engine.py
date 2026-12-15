from __future__ import annotations

import os
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

SQLALCHEMY_DATABASE_URL = os.getenv("LOD_DATABASE_URL_ASYNC")
ENGINE_ECHO_SQL = os.getenv("LOD_ENGINE_ECHO_SQL", "0")
API_PATH = os.getenv("API_PATH", "api")
API_VERSION = os.getenv("API_VERSION", "v1")

_engine_kwargs: dict[str, object] = {
    "echo": bool(int(ENGINE_ECHO_SQL)),
    "pool_pre_ping": True,
    "pool_recycle": 1800,
}
if SQLALCHEMY_DATABASE_URL and not SQLALCHEMY_DATABASE_URL.startswith("sqlite"):
    _engine_kwargs.update(pool_size=10, max_overflow=20, pool_timeout=30)

engine: AsyncEngine | None = (
    create_async_engine(SQLALCHEMY_DATABASE_URL, **_engine_kwargs)
    if SQLALCHEMY_DATABASE_URL
    else None
)

_session_maker: async_sessionmaker[AsyncSession] | None = (
    async_sessionmaker(bind=engine, future=True, expire_on_commit=False)
    if engine is not None
    else None
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    if _session_maker is None:
        raise ValueError("LOD_DATABASE_URL_ASYNC is not set")
    async with _session_maker() as session:
        yield session
