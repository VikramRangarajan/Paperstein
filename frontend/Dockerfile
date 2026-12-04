# Paperstein frontend: build the Vite bundle with Bun, serve it with nginx.
# Build context is the repo root (see docker-compose.yml).

FROM oven/bun:1.3 AS build
WORKDIR /app

COPY frontend/package.json frontend/bun.lock ./
RUN --mount=type=cache,target=/root/.bun/install/cache \
    bun install --frozen-lockfile

COPY frontend/ ./
RUN bun run build

FROM nginx:1.29-alpine
# The official nginx image renders /etc/nginx/templates/*.template with env vars at start.
COPY frontend/templates/default.conf.template /etc/nginx/templates/default.conf.template
ENV BACKEND_URL=http://backend:8000
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
# busybox wget ships with the alpine base image.
HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
  CMD wget -q --spider http://127.0.0.1/ || exit 1
