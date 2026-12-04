# Deploying the demo to Fly.io

Browse mode: the public site shows real, already-finished reproductions. It does not run the
agent (that needs `kiro-cli` and a cluster, see the README). Total hands-on time: about 10 minutes.

Prerequisites: `brew install flyctl && fly auth login`, and a free Postgres with pgvector
(Neon or Supabase; both include the `vector` extension).

## 1. Database

1. Create a Neon project and copy its connection string (`postgresql://...?sslmode=require`).
   The backend maps `sslmode` onto asyncpg's `ssl` and drops `channel_binding`, so paste it as is.
2. Copy the local data (finished runs, knowledge base) into it:

   ```bash
   docker compose exec -T db pg_dump -U paperstein --no-owner paperstein > /tmp/paperstein.sql
   psql "$NEON_URL" -c 'CREATE EXTENSION IF NOT EXISTS vector' && psql "$NEON_URL" < /tmp/paperstein.sql
   ```

   The dump also holds the seeded example users. To keep only real data, run
   `psql "$NEON_URL" -c "DELETE FROM \"user\" WHERE username IN ('alice','bob','carol','dave')"`
   after creating your own account in step 4, or skip it and use alice for the demo.

## 2. Backend

```bash
fly launch --no-deploy --copy-config --config deploy/fly/backend.fly.toml --name <prefix>-api
fly secrets set --config deploy/fly/backend.fly.toml \
  DATABASE_URL="$NEON_URL" JWT_SECRET="$(openssl rand -hex 32)"
fly deploy --config deploy/fly/backend.fly.toml
```

## 3. Frontend

Edit `BACKEND_URL` in `deploy/fly/frontend.fly.toml` to `http://<prefix>-api.internal:8000`, then:

```bash
fly launch --no-deploy --copy-config --config deploy/fly/frontend.fly.toml --name <prefix>
fly deploy --config deploy/fly/frontend.fly.toml
```

The site is at `https://<prefix>.fly.dev`.

## 4. Judge account

```bash
fly ssh console --config deploy/fly/backend.fly.toml -C \
  "python -m app.create_user --username judge --name 'Kiroween judge'"
```

It prints the password once. Self-service sign-up stays off.
