FROM node:22.12-alpine AS frontend-build

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --ignore-scripts
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
ARG VITE_API_URL=""
ENV VITE_API_URL=${VITE_API_URL}
RUN npm run build

FROM python:3.11-slim AS backend-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    AUTH_MODE=basic \
    AI_MODE=template \
    PORT=10000

WORKDIR /app
RUN useradd --create-home --shell /usr/sbin/nologin appuser
COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install --no-cache-dir .
COPY alembic.ini ./
COPY alembic ./alembic
COPY data ./data

# The template path only uses the backend reference and deterministic templates.
FROM backend-base AS ai-offline
COPY ai/src ./ai/src

FROM ai-offline AS ai-network
USER root
RUN pip install --no-cache-dir ".[ai-network]"
USER appuser

FROM backend-base AS template

USER root
RUN apt-get update \
    && apt-get install --no-install-recommends --yes nginx apache2-utils ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /tmp/nginx-client-body /tmp/nginx-proxy /var/cache/nginx /var/log/nginx \
    && chown -R appuser:appuser /etc/nginx /var/cache/nginx /var/log/nginx /tmp/nginx-client-body /tmp/nginx-proxy
COPY --from=frontend-build /frontend/dist /usr/share/nginx/html
COPY deploy/nginx.conf /etc/nginx/nginx.conf.template
COPY scripts/render-entrypoint.sh /usr/local/bin/render-entrypoint.sh
RUN chmod 755 /usr/local/bin/render-entrypoint.sh \
    && chown -R appuser:appuser /usr/share/nginx/html /app /usr/local/bin/render-entrypoint.sh

USER appuser
EXPOSE 10000
ENTRYPOINT ["/usr/local/bin/render-entrypoint.sh"]
