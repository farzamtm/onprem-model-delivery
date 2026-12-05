# Model Hub image. Contains only code and libraries; models, tokens and Assigned
# Versions live on volumes mounted at /data, so the image stays small and holds no secrets.

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim
# Apply Debian security fixes that are newer than the base image.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --no-create-home hub \
    && mkdir -p /data/models /data/tokens \
    && chown -R hub /data
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    MODEL_HUB_STORAGE_DIR=/data/models \
    MODEL_HUB_TOKENS_FILE=/data/tokens/tokens.json \
    MODEL_HUB_ASSIGNMENTS_FILE=/data/tokens/assignments.json
USER hub
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health')"]
CMD ["model-hub", "serve", "--host", "0.0.0.0", "--port", "8080"]
