# PROJECT.md

## Loglan API

Async REST API v2 for the Loglan Online Dictionary (`LOD Manager`), built on top of `loglan-core >= 0.7.1`.

## Tech Stack

- **Runtime**: Python 3.12 (dev) / `python:3.13-slim` (Docker with `uv`)
- **Web Framework**: FastAPI + Starlette + Uvicorn
- **ORM / DB**: SQLAlchemy 2.0 (async) + `asyncpg` (PostgreSQL), `aiosqlite` (tests)
- **Databases**:
  - `LOD_DATABASE_URL_ASYNC` — dictionary (`loglan_core`) and `change_log`
  - `USERS_DATABASE_URL` (`lod_users`) — isolated users, identities, API tokens, and user settings
- **Migrations**: Alembic (`alembic/` for `audit_metadata`, `alembic_users/` for `users_metadata`)
- **Validation**: Pydantic v2
- **Quality & CI**: GitHub Actions (`ci.yml`: `mypy` + `bandit` + `pytest`, `black.yml`, `pylint_scores.yml`)
- **Hosting**: Dokploy (GitHub App `DE-Dokploy` auto-deploy on push to `main`)

## Architecture

- `main.py` wires CORS (`expose_headers`: `X-Sync-Reset-Required`, `X-Request-ID`, `Retry-After`), `RequestIDMiddleware`, `RateLimitMiddleware`, RFC 9457 error handlers, `v2_router`, and `sync_router`.
- `app/v2/routes/` splits endpoints by domain: `me.py`, `users.py`, `words.py`, `catalog.py`, `system.py`, aggregated in `app/v2/router.py` with shared helpers in `app/v2/common.py`.
- `app/v2/users.py` and `app/users_engine.py` manage the isolated `lod_users` database, Telegram auto-provisioning, SHA-256 `api_tokens`, role `permissions`, and key-value `user_settings`.
- `app/v2/audit.py` manages append-only `change_log` (`JSONB` snapshots, `op_id NOT NULL UNIQUE`, `actor_user_id`, `client_created_at`, transactional undo/restore with sequence sync).
- `app/v2/sync.py` implements `/api/v2/sync/{status,pull,push}` with idempotency, dependency-ordered creates, `id_map` remapping, conflict detection (`conflict_fields`, `unique_constraint`), and per-op `SAVEPOINT`.
- `app/v2/export_db.py` builds consistent SQLite `export.db` snapshots (`loglan_core` schema, `REPEATABLE READ READ ONLY`, bounded LRU disk cache, `ETag`/`304`).

## Current Status (2026-12-26)

- **API**: `/api/v2` (incl. `/me*`, `/users*`, `/users/{id}/tokens*`, `/changes*`, `/sync/*`, `/languages`, wildcard `/search`, `/export/db`); legacy v1 disabled.
- **Users DB (`lod_users`)**: deployed and migrated (`alembic_version`, `users`, `user_identities`, `api_tokens`, `user_settings`).
- **Pylint**: `10.00/10`.
- **Mypy**: `strict = true`, 0 errors across 23 source files.
- **Bandit**: 0 Medium / 0 High issues.
- **Tests**: Unified `pytest` suite (`48 passed`).
