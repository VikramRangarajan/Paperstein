# Paperstein frontend

A deliberately plain **dev console** for exercising the backend `/api/*` routes
by hand. No framework and no styling to speak of — the goal is to prove the
wiring works, not to look good.

## Running

With the full stack up (`docker compose up --build` from the repo root), open
<http://localhost:8080>. The frontend's nginx proxies `/api/*` to the backend,
so the browser talks to a single origin.

For a dev server with hot reload (proxying to a backend on `localhost:8000`):

```bash
cd frontend
bun install
bun run dev
```

## Using the console

1. Seed the backend first (`docker compose exec backend python -m app.seed`).
2. In the **identity bar**, type a seeded auth reference (`alice`, `bob`,
   `carol`, or `dave`) and click **Set identity**. This is sent as the
   `X-Auth-Reference` header on every request; there is no real auth yet.
3. Each panel maps to one route: health, home feed, create team, submit project,
   list/get projects, get agent session, add/search knowledge base, and the
   internal experiment submission (which takes a per-project agent token, e.g.
   `dev-agent-token-bert` from the seed). Fill the fields, click the button, and
   the raw JSON response (or the error) is shown below it.

Copy ids between panels: create a team, paste its `id` into **Submit project**,
then paste the returned project `id` into **Get project**, and so on.

## Layout

- `src/api/types.ts` — TypeScript mirror of the backend request/response models.
- `src/api/client.ts` — the single `fetch` wrapper and the typed `api.*` methods.
- `src/ui/` — the DOM helpers, the session (identity) store, the reusable
  panel, and `app.ts` which assembles one panel per route.

## Checks

```bash
bun run format
bun run lint
bun run build          # tsc typecheck + Vite build
bun test --coverage    # 100% coverage enforced
```
