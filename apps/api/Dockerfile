# syntax=docker/dockerfile:1
# Quarry API: multi-stage, non-root. Build context is apps/api.

FROM python:3.13-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.12.13 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --locked --no-dev --no-install-project

RUN apt-get update && apt-get install -y --no-install-recommends build-essential curl ca-certificates \
    && curl -fsS https://www.sqlite.org/2026/sqlite-autoconf-3510300.tar.gz -o sqlite.tar.gz \
    && echo '81f5be397049b0cae1b167f2225af7646fc0f82e4a9b3c48c9ea3a533e21d77a  sqlite.tar.gz' | sha256sum -c - \
    && tar -xzf sqlite.tar.gz && cd sqlite-autoconf-3510300 \
    && ./configure --prefix=/opt/sqlite --disable-static --disable-readline \
    && make -j2 && make install

FROM python:3.13-slim AS runtime
ENV PATH="/opt/venv/bin:$PATH" \
    LD_LIBRARY_PATH="/opt/sqlite/lib" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATABASE_URL="sqlite+aiosqlite:////data/quarry.db"
RUN useradd --system --uid 10001 --create-home quarry && mkdir /data && chown quarry /data
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/sqlite/lib /opt/sqlite/lib
RUN python -c "import sqlite3; assert sqlite3.sqlite_version_info >= (3, 51, 3), sqlite3.sqlite_version"
WORKDIR /app
COPY --chown=quarry app ./app
USER quarry
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"
# One worker: the job queue, scheduler and SQLite write lock live in-process.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-access-log"]
