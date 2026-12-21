import os

import uvicorn
from app import engine as app_engine
from app.engine import get_db
from app.v2.router import v2_router
from app.v2.sync import sync_router
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

app = FastAPI(title="Loglan Dictionary API", version="2.0.0")

_raw_origins = os.getenv("LOD_CORS_ORIGINS", "*")
_cors_origins = [o.strip() for o in _raw_origins.split(",") if o.strip()] or ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials="*" not in _cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Sync-Reset-Required"],
)


@app.exception_handler(IntegrityError)
async def integrity_error_handler(
    _request: Request, _exc: IntegrityError
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": "Database integrity conflict"},
    )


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
        if app_engine._session_maker is not None:
            async with app_engine._session_maker() as session:
                await session.execute(text("SELECT 1"))
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={"status": "ok", "database": "ok"},
            )
    except (SQLAlchemyError, OSError, TimeoutError):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "error", "database": "unavailable"},
        )
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status": "error", "database": "unconfigured"},
    )


app.include_router(v2_router)
app.include_router(sync_router)


if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
