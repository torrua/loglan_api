import logging
import os
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import engine as app_engine
from app import users_engine as app_users_engine
from app.engine import get_db
from app.v2.errors import register_exception_handlers
from app.v2.middleware import RateLimitMiddleware, RequestIDMiddleware
from app.v2.router import v2_router
from app.v2.sync import sync_router


def _configure_logging() -> None:
    app_logger = logging.getLogger("loglan_api")
    if not app_logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        app_logger.addHandler(handler)
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = False


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    _configure_logging()
    try:
        yield
    finally:
        if app_engine.engine is not None:
            await app_engine.engine.dispose()
        if app_users_engine.users_engine is not None:
            await app_users_engine.users_engine.dispose()


_configure_logging()
app = FastAPI(title="Loglan Dictionary API", version="2.0.0", lifespan=_lifespan)

_raw_origins = os.getenv("LOD_CORS_ORIGINS", "*")
_cors_origins = [o.strip() for o in _raw_origins.split(",") if o.strip()] or ["*"]
app.add_middleware(RateLimitMiddleware)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials="*" not in _cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "X-Sync-Reset-Required",
        "X-Request-ID",
        "Retry-After",
        "X-LOD-Latest-Change-Id",
        "X-LOD-DB-Version",
        "X-LOD-DB-Release",
        "X-LOD-Generated-At",
        "ETag",
        "Content-Disposition",
    ],
)
register_exception_handlers(app)


@app.get("/health", tags=["system"])
async def health_check() -> JSONResponse:
    try:
        if get_db in app.dependency_overrides:
            override = app.dependency_overrides[get_db]
            async for session in override():
                await session.execute(text("SELECT 1"))
                break
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={"status": "ok", "database": "ok"},
            )
        if app_engine._session_maker is None:  # pylint: disable=protected-access
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "error", "database": "unconfigured"},
            )
        async with app_engine._session_maker() as session:  # pylint: disable=protected-access
            await session.execute(text("SELECT 1"))
        users_db_status = "unconfigured"
        if (
            app_users_engine._users_session_maker  # pylint: disable=protected-access
            is not None
        ):
            async with app_users_engine._users_session_maker() as us:  # pylint: disable=protected-access
                await us.execute(text("SELECT 1"))
            users_db_status = "ok"
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"status": "ok", "database": "ok", "users_db": users_db_status},
        )
    except (SQLAlchemyError, OSError, TimeoutError):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "error", "database": "unavailable"},
        )


app.include_router(v2_router)
app.include_router(sync_router)


if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
