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

The backend creates any missing tables on startup. It does not alter existing
tables, so after changing a model run `docker compose down -v` (or
`python -m app.seed --reset`, below).

### Example data for manual testing

With the stack running:

```bash
docker compose exec backend python -m app.seed          # add example data (safe to rerun)
docker compose exec backend python -m app.seed --reset  # drop ALL tables first, then seed
```

The seed only runs against a local database (`db` or `localhost`). It writes
rows directly, so it never starts the pipeline. There is no real auth: pick a
user by sending its reference in the `X-Auth-Reference` header.

| User (`X-Auth-Reference`) | Teams                                       |
| ------------------------- | ------------------------------------------- |
| `alice`                   | Vision Lab (leader), NLP Group (member)     |
| `bob`                     | Vision Lab (member)                         |
| `carol`                   | NLP Group (leader)                          |
| `dave`                    | none (useful for checking `403`s)           |

| Project                       | Team       | Status      | Visibility | What it shows                                  |
| ----------------------------- | ---------- | ----------- | ---------- | ---------------------------------------------- |
| Attention Is All You Need     | NLP Group  | `completed` | public     | 1 of 2 experiments reproduced; top of the feed |
| Deep Residual Learning        | Vision Lab | `completed` | public     | 2 of 2 experiments reproduced                  |
| Denoising Diffusion (DDPM)    | Vision Lab | `rejected`  | private    | rejected for lack of GPU/TPU                   |
| NeRF                          | Vision Lab | `failed`    | private    | dependency install error                       |
| BERT                          | NLP Group  | `fixing`    | private    | baselines run; agent token `dev-agent-token-bert` |
| Adam                          | NLP Group  | `submitted` | private    | no repository linked                           |

Both teams' knowledge bases are filled, so `POST /api/teams/{id}/knowledge/search`
returns ranked results. Seed ids are fixed. To print one, run
`docker compose exec backend python -c "from app.seed import seed_id; print(seed_id('project:bert'))"`
(keys look like `team:vision`, `project:attention`, `user:alice`).

```bash
curl -H 'X-Auth-Reference: alice' localhost:8000/api/feed
```
