# Paperstein frontend

A deliberately plain **dev console** for exercising the backend `/api/*` routes.
No framework and little styling — the goal is working wiring, not looks.

## Running

With the full stack up (`docker compose up --build` from the repo root) and the
backend seeded (`docker compose exec backend python -m app.seed`), open
<http://localhost:8080>. The frontend's nginx proxies `/api/*` to the backend,
so the browser uses a single origin.

For a dev server with hot reload (proxying to a backend on `localhost:8000`):

```bash
cd frontend
bun install
bun run dev
```

## Using the console

1. **Sign in or sign up.** Log in with a username and password, or create an
   account with the sign-up form (it logs you in immediately). Seeded users are
   `alice`, `bob`, `carol`, `dave` — all with password `paperstein`. Auth uses a
   JWT bearer token, stored in `localStorage`, so a reload stays signed in (until
   the token expires); **Log out** clears it.
2. **Pick a team** from the dropdown (your teams, from `GET /api/me/teams`, with
   your role). Or **create a team**; it's added and auto-selected.
3. **Pick a project** from the per-team dropdown (shown as *name (status)*), or
   **submit a project** — give it a name, and optionally a source ref and/or a
   GitHub URL. The new project is added and selected. **Get project** fetches the
   selected project's full detail.
4. The **public feed**, **health**, and **get agent session** panels round out
   the routes that exist today. (Sessions have no list endpoint, so that one
   takes an id.)

No UUID copying for the common flow: teams and projects are chosen from
dropdowns driven by the logged-in user.

## Scope

Only endpoints that exist in the backend today are wired. Knowledge-base add/
search, project reports as a standalone view, and the agent-token experiment
submission are intentionally left out. Project submissions still end in `failed`
and in-progress runs stay `fixing`/`running` — that is real backend state
pending the agent/worker work (Task 20), and the UI shows it as-is.

## Layout

- `src/api/types.ts` — TypeScript mirror of the backend request/response models.
- `src/api/client.ts` — the single `fetch` wrapper (bearer token) and the typed
  `api.*` methods, including `signUp` and `login`.
- `src/ui/session.ts` — the signed-in identity (bearer token + resolved user).
- `src/ui/selection.ts` — the current team/project selection shared by panels.
- `src/ui/login.ts` — the login and sign-up forms.
- `src/ui/console.ts` — the signed-in console (dropdowns + panels).
- `src/ui/app.ts` — swaps between login and console, and restores a persisted
  token on load.

## Checks

```bash
bun run format
bun run lint
bun run build          # tsc typecheck + Vite build
bun test --coverage    # 100% coverage enforced
```
