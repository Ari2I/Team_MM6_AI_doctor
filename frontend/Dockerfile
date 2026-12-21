FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY index.html tsconfig.json vite.config.ts ./
COPY src ./src
ARG VITE_API_URL=""
ENV VITE_API_URL=${VITE_API_URL}
ARG VITE_AUTH_MODE=accounts
RUN case "$VITE_AUTH_MODE" in basic|accounts) ;; *) exit 1 ;; esac && \
    npm run build && printf '%s\n' "$VITE_AUTH_MODE" > /app/auth-mode

FROM nginx:stable-alpine
RUN apk add --no-cache apache2-utils curl
COPY --from=build /app/auth-mode /etc/nginx/auth-mode
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --chmod=755 docker-entrypoint.d/40-basic-auth.sh /docker-entrypoint.d/40-basic-auth.sh
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
