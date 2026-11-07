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
COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
