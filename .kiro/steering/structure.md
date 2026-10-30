---
inclusion: always
---

# Project structure

Paperstein is a small monorepo with a clear split between the Python backend
and the TypeScript frontend. Each side owns its own tooling and config.

```
Paperstein/
├── .github/
│   └── workflows/
│       └── ci.yml              # CI: lint + typecheck + test for both sides
├── .kiro/
│   └── steering/               # Kiro IDE persistent project context (this dir)
│       ├── product.md
│       ├── structure.md
│       ├── tech.md
│       ├── python-standards.md
│       ├── typescript-standards.md
│       └── workflow.md
├── backend/                    # Python + FastAPI service (Python 3.14)
│   ├── app/                    # application package
│   │   ├── __init__.py
│   │   ├── main.py             # FastAPI app factory + route registration
│   │   ├── models.py           # SQLModel models
│   │   ├── db.py               # engine/session setup, DATABASE_URL handling
│   │   ├── llm.py              # typed LLM client for paper/repo analysis
│   │   ├── repo.py             # fork/clone/fix repository service layer
│   │   └── routes/             # route modules grouped by concern
│   ├── tests/                  # pytest tests (httpx2 against the app)
│   ├── .python-version         # pins Python 3.14
│   ├── Dockerfile              # backend image (Python 3.14 + uv + Uvicorn)
│   ├── pyproject.toml          # deps + ruff + pyrefly + pytest config
│   └── uv.lock                 # locked dependency graph (committed)
├── frontend/                   # TypeScript + Vite UI
│   ├── src/                    # app source (TS)
│   ├── index.html              # Vite entry
│   ├── Dockerfile              # frontend image (Bun build + static serve)
│   ├── package.json            # scripts + deps (Bun)
│   ├── bun.lock                # locked dependency graph (committed)
│   ├── biome.json              # formatter + linter config
│   ├── tsconfig.json           # TypeScript compiler config
│   └── vite.config.ts          # Vite build config
├── docker-compose.yml          # orchestrates db + backend + frontend
├── .dockerignore
├── .env.example                # documents required env vars (no secrets)
├── .gitignore
└── README.md
```

## Conventions

- **Backend lives entirely under `backend/`** and is a self-contained uv project
  pinned to **Python 3.14**. Run all backend commands from inside `backend/`.
- **Frontend lives entirely under `frontend/`** and is a self-contained Bun
  project. Run all frontend commands from inside `frontend/`.
- The two sides communicate only over an HTTP API. The frontend calls `/api/*`;
  it does not import Python, and the backend does not import TypeScript.
- Keep modules small and single-purpose. Group backend routes by concern under
  `app/routes/` rather than one giant `main.py`. Keep LLM and repository
  operations in dedicated service modules (`app/llm.py`, `app/repo.py`).
- Lock files (`uv.lock`, `bun.lock`) are committed so CI and teammates get
  reproducible installs.
- **Each side ships its own container.** The backend and frontend are separate
  images with their own `Dockerfile`; they are never combined into one container.
  The root `docker-compose.yml` wires together three services — `db` (Postgres),
  `backend`, and `frontend` — so `docker compose up` runs the whole stack,
  including the development database. Postgres is the only database in every
  environment; there is no SQLite.

Directories such as `backend/app/` and `frontend/src/` are the **intended**
layout; they are created when application features are implemented, not as part
of the initial scaffold.
