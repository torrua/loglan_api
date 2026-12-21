# AGENTS.md

Instructions for AI coding agents working in `loglan_api`.

## Project Overview

`loglan_api` is an async REST API for the Loglan language dictionary/database, built with **FastAPI**, **SQLAlchemy 2.0 (async + asyncpg)**, **Pydantic v2**, **Alembic**, and **loglan-core >= 0.7.1**. Only `/api/v2` is active (legacy v1 router is disabled).

## Environment & Commands

- **Python / Venv**: `.venv\Scripts\python.exe` (Python 3.12)
- **Run locally**:
  ```powershell
  $env:LOD_DATABASE_URL_ASYNC="postgresql+asyncpg://..."
  .venv\Scripts\python.exe main.py
  ```
- **Tests (Pytest)**:
  ```powershell
  $env:LOD_DATABASE_URL_ASYNC="sqlite+aiosqlite:///:memory:"
  .venv\Scripts\python.exe -m pytest -q
  ```
- **Lint (Pylint)**: `.venv\Scripts\python.exe -m pylint app` (target: `10.00/10`)
- **Type check (Mypy)**: `.venv\Scripts\python.exe -m mypy app` (`strict = true`)
- **Format (Black)**: `.venv\Scripts\python.exe -m black app alembic tests main.py`
- **Security (Bandit)**: `bandit -r app -ll` (runs in CI)
- **Migrations (Alembic)**: `alembic upgrade head` (manages only `audit_metadata`, never `loglan_core` tables)

## Key Files

- `main.py` — FastAPI app entrypoint, middleware (`CORSMiddleware`, `RequestIDMiddleware`, `RateLimitMiddleware`), RFC 9457 exception handlers, mounts `v2_router` and `sync_router`.
- `app/engine.py` — Async SQLAlchemy engine/session setup (`get_db`).
- `app/models.py` — Pydantic request/response schemas (incl. `ChangeLogPage`, `SyncPushRequest`, `SyncPushResponse`, `StatsResponse`).
- `app/v2/auth.py` — RBAC (`editor`/`admin`), Bearer/API-Key/Telegram `initData` auth, returns `AuthContext(role, actor, source)`.
- `app/v2/audit.py` — `change_log` (`JSONB` `before`/`after`, `op_id NOT NULL UNIQUE`, `client_created_at`), snapshots, transactional `restore_change()`.
- `app/v2/sync.py` — Two-way sync routes (`/api/v2/sync/status`, `/pull`, `/push`).
- `app/v2/errors.py` — RFC 9457 Problem Details helpers and exception handlers.
- `app/v2/middleware.py` — `RequestIDMiddleware` (JSON access logs) and `RateLimitMiddleware`.
- `app/v2/common.py` — Shared pagination, entity CRUD, and key-sync helpers.
- `app/v2/router.py` — Thin aggregator mounting `app/v2/routes/{words,catalog,system}.py`.
- `alembic/` — Migrations (`001_create_change_log`, `002_upgrade_change_log_for_sync`).

## Conventions & Constraints

- Keep `pylint` at `10.00/10`, `mypy app` at 0 errors, `pytest` green, and format with `black`.
- Do not modify canonical `torrua/loglan_core` table schemas in Alembic migrations.
- Always derive `change_log.actor` server-side from `AuthContext`.
- Do not commit `.env` or `.idea/` changes.
- CORS `expose_headers` must include `X-Sync-Reset-Required`, `X-Request-ID`, and `Retry-After`.
