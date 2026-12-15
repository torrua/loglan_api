# PROJECT.md

## Loglan API

Async REST API (v1 + v2) for querying and managing Loglan dictionary data, built on top of `loglan-core >= 0.7.1`.

## Tech Stack

- **Runtime**: Python 3.12
- **Web Framework**: FastAPI + Starlette + Uvicorn
- **ORM / DB**: SQLAlchemy 2.0 (async) + `asyncpg` (PostgreSQL) / `aiosqlite` (tests)
- **Validation**: Pydantic v2
- **Domain**: `loglan-core >= 0.7.1`
- **Quality Tools**: Ruff, Mypy (strict), Bandit, Pytest (`pytest-asyncio`, `httpx`)
- **Containerization**: Docker (`python:3.12-alpine`, non-root `appuser`, `HEALTHCHECK`)

## Architecture

- `main.py` initializes `FastAPI()`, `CORSMiddleware`, global `IntegrityError -> 409` handler, `GET /health`, and mounts v1 + v2 routers.
- `app/engine.py` configures the async SQLAlchemy engine (`pool_pre_ping=True`, `pool_recycle=1800`) from `LOD_DATABASE_URL_ASYNC` and exposes `get_db`.
- `app/routers.py` + `app/create_router.py` provide legacy `/api/v1/*` read-only endpoints (with bounded `limit`/`offset`).
- `app/v2/router.py` + `app/v2/auth.py` provide `/api/v2/*` endpoints: full `loglan-core` search/filtering, pagination, `Word`/`Definition`/`Author`/`Event`/`Type`/`Syllable`/`Key` CRUD + M2M links, read-only `settings`, and RBAC (`editor`/`admin`) with Bearer, API-Key, and Telegram Mini App `initData` (TTL-checked).
- `app/models.py` defines Pydantic v2 request/response schemas.

## Current Status

- **Ruff**: `All checks passed!`
- **Mypy**: 0 errors (`app`, `main.py`).
- **Bandit**: 0 issues (`app`, `main.py`).
- **Tests**: Automated async `pytest` suite (`tests/test_v2_api.py`, `tests/test_v2_write_api.py`).
