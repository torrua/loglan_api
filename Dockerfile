FROM ghcr.io/astral-sh/uv:latest AS uv_installer
FROM python:3.13-slim

WORKDIR /app
COPY --from=uv_installer /uv /uvx /bin/

COPY requirements.txt ./
RUN uv venv /opt/venv && \
    uv pip install --no-cache -r requirements.txt --python /opt/venv/bin/python

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd -r appgroup && useradd -r -g appgroup -d /app -s /sbin/nologin appuser

COPY app/ ./app/
COPY alembic/ ./alembic/
COPY alembic_users/ ./alembic_users/
COPY alembic.ini alembic_users.ini main.py ./

RUN chown -R appuser:appgroup /app
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

CMD ["sh", "-c", "alembic upgrade head && ([ -z \"$USERS_DATABASE_URL\" ] || alembic -c alembic_users.ini upgrade head) && uvicorn main:app --host 0.0.0.0 --port 8000 --proxy-headers"]
