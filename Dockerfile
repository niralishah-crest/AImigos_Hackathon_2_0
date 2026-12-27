# IntegrationAtlas API. Setup steps: docs/DEPLOYMENT.md
FROM python:3.12-slim

RUN pip install --no-cache-dir uv
WORKDIR /app
ENV UV_LINK_MODE=copy PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY config ./config
RUN uv sync --frozen --no-dev

# Render passes the service's environment variables as build arguments. A new checksum forces a new download.
ARG ATLAS_DB_URL
ARG ATLAS_DB_SHA256
COPY deploy/fetch_db.py ./deploy/fetch_db.py
RUN python deploy/fetch_db.py "$ATLAS_DB_URL" "$ATLAS_DB_SHA256" /data/atlas.db

RUN useradd --create-home atlas && chown -R atlas:atlas /data
USER atlas

EXPOSE 10000
CMD ["sh", "-c", "exec atlas --data-dir /data serve --host 0.0.0.0 --port ${PORT:-10000}"]
