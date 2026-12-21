FROM node:22.12-alpine AS frontend-build

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --ignore-scripts
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
ARG VITE_API_URL=""
ARG VITE_AUTH_MODE=accounts
ENV VITE_API_URL=${VITE_API_URL}
ENV VITE_AUTH_MODE=${VITE_AUTH_MODE}
RUN case "$VITE_AUTH_MODE" in accounts|basic) ;; *) exit 1 ;; esac && npm run build

FROM python:3.11-slim AS backend-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    AUTH_MODE=accounts \
    AI_MODE=network \
    AI_USE_BACKEND_REFERENCE=false \
    AI_APPLICATION_TIMEOUT_SECONDS=240 \
    RAG_DATA_DIR=/var/lib/vrach/rag \
    PORT=10000

WORKDIR /app
RUN useradd --create-home --shell /usr/sbin/nologin appuser
COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install --no-cache-dir .
COPY alembic.ini ./
COPY alembic ./alembic
COPY data ./data

FROM backend-base AS runtime-base
USER root
RUN apt-get update \
    && apt-get install --no-install-recommends --yes nginx apache2-utils ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /tmp/nginx-client-body /tmp/nginx-proxy /var/cache/nginx /var/log/nginx \
    && mkdir -p /var/lib/nginx/client_body /var/lib/nginx/fastcgi /var/lib/nginx/proxy \
        /var/lib/nginx/scgi /var/lib/nginx/uwsgi /var/lib/vrach/rag \
    && chown -R appuser:appuser /etc/nginx /var/cache/nginx /var/log/nginx /var/lib/nginx \
        /tmp/nginx-client-body /tmp/nginx-proxy /var/lib/vrach/rag
COPY ai/src ./ai/src
COPY --from=frontend-build /frontend/dist /usr/share/nginx/html
COPY deploy/nginx.conf /etc/nginx/nginx.conf.template
COPY scripts/render-entrypoint.sh /usr/local/bin/render-entrypoint.sh
RUN chmod 755 /usr/local/bin/render-entrypoint.sh \
    && chown -R appuser:appuser /usr/share/nginx/html /app /usr/local/bin/render-entrypoint.sh

FROM runtime-base AS template
ENV AI_MODE=template \
    AI_USE_BACKEND_REFERENCE=true

FROM runtime-base AS ai-network
USER root
RUN pip install --no-cache-dir ".[ai-network]"
USER appuser

FROM ai-network AS render

USER appuser
EXPOSE 10000
ENTRYPOINT ["/usr/local/bin/render-entrypoint.sh"]
