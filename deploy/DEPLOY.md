# Deploying the demo

Two options: Render (no credit card, one blueprint) or Fly.io. Both run browse mode. The hosted
site has no `kiro-cli`, so it is for browsing results: submitting a paper there is refused with a notice
(`PAPERSTEIN_SUBMISSIONS_ENABLED=false`, already set in `render.yaml` and `backend.fly.toml`).

## Option A: Render + Neon (no credit card)

Neither service asks for a card. When Render's 750 free instance hours a month run out, free web
services are suspended until the next month, so there is no surprise bill. Free services sleep
after 15 minutes idle; the first request after that takes about a minute (the site wakes, then
the API). The database is Neon, because Render's own free Postgres is deleted after 30 days.

1. Database: create a Neon project, copy its connection string
   (`postgresql://...?sslmode=require`), and load the local data, as in Option B step 1 below
   (`pg_dump`, `CREATE EXTENSION vector`, load, `sanitize.sql`).
2. Render dashboard > New > Blueprint > pick this repository > Apply. `render.yaml` creates
   `paperstein-api` and `paperstein` (the site) and prompts for two values:
   - `DATABASE_URL` on `paperstein-api`: the Neon connection string, pasted as is.
   - `BACKEND_URL` on `paperstein`: the public URL of `paperstein-api` (for example
     `https://paperstein-api.onrender.com`, shown on its dashboard page). Free web services cannot
     receive private-network traffic, so the public URL is required.
   If you skip a prompt, set the value later under the service's Environment tab and redeploy.
3. Transcripts: run-transcript files stay on the machine the agent ran on. Copy them into the
   database (the site's "Show transcript" reads them from there), from `backend/` on that machine:
   `DATABASE_URL="$NEON_DIRECT_URL" uv run python -m app.import_transcripts`. Re-run it after new
   runs; it replaces stored copies.
4. Judge account: if the local data already has a `judge` user, it comes across with its password.
   Otherwise create one from the `paperstein-api` Shell tab, in the team that owns the demo
   projects: `python -m app.create_user --username judge --name "Kiroween judge" --team-id <team_id>`.
   It prints the password once.

## Option B: Fly.io

Browse mode: the public site shows real, already-finished reproductions. It does not run the
agent (that needs `kiro-cli` and a cluster, see the README). Total hands-on time: about 10 minutes.

Prerequisites: `brew install flyctl && fly auth login`, and a free Postgres with pgvector
(Neon or Supabase; both include the `vector` extension).

Billing: without a card Fly gives $1 of credit that expires after 7 days. With a card the Free
plan covers $5 of usage a month, but there is no hard stop: going over moves the organization to
Pay As You Go and the whole month is billed at standard rates. The Free plan allows 3 machines in
total and `fly deploy` creates 2 per app by default, so every deploy below passes `--ha=false`.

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
fly deploy . --ha=false --config deploy/fly/backend.fly.toml
```

### 3. Frontend

Edit `BACKEND_URL` in `deploy/fly/frontend.fly.toml` to `http://<prefix>-api.internal:8000`, then:

```bash
fly launch --no-deploy --copy-config --config deploy/fly/frontend.fly.toml --name <prefix>
fly deploy . --ha=false --config deploy/fly/frontend.fly.toml
```

The site is at `https://<prefix>.fly.dev`.

### 4. Judge account

```bash
fly ssh console --config deploy/fly/backend.fly.toml -C \
  "python -m app.create_user --username judge --name 'Kiroween judge' --team-id <team_id>"
```

It prints the password once. Self-service sign-up stays off.
