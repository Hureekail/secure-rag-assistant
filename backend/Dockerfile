# syntax=docker/dockerfile:1

# ---- build: resolve the locked dependencies into a virtual environment ----
FROM python:3.13-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.25 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# Dependencies first, so code changes do not invalidate this layer.
# --frozen installs exactly what uv.lock pins without resolving again: the lockfile also names the
# test-only mock-systems package by its path outside this build context. CI runs
# `uv sync --locked`, which fails when uv.lock is out of date.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-project

COPY . /src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# ---- models: the pinned embedding model, checked against the digests in models.toml ----
# Containers have no internet access, so the model files are part of the image.
FROM python:3.13-slim-trixie AS models
WORKDIR /fetch
COPY models.toml scripts/fetch_models.py ./
RUN python -I fetch_models.py --manifest models.toml --dest /models

# ---- runtime: only the virtual environment and the models, run as an unprivileged user ----
FROM python:3.13-slim-trixie AS runtime
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
COPY --from=build /app/.venv /app/.venv
COPY --from=models /models /app/models
# ONNX Runtime reports usage to Microsoft unless told not to; the code switches it off as well.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ORT_DISABLE_TELEMETRY=1
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["uvicorn", "exhibition_assistant.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
