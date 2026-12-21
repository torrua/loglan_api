# PROJECT.md

## Loglan API

Async REST API v2 for the Loglan Online Dictionary (`LOD Manager`), built on top of `loglan-core >= 0.7.1`.

## Tech Stack

- **Runtime**: Python 3.12 (dev) / `python:3.13-slim` (Docker with `uv`)
- **Web Framework**: FastAPI + Starlette + Uvicorn
- **ORM / DB**: SQLAlchemy 2.0 (async) + `asyncpg` (PostgreSQL), `aiosqlite` (tests)
- **Migrations**: Alembic (service tables only — `audit_metadata`)
- **Validation**: Pydantic v2
- **Quality & CI**: GitHub Actions (`ci.yml`: `mypy` + `bandit` + `pytest`, `black.yml`, `pylint_scores.yml`)
- **Hosting**: Dokploy (GitHub App `DE-Dokploy` auto-deploy on push to `main`)

## Architecture

- `main.py` wires CORS (`expose_headers`: `X-Sync-Reset-Required`, `X-Request-ID`, `Retry-After`), `RequestIDMiddleware`, `RateLimitMiddleware`, RFC 9457 error handlers, `v2_router`, and `sync_router`.
- `app/v2/routes/` splits endpoints by domain: `words.py`, `catalog.py`, `system.py`, aggregated in `app/v2/router.py` with shared helpers in `app/v2/common.py`.
- `app/v2/audit.py` manages append-only `change_log` (`JSONB` snapshots, `op_id NOT NULL UNIQUE`, `client_created_at`, transactional undo/restore with sequence sync).
- `app/v2/sync.py` implements `/api/v2/sync/{status,pull,push}` with idempotency, dependency-ordered creates, `id_map` remapping, conflict detection (`conflict_fields`, `unique_constraint`), and per-op `SAVEPOINT`.

## Current Status (2026-12-21)

- **API**: `/api/v2` live on `https://api.logli.rutma.top` (31 OpenAPI paths / 47 operations); legacy v1 disabled.
- **Pylint**: `10.00/10`.
- **Mypy**: `strict = true`, 0 errors across 16+ source files.
- **Tests**: Unified `pytest` suite (`tests/`).
- **Security & Observability**: RFC 9457 Problem Details, `X-Request-ID` structured JSON logs, sliding-window rate limiting on `/api/v2/search` and `/api/v2/sync/push`, Bandit scan in CI.
