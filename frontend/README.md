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

1. **Sign in.** There is no real auth or sign-up yet — the backend only knows the
   seeded users. Click a seeded user (`alice`, `bob`, `carol`, `dave`) or type a
   reference and click **Sign in**. The reference is validated with
   `GET /api/me`; a bad one shows an inline error instead of letting later calls
   fail. You stay signed in across reloads (the reference is kept in
   `localStorage`); **Log out** clears it.
2. **Pick a team** from the dropdown (loaded from `GET /api/me/teams` — the teams
   you belong to, with your role). Or **create a team**; the new team is added to
   the dropdown and auto-selected.
3. **Pick a project** from the per-team dropdown (loaded from the selected team),
   or **submit a project** to the selected team; the new project is added and
   selected. **Get project** fetches the selected project's full detail.
4. The **public feed**, **health**, and **get agent session** panels round out the
   routes that exist today. (Sessions have no list endpoint, so that one still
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
- `src/api/client.ts` — the single `fetch` wrapper and the typed `api.*` methods.
- `src/ui/session.ts` — the signed-in identity (reference + resolved user).
- `src/ui/selection.ts` — the current team/project selection shared by panels.
- `src/ui/login.ts` — the sign-in view.
- `src/ui/console.ts` — the signed-in console (dropdowns + panels).
- `src/ui/app.ts` — swaps between login and console on sign-in/out.

## Checks

```bash
bun run format
bun run lint
bun run build          # tsc typecheck + Vite build
bun test --coverage    # 100% coverage enforced
```
