# Paperstein 🧟

Paperstein is a hackathon project built for **Kiroween** — Kiro's Halloween
hackathon. Hand it an academic paper (think ML/AI papers with an attached code
repo) and Paperstein analyzes the paper with an LLM, forks the paper's
repository so the original is never touched, and fixes it up into something a
person can actually install, read, and run.

Research code is notoriously rough — a pile of body parts haphazardly stitched
together. Paperstein is the doctor that stitches the monster back into something
that lives.

## Stack

- **Backend:** Python 3.14, FastAPI, SQLModel, Postgres (served via Uvicorn).
- **Frontend:** TypeScript, Vite, Bun.
- **Infra:** Docker + Docker Compose (separate backend/frontend containers plus a
  Postgres `db` service).

See `.kiro/steering/` for the full project context, standards, and workflow.

## Running locally with Docker

```bash
cp .env.example .env        # then fill in LLM_API_KEY, KIRO_API_KEY, GITHUB_TOKEN
docker compose up --build
```

| Service    | URL                               | Notes                                  |
| ---------- | --------------------------------- | -------------------------------------- |
| `frontend` | http://localhost:8080             | nginx; proxies `/api/*` to the backend |
| `backend`  | http://localhost:8000/docs        | FastAPI OpenAPI docs                   |
| `db`       | `postgresql://localhost:5432`     | Postgres 17 + pgvector, named volume   |

Postgres data lives in the `db-data` volume. Scripts in `db/init/` run only when
that volume is first created; run `docker compose down -v` to reset the database.
