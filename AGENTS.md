# AGENTS.md

Instructions for AI coding agents working in `loglan_api`.

## Project Overview

`loglan_api` is an async REST API for the Loglan language dictionary/database, built with **FastAPI**, **SQLAlchemy 2.0 (async + asyncpg)**, **Pydantic v2**, and **loglan-core**.

## Environment & Commands

- **Python / Venv**: `.venv\Scripts\python.exe` (Python 3.12)
- **Run locally**:
  ```powershell
  # Requires LOD_DATABASE_URL_ASYNC in .env or environment
  .venv\Scripts\python.exe main.py
  ```
- **Lint (Pylint)**:
  ```powershell
  .venv\Scripts\python.exe -m pylint app
  ```
  Target score: `10.00/10` (configured in `pyproject.toml`).
- **Type check (Mypy)**:
  ```powershell
  .venv\Scripts\python.exe -m mypy app
  ```
  Configured with `strict = true` in `pyproject.toml`.
- **Format (Black)**:
  ```powershell
  .venv\Scripts\python.exe -m black .
  ```

## Key Files

- `main.py` — FastAPI application entrypoint, includes routers from `app.routers`.
- `app/engine.py` — Async SQLAlchemy engine/session setup (`LOD_DATABASE_URL_ASYNC` env var required at import time).
- `app/models.py` — Pydantic response/query models.
- `app/create_router.py` — Generic router factory for dictionary endpoints.
- `app/routers.py` — Router definitions and endpoint wiring.
- `app/validators.py` — Request/query parameter validators.
- `pyproject.toml` — `pylint` and `mypy` configuration.

## Conventions & Constraints

- Keep `pylint` at `10.00/10` and format with `black`.
- Preserve existing docstrings/comments unless directly changing the documented behavior.
- Do not commit `.env` or `.idea/` changes.
- `LOD_DATABASE_URL_ASYNC` must be set before importing `main` or `app.*`.
