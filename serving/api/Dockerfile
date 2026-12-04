# Build from the repository root:
#   docker build -f serving/api/Dockerfile -t ruhrops-api .
# The data snapshot (DuckDB export of the Gold tables) is part of the image, so
# an image tag pins code, prompt, SQL guard and data together.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build
COPY --from=ghcr.io/astral-sh/uv:0.9@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4 /uv /bin/uv
WORKDIR /app
COPY serving/api/pyproject.toml serving/api/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY serving/api/src ./src
COPY training/src/ruhrops_train ./src/ruhrops_train

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
RUN useradd --uid 10001 --no-create-home app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/src /app/src
COPY training/data/ruhrops.duckdb training/data/schema.json /data/
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app/src RUHROPS_DATA_DIR=/data PYTHONDONTWRITEBYTECODE=1
USER 10001
EXPOSE 8080
HEALTHCHECK NONE
CMD ["python", "-m", "ruhrops_api.app"]
