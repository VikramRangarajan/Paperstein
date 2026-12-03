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

### Running the real agent

The real agent needs `kiro-cli`, `git`, `gh`, and the repo's `.kiro/agents/paperstein.json`.
The Compose backend image has none of them, so run the **backend on the host** and only the
database in Compose:

```bash
docker compose up -d db
cd backend && DATABASE_URL=postgresql://paperstein:paperstein@localhost:5432/paperstein \
  JWT_SECRET=<32+ bytes> KIRO_API_KEY=... GITHUB_TOKEN=... \
  uv run uvicorn app.main:app --port 8000
cd frontend && bun run dev          # in another terminal
```

`GITHUB_TOKEN` is a token scoped to the GitHub organization the agent forks into (`PAPERSTEIN_GITHUB_ORG`, default `Paperstein`): the agent forks and pushes there with it.
Each project gets its own workspace at `workspaces/<project_id>/` (under the backend's
working directory by default). The orchestrator creates it, copies the agent definition into
`.kiro/agents/` there, and runs `kiro-cli` with it as the working directory. The agent clones
the repository into a subdirectory, and experiments run from the workspace root.

Watch a run live with `tail -f transcripts/<project_id>.md` (the project page also shows the
current activity and the transcript path). Optional settings, all in `.env.example`:
`PAPERSTEIN_WORKSPACE_DIR`, `PAPERSTEIN_AGENT_DEF`, `PAPERSTEIN_TRANSCRIPT_DIR`,
`PAPERSTEIN_MCP_ENDPOINT`.

### Running experiments on a Slurm cluster (SkyPilot)

Experiments can run on a Slurm cluster through SkyPilot instead of as local subprocesses.

1. One-time setup: `sky check slurm`. SkyPilot reads `~/.slurm/config` and uses SSH to reach the
   login node. Use SSH keys: interactive prompts (e.g. Purdue BoilerKey) break non-interactive SSH.
2. Set these for the backend:
   - `WORKER_BACKEND=skypilot`
   - `SKYPILOT_INFRA=slurm/scholar`
   - `SKYPILOT_ACCELERATOR` (optional, e.g. `V100:1`; Scholar has V100, A30, A40; unset for CPU).
     On Scholar, V100 jobs schedule reliably; A30 requests can sit in the queue.
   - `SKYPILOT_CLUSTER_NAME` (a prefix; each run gets `<prefix>-<run id>` and is torn down after)
3. Keep SkyPilot's files on scratch when the cluster home directory is small (it is on
   Scholar). In `~/.sky/config.yaml` on the backend host, then `sky api stop && sky api start`:

   ```yaml
   slurm:
     cluster_configs:
       scholar:
         workdir: /scratch/scholar/<user>/skypilot
   ```

   SkyPilot puts each cluster's directory under this path, and the job runs with `HOME` set to
   it, so the uploaded workspace, uv, Python installs, package caches and logs all land on
   scratch. The cluster directory is deleted when the run is torn down.
4. Run the backend on the host, as above. The SkyPilot API server and your cluster credentials
   live there, not in the Compose image.

Each job bootstraps `uv`, runs the experiment's setup and run commands, and prints the metrics
file between sentinel lines in the job log, which the backend reads back. A run that hits the
wall clock counts as a resource rejection. A CPU run takes about 2-3 minutes end to end on
Scholar, mostly provisioning.

Live smoke test (opt-in; launches real jobs, excluded from `uv run pytest` and CI):

```bash
cd backend && PAPERSTEIN_LIVE_INFRA=slurm/scholar [PAPERSTEIN_LIVE_ACCELERATOR=V100:1] \
  uv run pytest -m live --no-cov tests/live/test_skypilot_live.py
```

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
