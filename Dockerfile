FROM python:3.12.11-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src
ENV UV_HTTP_TIMEOUT=60 UV_HTTP_RETRIES=3
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY requirements.lock .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip sync --system --require-hashes requirements.lock
COPY pyproject.toml requirements.in requirements-dev.in alembic.ini alembic-rag.ini ./
COPY src ./src
COPY migrations ./migrations
COPY migrations_rag ./migrations_rag
COPY configs ./configs
COPY data ./data
COPY tools ./tools
RUN useradd --uid 10001 --create-home nimbus
USER nimbus
CMD ["uvicorn", "nimbusdesk.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM runtime AS test
USER root
COPY requirements-dev.lock .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system --no-deps --require-hashes -r requirements-dev.lock
COPY tests ./tests
USER nimbus
CMD ["pytest", "-q", "-p", "no:cacheprovider"]
