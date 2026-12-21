# Loglan API

![pylint](https://img.shields.io/badge/PyLint-10.00-brightgreen?logo=python&logoColor=white)
![CI Status](https://img.shields.io/github/actions/workflow/status/torrua/loglan_api/ci.yml?branch=main&label=CI)
![Black Status](https://img.shields.io/github/actions/workflow/status/torrua/loglan_api/black.yml?label=Black&labelColor=black)
![GitHub License](https://img.shields.io/github/license/torrua/loglan_api)

Async REST API for the Loglan Online Dictionary (LOD), built with **FastAPI**, **Pydantic v2**, **SQLAlchemy 2.0 (async)**, **Alembic**, and **loglan-core >= 0.7.1**.

- Swagger UI: `/docs`
- Healthcheck: `GET /health` and `GET /api/v2/health`

## API v2 Overview (`/api/v2`)

### Read Endpoints (Public)

- `GET /api/v2/words` — filter by `name`, `type`, `type_x`, `group`, `key`, `language`, `event_id`, `author`, `origin`, `origin_x`, `q` (with `detailed`, `case_sensitive`, `sort_by`, `order`, `limit`, `offset`)
- `GET /api/v2/words/summary` — lightweight word list (`id`, `name`, `type_name`, `def_count`)
- `GET /api/v2/words/{word_id}` — detailed word view (`definitions` sorted by `position`, `authors`, `derivatives`, `djifoa`, `complexes`, `parents`, `spellings`)
- `GET /api/v2/words/{word_id}/derivatives` — paginated derivatives
- `GET /api/v2/definitions` — filter by `key`, `language`, `event_id`, `q`
- `GET /api/v2/keys` — filter by `word`, `language`, `event_id`
- `GET /api/v2/types`, `GET /api/v2/authors` — include aggregated `word_count`
- `GET /api/v2/syllables`, `GET /api/v2/settings` (read-only)
- `GET /api/v2/events`, `GET /api/v2/events/latest`, `GET /api/v2/events/{event_id}/words`
- `GET /api/v2/search` — paginated search across keywords and definition bodies (rate-limited)
- `GET /api/v2/stats` — aggregated counts (`word_count`, `definition_count`, `event_count`, `type_count`, `author_count`, `affix_count`, `spelling_count`) + latest `settings`
- `GET /api/v2/sync/status` — `latest_change_id`, `min_available_change_id`, `server_time`, `db_version`, `db_release`

### Audit Log, Undo & Two-Way Sync (Protected)

- `GET /api/v2/changes` — unified `ChangeLogPage` envelope (`items`, `latest_change_id`, `min_available_change_id`, `has_more`) with `JSONB` `before` / `after` snapshots; supports `since_id`, `limit`, `entity_type`, `action`, `only_unreverted` (`410 Gone` + `X-Sync-Reset-Required: true` if cursor pruned)
- `POST /api/v2/changes/{change_id}/restore` — transactional restore of `delete`/`update` entries with sequence sync and `reverted_by` tracking
- `GET /api/v2/sync/pull` — incremental sync pull (`since_id`, `limit`)
- `POST /api/v2/sync/push` — idempotent batch push (max `100` ops) with `op_id` dedup, dependency-ordered creates, `id_map` remapping, conflict detection (`conflict_fields`, `unique_constraint`), and per-op `SAVEPOINT` (rate-limited)

### Write Endpoints (RBAC Protected)

- **`editor`**: `POST`/`PATCH` on `words`, `definitions`, `authors`, `keys`, and M2M links `POST /words/{id}/authors/{author_id}`, `POST /words/{id}/derivatives/{child_id}`
- **`admin`**: `DELETE` on all writable entities/links + `POST`/`PATCH`/`DELETE` on `events`, `types`, `syllables`
- `DELETE` on `words`, `definitions`, `events`, `types`, `authors` returns `200 OK` with `{"change_id": <int>}`.
- M2M link/unlink endpoints log `action="update"` on the parent `word` and return `204 No Content`.

### Errors, Tracing & Rate Limiting

- **RFC 9457 Problem Details** (`application/problem+json`): `{ type, title, status, detail, instance, request_id }` (keeps `detail` for backward compatibility).
- **`X-Request-ID`**: generated or echoed on every response with structured JSON access logs (`exposed` via CORS).
- **Rate limiting**: sliding-window per IP on `GET /api/v2/search` and `POST /api/v2/sync/push` returning `429` (`type: "rate-limited"`) + `Retry-After` (`exposed` via CORS). `/api/v2/words` and `/api/v2/definitions` are not throttled so bulk HTML exports stay fast.

### Authentication

- `Authorization: Bearer <token>` or `X-API-Key: <token>`
- Telegram Mini App `initData` via `X-Telegram-Init-Data` or `Authorization: tma <initData>` (HMAC-SHA256 + `auth_date` TTL)
- `actor` in `change_log` is always derived server-side (`LOD_TOKEN_LABELS` or role name, or `tg:<username>`).

## Environment Variables

- `LOD_DATABASE_URL_ASYNC` — async SQLAlchemy connection string (e.g. `postgresql+asyncpg://...`)
- `LOD_ADMIN_TOKENS` / `LOD_API_TOKEN` — comma-separated admin tokens
- `LOD_EDITOR_TOKENS` — comma-separated editor tokens
- `LOD_TOKEN_LABELS` — optional JSON map `{"token": "label"}` for server-side `change_log.actor`
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_IDS`, `TELEGRAM_EDITOR_IDS`, `TELEGRAM_INIT_DATA_TTL_SECONDS` (default `3600`)
- `LOD_CORS_ORIGINS` — comma-separated CORS origins (default `*`)
- `LOD_RATE_LIMIT_SEARCH` (default `60`), `LOD_RATE_LIMIT_SYNC_PUSH` (default `30`), `LOD_RATE_LIMIT_WINDOW_SECONDS` (default `60`)

## Database Migrations

```bash
alembic upgrade head
```

Alembic manages only service tables (`audit_metadata` / `change_log`) and never alters canonical `torrua/loglan_core` tables. Docker runs `alembic upgrade head && uvicorn ...` automatically on startup.

## Local Run & Checks

```bash
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
python -m pytest -q
python -m mypy app
python -m pylint app
python -m black --check app alembic tests main.py
python -m bandit -r app -ll
```
