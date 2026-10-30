---
inclusion: always
---

# Tech stack & tooling

## Backend

- **Language:** Python **3.14**
- **Web framework:** [FastAPI](https://fastapi.tiangolo.com/) — async, typed,
  auto OpenAPI docs.
- **Server:** [Uvicorn](https://www.uvicorn.org/) — ASGI server that runs the app.
- **ORM:** [SQLModel](https://sqlmodel.tiangolo.com/) — SQLAlchemy + Pydantic in
  one. Models double as DB tables and request/response schemas.
- **Database:** **Postgres** everywhere — in **all** environments including local
  development. Do **not** use SQLite (not even as a dev/debug fallback). The
  connection string comes from the `DATABASE_URL` environment variable and must
  be a Postgres URL (`postgresql://...`); there is no file-based fallback.
  - Local dev: Postgres runs as a container via Docker Compose (see
    Containerization below).
  - Production: a managed Postgres (e.g. Neon or Supabase free tier).

### Backend tooling (required)

- **[uv](https://docs.astral.sh/uv/)** — project & dependency manager. Source of
  truth is `pyproject.toml`; the resolved graph is pinned in `uv.lock`. Pin the
  project to Python **3.14** (`requires-python = ">=3.14"` and a matching
  `.python-version`).
- **[ruff](https://docs.astral.sh/ruff/)** — does **both** linting and
  formatting. No separate Black/Flake8/isort.
- **[pyrefly](https://pyrefly.org/)** — Meta's Rust-based static type checker for
  Python (a pyright/mypy alternative). Installed as a dev dependency via uv; it is
  not preinstalled.
- **[pytest](https://docs.pytest.org/)** + **[httpx2](https://pydantic.dev/docs/httpx2/)**
  — tests exercise the FastAPI app over HTTP via httpx2's ASGI transport. httpx2
  is Pydantic's maintained fork of httpx (0.28.1) with the same public API.

### Backend commands (run from `backend/`)

```bash
uv python install 3.14  # ensure Python 3.14 is available
uv sync                 # create venv + install exactly from uv.lock
uv add <pkg>            # add a runtime dependency
uv add --dev <pkg>      # add a dev dependency (e.g. uv add --dev pyrefly)
uv run ruff format .    # auto-format
uv run ruff check .     # lint (add --fix to auto-fix)
uv run pyrefly check    # type check
uv run pytest           # run tests
uv run uvicorn app.main:app --reload   # dev server
```

## LLM & analysis

Paperstein analyzes papers and repositories with an LLM. Keep the LLM client
behind a small, typed interface so the rest of the app does not depend on a
specific provider. Read API keys and model names from environment variables;
never hard-code secrets.

## Repository operations

Forking and fixing repositories is a core capability. Prefer the official host
CLI/API (e.g. the GitHub CLI `gh` or REST API) for forking, and standard `git`
for cloning and committing fixes. Keep these operations behind a small service
layer so they are easy to test and swap.

## Frontend

- **Language:** TypeScript (strict mode).
- **Build tool / dev server:** [Vite](https://vitejs.dev/) with a **vanilla-TS**
  template. No heavy framework — this is a small demo UI, so plain TS + Vite keeps
  the moving parts minimal and the docs excellent.
- **Runtime & package manager:** [Bun](https://bun.sh/) — installs deps, runs
  scripts, and runs tests. Fast and single-binary.

### Frontend tooling (required) — short explanations

- **Bun** — installs packages (`bun install`) and runs scripts
  (`bun run <script>`). Think of it as Node + npm + a test runner in one binary.
- **Vite** — bundles the TypeScript into a website and runs a fast dev server
  with hot reload. `vite build` also type-checks via `tsc` first.
- **[Biome](https://biomejs.dev/)** — a single Rust-based tool that both
  **formats** and **lints** TypeScript. One tool (one config, one install, one
  command) instead of two that must be wired together — lower friction.
- **TypeScript (`tsc`)** — the type checker/compiler; catches type errors before
  runtime.

### Frontend commands (run from `frontend/`)

```bash
bun install             # install deps (writes bun.lock)
bun run format          # Biome: auto-format
bun run lint            # Biome: lint
bun run build           # tsc type-check + Vite production build
bun test                # run tests
bun run dev             # Vite dev server
```

## Containerization

The whole application is **containerized with Docker**. The backend and frontend
do **not** share a container — they have different runtimes, build steps, and
scaling needs, so each gets its own image and its own `Dockerfile`:

- `backend/Dockerfile` — Python 3.14 image; installs deps with `uv` and runs the
  app under Uvicorn.
- `frontend/Dockerfile` — builds the Vite bundle with Bun and serves the static
  output.

Because there is more than one container (backend, frontend, and the Postgres
database), they are orchestrated with **Docker Compose**. A root
`docker-compose.yml` defines three services:

- `db` — Postgres, with a named volume so data survives restarts.
- `backend` — depends on `db`; reads `DATABASE_URL` pointing at the `db` service.
- `frontend` — depends on `backend`.

`docker compose up` brings up the entire stack (including the dev database) with
one command, so local development and production run the same way. Pass secrets
and config (`DATABASE_URL`, `LLM_API_KEY`, `GITHUB_TOKEN`) through Compose env /
`.env`, never baked into images.

## Hosting

Deploy the public demo to **Render** or **Fly.io** free tier (both run OCI
containers). Production uses managed Postgres via `DATABASE_URL`; keep secrets in
the platform's env config, never in the repo or image.

## Environment variables

| Variable         | Purpose                                      | Default (dev)                                             |
| ---------------- | -------------------------------------------- | --------------------------------------------------------- |
| `DATABASE_URL`   | SQLAlchemy/SQLModel Postgres connection URL  | `postgresql://paperstein:paperstein@db:5432/paperstein`   |
| `BASE_URL`       | Base URL used to build absolute links        | `http://localhost:8000`                                   |
| `LLM_API_KEY`    | API key for the LLM provider                 | — (required for analysis)                                 |
| `GITHUB_TOKEN`   | Token used to fork/clone/push repositories   | — (required for repo ops)                                 |

The dev `DATABASE_URL` default points at the `db` service defined in
`docker-compose.yml` (host `db`, port `5432`). There is no SQLite fallback — a
valid Postgres URL is required in every environment.
