# Loglan API

![pylint](https://img.shields.io/badge/PyLint-10.00-brightgreen?logo=python&logoColor=white)
![Bandit Status](https://img.shields.io/github/actions/workflow/status/torrua/loglan_api/bandit.yml?label=bandit)
![Black Status](https://img.shields.io/github/actions/workflow/status/torrua/loglan_api/black.yml?label=Black&labelColor=black)
![GitHub License](https://img.shields.io/github/license/torrua/loglan_api)

Async REST API for the Loglan Online Dictionary (LOD), built with **FastAPI**, **Pydantic v2**, **SQLAlchemy 2.0 (async)**, and **loglan-core >= 0.7.1**.

- Swagger UI: `/docs`
- Healthcheck: `GET /health`

## API v2 Overview (`/api/v2`)

### Read Endpoints (Public)

- `GET /api/v2/words` — filter by `name`, `type`, `type_x`, `group`, `key`, `language`, `event_id`, `author`, `origin`, `origin_x`, `q` (with `detailed`, `case_sensitive`, `limit`, `offset`)
- `GET /api/v2/words/{word_id}` — detailed word view (`definitions`, `authors`, `derivatives`, `djifoa`, `complexes`)
- `GET /api/v2/words/{word_id}/derivatives` — paginated derivatives
- `GET /api/v2/definitions` — filter by `key`, `language`, `event_id`, `q`
- `GET /api/v2/keys` — filter by `word`, `language`, `event_id`
- `GET /api/v2/types`, `GET /api/v2/authors`, `GET /api/v2/syllables`, `GET /api/v2/settings` (read-only)
- `GET /api/v2/events`, `GET /api/v2/events/latest`, `GET /api/v2/events/{event_id}/words`
- `GET /api/v2/search` — paginated search across keywords and definition bodies

### Write Endpoints (RBAC Protected)

- **`editor`** (`POST`/`PATCH` on `words`, `definitions`, `authors`, `keys`, and M2M links `POST /words/{id}/authors/{author_id}`, `POST /words/{id}/derivatives/{child_id}`)
- **`admin`** (`DELETE` on all writable entities/links + `POST`/`PATCH`/`DELETE` on `events`, `types`, `syllables`)

### Authentication

Supports:
- `Authorization: Bearer <token>` or `X-API-Key: <token>`
- Telegram Mini App `initData` via `X-Telegram-Init-Data` or `Authorization: tma <initData>` (HMAC-SHA256 + `auth_date` TTL)

## Environment Variables

- `LOD_DATABASE_URL_ASYNC` — async SQLAlchemy connection string (e.g. `postgresql+asyncpg://...`)
- `LOD_ADMIN_TOKENS` / `LOD_API_TOKEN` — comma-separated admin tokens
- `LOD_EDITOR_TOKENS` — comma-separated editor tokens
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_IDS`, `TELEGRAM_EDITOR_IDS`, `TELEGRAM_INIT_DATA_TTL_SECONDS` (default `3600`)
- `LOD_CORS_ORIGINS` — comma-separated CORS origins (default `*`)

## Local Run & Checks

```bash
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
pytest -q
ruff check app main.py tests
mypy app main.py --ignore-missing-imports
bandit -r app main.py -q
```
