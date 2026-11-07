# Paperstein frontend

A small single-page app over the Paperstein API: real client-side routing with
a sidebar, built in plain TypeScript (no framework) on Vite + Bun.

## Running

With the full stack up (`docker compose up --build` from the repo root) and the
backend seeded (`docker compose exec backend python -m app.seed`), open
<http://localhost:8080>. nginx serves the built app and proxies `/api/*` to the
backend, and falls back to `index.html` so deep links (e.g. `/account`) work.

Dev server with hot reload (proxying to a backend on `localhost:8000`):

```bash
cd frontend
bun install
bun run dev
```

## Routes

Real URLs via the History API — back/forward and deep links work:

- `/login`, `/signup` — signed-out pages. Sign-up logs you in.
- `/` — home feed (public projects), the landing page after login.
- `/projects` — all your projects across every team, with a "group by team"
  toggle, and a form to submit a new project to a chosen team.
- `/projects/:id` — a project's details, with edit (name/visibility) and delete
  (both leader-only on the backend).
- `/account` — your profile (edit display name, change password, delete
  account) and your teams (create one, open one).
- `/teams/:id` — a team's members (add by username / remove), rename, and
  delete. Leader-only actions are enforced by the backend.

Auth uses a JWT bearer token kept in `localStorage`; a reload restores the
session by validating the token via `GET /api/me`. Seeded users: `alice`, `bob`,
`carol` (password `paperstein`).

## Layout

- `src/api/` — the typed client (`client.ts`) and the request/response types
  (`types.ts`); the single place that calls `fetch`.
- `src/ui/router.ts` — the hand-rolled History-API router (path patterns with
  `:params`, link interception, back/forward).
- `src/ui/app.ts` — maps routes to pages and guards signed-in routes.
- `src/ui/shell.ts` — the sidebar + content layout.
- `src/ui/pages/` — one module per page.
- `src/ui/{session,view,dom,field}.ts` — session store, render helpers, and DOM
  builders. All DOM is built with `textContent`/attributes, never `innerHTML`.

## Checks

```bash
bun run format
bun run lint
bun run build          # tsc typecheck + Vite build
bun test --coverage    # 100% line coverage enforced
```
