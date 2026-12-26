# AGENTS.md

Instructions for AI coding agents working in `loglan_api`.

## Project Overview

`loglan_api` is an async REST API for the Loglan language dictionary/database, built with **FastAPI**, **SQLAlchemy 2.0 (async + asyncpg)**, **Pydantic v2**, **Alembic**, and **loglan-core >= 0.7.1**. Only `/api/v2` is active (legacy v1 router is disabled).

## Environment & Commands

- **Python / Venv**: `.venv\Scripts\python.exe` (Python 3.12)
- **Run locally**:
  ```powershell
  $env:LOD_DATABASE_URL_ASYNC="postgresql+asyncpg://..."
  $env:USERS_DATABASE_URL="postgresql+asyncpg://.../lod_users"
  .venv\Scripts\python.exe main.py
  ```
- **Tests (Pytest)**:
  ```powershell
  $env:LOD_DATABASE_URL_ASYNC="sqlite+aiosqlite:///:memory:"
  .venv\Scripts\python.exe -m pytest -q
  ```
- **Lint (Pylint)**: `.venv\Scripts\python.exe -m pylint app` (target: `10.00/10`)
- **Type check (Mypy)**: `.venv\Scripts\python.exe -m mypy app` (`strict = true`)
- **Format (Black)**: `.venv\Scripts\python.exe -m black app alembic alembic_users tests main.py`
- **Security (Bandit)**: `.venv\Scripts\python.exe -m bandit -r app -ll` (runs in CI)
- **Migrations (Alembic)**:
  - `alembic upgrade head` (manages only `audit_metadata` in `LOD_DATABASE_URL_ASYNC`, never `loglan_core` tables)
  - `alembic -c alembic_users.ini upgrade head` (manages `users_metadata` in `USERS_DATABASE_URL`)

## Key Files

- `main.py` — FastAPI app entrypoint, middleware (`CORSMiddleware`, `RequestIDMiddleware`, `RateLimitMiddleware`), RFC 9457 exception handlers, mounts `v2_router` and `sync_router`.
- `app/engine.py` — Async SQLAlchemy engine/session setup for dictionary + `change_log` (`get_db`).
- `app/users_engine.py` — Async SQLAlchemy engine/session setup for isolated users DB (`get_optional_users_db`, `get_users_db`).
- `app/models.py` — Pydantic request/response schemas (incl. `ChangeLogPage`, `SyncPushRequest`, `SyncPushResponse`, `StatsResponse`, `MeResponse`, `UserAdminItem`, `ApiTokenItem`).
- `app/v2/auth.py` — RBAC (`viewer`/`editor`/`admin`), Telegram `initData` (with DB auto-provisioning), SHA-256 DB `api_tokens` + env token fallback, returns `AuthContext(role, actor, source, user_id, username)`.
- `app/v2/users.py` — `users_metadata` (`users`, `user_identities`, `api_tokens`, `user_settings`), `permissions` matrix, throttling, settings validation.
- `app/v2/audit.py` — `change_log` (`JSONB` `before`/`after`, `op_id NOT NULL UNIQUE`, `actor_user_id`, `client_created_at`), snapshots, transactional `restore_change()`.
- `app/v2/sync.py` — Two-way sync routes (`/api/v2/sync/status`, `/pull`, `/push`).
- `app/v2/export_db.py` — Consistent SQLite `export.db` builder (`loglan_core` metadata, `REPEATABLE READ`, `ETag`/LRU cache).
- `app/v2/errors.py` — RFC 9457 Problem Details helpers and exception handlers.
- `app/v2/middleware.py` — `RequestIDMiddleware` (JSON access logs) and `RateLimitMiddleware`.
- `app/v2/common.py` — Shared pagination, entity CRUD, and key-sync helpers.
- `app/v2/router.py` — Thin aggregator mounting `app/v2/routes/{me,users,words,catalog,system}.py`.
- `alembic/` — Audit migrations (`001_create_change_log`, `002_upgrade_change_log_for_sync`, `003_add_change_log_actor_user_id`).
- `alembic_users/` — Users DB migrations (`001_create_users_tables`).

## Conventions & Constraints

- Keep `pylint` at `10.00/10`, `mypy app` at 0 errors, `pytest` green, `bandit -r app -ll` clean, and format with `black`.
- Do not modify canonical `torrua/loglan_core` table schemas in Alembic migrations.
- Always derive `change_log.actor` and `change_log.actor_user_id` server-side from `AuthContext`.
- Never expose `api_tokens.token_hash` or return raw tokens after creation.
- Do not commit `.env` or `.idea/` changes.
- CORS `expose_headers` must include `X-Sync-Reset-Required`, `X-Request-ID`, `Retry-After`, `X-LOD-Latest-Change-Id`, `X-LOD-DB-Version`, `X-LOD-DB-Release`, `X-LOD-Generated-At`, `ETag`, and `Content-Disposition`.
