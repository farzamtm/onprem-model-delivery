# Inference Server image. Contains only code and libraries, never a model: on start it
# downloads the configured Model Version from the Model Hub into the /models volume if
# it isn't there yet, checks every sha256, then serves (inference-server serve --fetch).
# A restart with the model already on the volume downloads nothing.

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
    && useradd --system --uid 10001 --no-create-home inference \
    && mkdir -p /models \
    && chown inference /models
COPY --from=build /app/.venv /app/.venv
# HF_HOME and XDG_CACHE_HOME point to /tmp so the libraries find a writable place with a
# read-only root filesystem (compose mounts /tmp as tmpfs). Nothing is downloaded there.
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/tmp/huggingface \
    XDG_CACHE_HOME=/tmp/cache \
    INFERENCE_MODELS_DIR=/models
WORKDIR /app
USER inference
# Downloaded Model Versions live here, outside the image: /models/<name>/<version>.
VOLUME ["/models"]
EXPOSE 8000
# Healthy = model loaded and able to classify. The start period covers the first
# download (minutes for a large model); a restart with the model on the volume is fast.
HEALTHCHECK --interval=15s --timeout=3s --start-period=30m --start-interval=2s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready')"]
CMD ["inference-server", "serve", "--fetch", "--host", "0.0.0.0", "--port", "8000"]
