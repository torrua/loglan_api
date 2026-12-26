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
- `GET /api/v2/search` — paginated search across keywords (wildcard `*`/`?`, prefix default, Unicode `LOWER()`, SQL `ROW_NUMBER()` ranking, `match_count` by definitions, `grammar` without outer `()`) and definition bodies; supports repeated `?language=ru&language=en` (rate-limited, `query` max 128 chars)
- `GET /api/v2/languages` — sorted list of normalized definition languages (e.g. `["en", "ru"]`)
- `GET /api/v2/export/db` — consistent SQLite snapshot (`loglan_core` schema, `REPEATABLE READ READ ONLY` on PostgreSQL, no secret/service tables); supports `?language=...` without orphaned `keys`, `ETag`/`If-None-Match` → `304`, `X-LOD-Latest-Change-Id`, `X-LOD-DB-Version`, `X-LOD-DB-Release`, `X-LOD-Generated-At`, bounded disk cache (rate-limited)
- `GET /api/v2/stats` — aggregated counts (`word_count`, `definition_count`, `event_count`, `type_count`, `author_count`, `affix_count`, `spelling_count`) + latest `settings`
- `GET /api/v2/sync/status` — `latest_change_id`, `min_available_change_id`, `server_time`, `db_version`, `db_release`

### Users, Profiles, Settings & Tokens (Isolated `USERS_DATABASE_URL`)

- `GET /api/v2/me` — current user profile, `role`, computed `permissions`, `providers`, `settings` (returns synthetic `id: 0` profile for static env tokens)
- `PATCH /api/v2/me` — update own `display_name`
- `GET /api/v2/me/settings`, `PATCH /api/v2/me/settings` — key-value settings (shallow merge, `null` deletes key; allowlist: `theme`, `locale`, `prefs`, `readonly`, `sidebar_width`)
- `GET /api/v2/users` (`admin`) — paginated user list with `q`, `role`, `is_active` filters
- `POST /api/v2/users` (`admin`) — create user manually
- `PATCH /api/v2/users/{user_id}` (`admin`) — update `display_name`, `role`, `is_active` (protects last active `admin` and prevents self-deactivation with `409 cannot-demote-last-admin`)
- `GET /api/v2/users/{user_id}/tokens` (`admin`) — list tokens (never exposes `token_hash` or raw token)
- `POST /api/v2/users/{user_id}/tokens` (`admin`) — issue a new `lod_...` token (SHA-256 stored; raw token returned once; validates ISO-8601 future `expires_at`)
- `DELETE /api/v2/users/{user_id}/tokens/{token_id}` (`admin`) — idempotent revoke (`revoked_at` preserved)

### Audit Log, Undo & Two-Way Sync (Protected)

- `GET /api/v2/changes` — unified `ChangeLogPage` envelope (`items`, `latest_change_id`, `min_available_change_id`, `has_more`) with `JSONB` `before` / `after` snapshots and `actor_user_id`; supports `since_id`, `limit`, `entity_type`, `action`, `only_unreverted` (`410 Gone` + `X-Sync-Reset-Required: true` if cursor pruned)
- `POST /api/v2/changes/{change_id}/restore` — transactional restore of `delete`/`update` entries with sequence sync and `reverted_by` tracking
- `GET /api/v2/sync/pull` — incremental sync pull (`since_id`, `limit`)
- `POST /api/v2/sync/push` — idempotent batch push (max `100` ops) with `op_id` dedup, dependency-ordered creates, `id_map` remapping, conflict detection (`conflict_fields`, `unique_constraint`), and per-op `SAVEPOINT` (rate-limited)

### Write Endpoints & RBAC Matrix

| Permission | `viewer` | `editor` | `admin` | Endpoints |
| --- | :---: | :---: | :---: | --- |
| `words:write` | — | ✓ | ✓ | `POST`/`PATCH` `words`, `definitions`, `POST /words/{id}/authors\|derivatives` |
| `words:delete` | — | — | ✓ | `DELETE` `words`, `definitions`, `authors`, `keys`, M2M-unlink |
| `authors:write` | — | ✓ | ✓ | `POST`/`PATCH` `authors`, `keys` |
| `meta:write` | — | — | ✓ | `POST`/`PATCH`/`DELETE` `events`, `types`, `syllables` |
| `changes:read` | — | ✓ | ✓ | `GET /api/v2/changes`, `GET /api/v2/sync/pull` |
| `changes:restore` | — | ✓ | ✓ | `POST /api/v2/changes/{id}/restore` |
| `sync:push` | — | ✓ | ✓ | `POST /api/v2/sync/push` |
| `users:manage` | — | — | ✓ | `/api/v2/users*`, `/api/v2/users/{id}/tokens*` |

- `DELETE` on `words`, `definitions`, `events`, `types`, `authors` returns `200 OK` with `{"change_id": <int>}`.
- M2M link/unlink endpoints log `action="update"` on the parent `word` and return `204 No Content`.

### Errors, Tracing & Rate Limiting

- **RFC 9457 Problem Details** (`application/problem+json`): `{ type, title, status, detail, instance, request_id }` (keeps `detail` for backward compatibility).
- Error types include `auth-required`, `auth-invalid`, `user-disabled`, `forbidden`, `not-found`, `conflict`, `cannot-demote-last-admin`, `sync-reset-required`, `validation-error`, `rate-limited`.
- **`X-Request-ID`**: generated or echoed on every response with structured JSON access logs (exposed via CORS).
- **Rate limiting**: sliding-window per IP on `GET /api/v2/search` and `POST /api/v2/sync/push` returning `429` (`type: "rate-limited"`) + `Retry-After` (exposed via CORS).

### Authentication

- `Authorization: Bearer <token>` or `X-API-Key: <token>` (checked against SHA-256 `api_tokens` in `USERS_DATABASE_URL`, with fallback to static env tokens)
- Telegram Mini App `initData` via `X-Telegram-Init-Data` or `Authorization: tma <initData>` (HMAC-SHA256 + TTL; auto-provisions `users` + `user_identities` when `USERS_DATABASE_URL` is set)
- `change_log.actor` and `change_log.actor_user_id` are always derived server-side from `AuthContext`.

## Environment Variables

- `LOD_DATABASE_URL_ASYNC` — async SQLAlchemy URL for dictionary (`loglan_core`) and `change_log`
- `USERS_DATABASE_URL` — async SQLAlchemy URL for isolated users DB (`lod_users`: `users`, `user_identities`, `api_tokens`, `user_settings`)
- `DEFAULT_USER_ROLE` — role for newly auto-provisioned Telegram users (default `viewer`)
- `LOD_ADMIN_TOKENS` / `LOD_API_TOKEN` — comma-separated static admin tokens (transition fallback)
- `LOD_EDITOR_TOKENS` — comma-separated static editor tokens (transition fallback)
- `LOD_TOKEN_LABELS` — optional JSON map `{"token": "label"}` for static token `change_log.actor`
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_IDS`, `TELEGRAM_EDITOR_IDS`, `TELEGRAM_INIT_DATA_TTL_SECONDS` (default `3600`)
- `LOD_CORS_ORIGINS` — comma-separated CORS origins (default `*`)
- `LOD_RATE_LIMIT_SEARCH` (default `60`), `LOD_RATE_LIMIT_SYNC_PUSH` (default `30`), `LOD_RATE_LIMIT_EXPORT_DB` (default `4`), `LOD_RATE_LIMIT_WINDOW_SECONDS` (default `60`)
- `LOD_EXPORT_CACHE_DIR` — optional directory for cached SQLite `export.db` snapshots (defaults to system temp dir)

## Database Migrations

```bash
alembic upgrade head                       # LOD_DATABASE_URL_ASYNC (audit_metadata only)
alembic -c alembic_users.ini upgrade head  # USERS_DATABASE_URL (users_metadata)
```

Alembic never alters canonical `torrua/loglan_core` tables. Docker runs both migrations automatically before starting `uvicorn` (skipping `alembic_users.ini` when `USERS_DATABASE_URL` is unset).

## Local Run & Checks

```bash
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
python -m pytest -q
python -m mypy app
python -m pylint app
python -m black --check app alembic alembic_users tests main.py
python -m bandit -r app -ll
```
