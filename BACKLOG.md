# BACKLOG.md

Prioritized backlog based on the project audit.

## High Priority

- [ ] **Fix Mypy strict errors (7 errors)**:
  - `app/models.py:133` — missing type parameters for `list`
  - `app/create_router.py:70, 92` — missing type parameters for `list` and `dict`
  - `app/routers.py:54` — incompatible types passed to `create_router` (`ModelMetaclass` vs `Base`, `Callable` signature)
- [ ] **Add automated tests**:
  - Add `pytest` and `httpx` to `requirements-dev.txt`.
  - Create `tests/` with smoke tests (FastAPI `TestClient` / `AsyncClient` with mocked DB session) and validator unit tests.

## Medium Priority

- [ ] **Update CI workflows**:
  - Add `mypy` and `pytest` checks to `.github/workflows/`.
- [ ] **Graceful env validation**:
  - Consider `pydantic-settings` or lazy/lifespan DB initialization in `app/engine.py` so importing `app` without `LOD_DATABASE_URL_ASYNC` does not immediately raise `ValueError` during tooling/test discovery.

## Low Priority

- [ ] **Dependency & Python version check**:
  - Review `requirements.txt` and `Dockerfile` (`python:3.12-alpine`) for any security or compatibility updates.
- [ ] **Documentation**:
  - Expand `README.md` with local setup instructions (`.env` example, running with `uvicorn`, running linters).

## Future / YAGNI-Deferred (Add Only When Needed)

- [ ] **`orjson` (`ORJSONResponse`)**:
  - Add only when profiling shows `json.dumps` serialization is a measurable latency bottleneck.
- [ ] **`granian` or `uvicorn[standard]` (`uvloop` + `httptools`)**:
  - Add only when HTTP parsing / event-loop throughput becomes a bottleneck under real load.
- [ ] **`pydantic-settings`**:
  - Replace `os.getenv(...)` calls only when the number of config variables grows beyond a handful.
- [ ] **Rate limiting (`slowapi` or reverse-proxy rules)**:
  - Prefer Nginx/Caddy/Cloudflare rate limiting; add `slowapi` only if the API is exposed directly without a proxy.
- [ ] **Observability (`prometheus-fastapi-instrumentator`, `structlog`, `sentry-sdk`)**:
  - Add only when deploying to an environment with Prometheus/Grafana or Sentry.
- [ ] **`uv` in `Dockerfile`**:
  - Switch from `pip` to `uv` only if Docker image build time becomes a CI bottleneck.
