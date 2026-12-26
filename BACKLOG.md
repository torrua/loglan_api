# BACKLOG.md

Completed items from earlier audits and remaining optional enhancements.

## Done (2026-12-15 – 2026-12-25)

- [x] Full `/api/v2` data parity (`word_count` on `types`/`authors`, `/api/v2/stats`, `/api/v2/health`, `affix_count` via `Type.type_x == "Affix"`, sorted `definitions`, `sort_by`/`order`).
- [x] Disabled legacy v1 router in `main.py`.
- [x] Added Alembic migrations (`001_create_change_log`, `002_upgrade_change_log_for_sync` with `JSONB`, `op_id NOT NULL UNIQUE`, `client_created_at`, `003_add_change_log_actor_user_id`).
- [x] Implemented append-only `change_log`, Trash, transactional restore (`FOR UPDATE` + conditional `UPDATE` + safe `setval`), M2M audit logging, and server-derived `AuthContext.actor` / `actor_user_id`.
- [x] Implemented two-way sync API (`/api/v2/sync/status`, `/api/v2/sync/pull`, `/api/v2/sync/push`) with `ChangeLogPage` envelope, `id_map`, `conflict_fields`, `410 Gone` cursor reset, and legacy key tolerance.
- [x] Refactored `app/v2/router.py` into `app/v2/common.py` and `app/v2/routes/{me,users,words,catalog,system}.py`.
- [x] Unified tests to `pytest`, fixed all `mypy` strict errors, restored `pylint` `10.00/10`, fixed Bandit B608, moved Bandit into `ci.yml`, optimized GitHub Actions workflows.
- [x] Added RFC 9457 Problem Details, `X-Request-ID` + structured JSON access logging, and sliding-window rate limiting on `/api/v2/search` and `/api/v2/sync/push`.
- [x] Implemented isolated `USERS_DATABASE_URL` (`lod_users`) with `alembic_users/`, Telegram auto-provisioning, SHA-256 `api_tokens` (validated `expires_at`, idempotent revoke), `user_settings`, `/api/v2/me*`, `/api/v2/users*` (with `FOR UPDATE` last-admin protection), and deployed to production.
- [x] Production hardening: structured JSON access logging, 500 traceback logging, bounded rate limiter + safe `X-Forwarded-For`, security headers (`nosniff`, `Referrer-Policy`, `no-store`), `lifespan` pool disposal, `users_db` in `/health`, batched providers (no N+1), escaped `ilike`.
- [x] Upgraded `GET /api/v2/search` (wildcard `*`/`?`, Unicode `LOWER()`, SQL `ROW_NUMBER()` ranking, `match_count` by definitions, smart `matched_key`, `grammar` without outer `()`, `max_length=128`, wildcard-only guard) and added `GET /api/v2/languages`.
- [x] Implemented `GET /api/v2/export/db` (consistent `REPEATABLE READ READ ONLY` SQLite snapshot using `loglan_core` metadata, `?language=...` without orphaned keys, `ETag`/`304`, bounded LRU cache + lock, CORS `expose_headers`, rate limit).

## Future / Optional (YAGNI until needed)

- [ ] **Word spellings table**: populate `spellings` / `spelling_count` once a canonical spellings table exists in `loglan_core`.
- [ ] **Metrics / OpenTelemetry**: add only if multi-instance scaling or SLO alerting becomes necessary.
- [ ] **HTTP caching (`ETag` / `Cache-Control`)**: add on catalog endpoints if read traffic grows significantly.
