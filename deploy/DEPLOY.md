# Deploying the demo

Two options: Render (no credit card, one blueprint) or Fly.io. Both run browse mode. The hosted
site has no `kiro-cli`, so it is for browsing results: submitting a paper there fails with an error.

## Option A: Render (simplest)

1. Render dashboard > New > Blueprint > pick this repository > Apply. `render.yaml` creates
   the free Postgres, `paperstein-api`, and `paperstein` (the site). Render prompts for
   `BACKEND_URL` on the site: enter the public URL of `paperstein-api` (for example
   `https://paperstein-api.onrender.com`, shown on its dashboard page). Free web services cannot
   receive private-network traffic, so the public URL is required. If you skip the prompt, set
   `BACKEND_URL` later under the site's Environment tab and redeploy.
2. Copy local data in (finished runs, knowledge base). Use the database's External URL from
   the Render dashboard as `$DB_URL`:

   ```bash
   docker compose exec -T db pg_dump -U paperstein --no-owner --no-acl paperstein > /tmp/paperstein.sql
   psql "$DB_URL" -c 'CREATE EXTENSION IF NOT EXISTS vector' && psql "$DB_URL" < /tmp/paperstein.sql
   ```

   Do this before the backend's first start, or drop its empty tables first
   (`psql "$DB_URL" -c 'DROP SCHEMA public CASCADE; CREATE SCHEMA public'`).
3. `psql "$DB_URL" -f deploy/sanitize.sql`: disables the seeded users (their password is
   public) and prints the team ids.
4. Create the judge account from the `paperstein-api` Shell tab, in the team that owns the
   demo projects so its knowledge base is visible:
   `python -m app.create_user --username judge --name "Kiroween judge" --team-id <team_id>`.
   It prints the password once.

Free Render services sleep after 15 minutes idle; the first request takes about a minute.

## Option B: Fly.io

Browse mode: the public site shows real, already-finished reproductions. It does not run the
agent (that needs `kiro-cli` and a cluster, see the README). Total hands-on time: about 10 minutes.

Prerequisites: `brew install flyctl && fly auth login`, and a free Postgres with pgvector
(Neon or Supabase; both include the `vector` extension).

### 1. Database

1. Create a Neon project and copy its connection string (`postgresql://...?sslmode=require`).
   The backend maps `sslmode` onto asyncpg's `ssl` and drops `channel_binding`, so paste it as is.
2. Copy the local data (finished runs, knowledge base) into it:

   ```bash
   docker compose exec -T db pg_dump -U paperstein --no-owner paperstein > /tmp/paperstein.sql
   psql "$NEON_URL" -c 'CREATE EXTENSION IF NOT EXISTS vector' && psql "$NEON_URL" < /tmp/paperstein.sql
   ```

3. `psql "$NEON_URL" -f deploy/sanitize.sql` (disables the seeded users, prints team ids).

Run every `fly` command from the repository root. The trailing `.` in `fly deploy .` is the
Docker build context, which must be the repo root because both Dockerfiles `COPY backend/...` or
`frontend/...`. `deploy/fly/backend.fly.toml` runs Uvicorn on `::` (Fly's `.internal` network is
IPv6-only) and keeps one machine running, because `.internal` traffic does not wake a stopped one.

### 2. Backend

```bash
fly launch --no-deploy --copy-config --config deploy/fly/backend.fly.toml --name <prefix>-api
fly secrets set --config deploy/fly/backend.fly.toml \
  DATABASE_URL="$NEON_URL" JWT_SECRET="$(openssl rand -hex 32)"
fly deploy . --config deploy/fly/backend.fly.toml
```

### 3. Frontend

Edit `BACKEND_URL` in `deploy/fly/frontend.fly.toml` to `http://<prefix>-api.internal:8000`, then:

```bash
fly launch --no-deploy --copy-config --config deploy/fly/frontend.fly.toml --name <prefix>
fly deploy . --config deploy/fly/frontend.fly.toml
```

The site is at `https://<prefix>.fly.dev`.

### 4. Judge account

```bash
fly ssh console --config deploy/fly/backend.fly.toml -C \
  "python -m app.create_user --username judge --name 'Kiroween judge' --team-id <team_id>"
```

It prints the password once. Self-service sign-up stays off.
