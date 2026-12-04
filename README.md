# Paperstein 🧟

Paperstein takes an academic paper and brings its code back to life. A user submits a paper.
An autonomous coding agent reads it, forks the paper's repository into a GitHub organization,
cleans the code so it installs and runs, runs the paper's experiments, and decides for each
one whether it reproduced. The result is a branch on the fork plus a report. A paper that
needs more compute than the deployment grants is rejected for resources, not failed. It was
built for **Kiroween**, Kiro's Halloween hackathon: research code is a pile of body parts, and
Paperstein stitches it into something that lives.

## How it works

- **The agent is the pipeline.** One headless Kiro CLI process (`kiro-cli chat --no-interactive
  --agent paperstein`) runs on the backend host. Its working directory is a per-project
  workspace, `workspaces/<project_id>/`. There is no agent container.
- **It reports through MCP.** The backend serves seven token-gated tools at `/mcp`
  (`write_analysis`, `set_activity`, `declare_experiment`, `submit_experiment`,
  `get_experiment_result`, `record_fix`, `write_report`). The agent never touches the database.
- **Experiments go through a `WorkerPool`.** The agent sends only a workload (setup and run
  commands). The server owns compute. `SubprocessWorkerPool` runs it as a local CPU subprocess
  (default). `SkyPilotWorkerPool` runs it as a SkyPilot job on a Slurm cluster
  (`WORKER_BACKEND=skypilot`). A single queue runs one experiment at a time.
- **Forks are tidy.** One fork per upstream repository in a GitHub organization
  (`PAPERSTEIN_GITHUB_ORG`), one branch per project (`paperstein/<project_id>`). The original is
  never touched and `main` is never pushed.
- **The verdict is the agent's.** `write_report` moves the project to `completed` (with the
  experiments that did and did not reproduce) or `rejected` (not enough compute). A project the
  agent leaves unfinished, or one that outlives a backend restart, becomes `failed`.

Project status: `submitted → running → completed | failed | rejected`.

```text
 Browser (Vite + TS) ──/api, JWT──►  FastAPI backend (host or Compose)  ◄──── Postgres + pgvector
                                      │        ▲
                       spawns         │        │ MCP tool calls (/mcp, per-project token)
                       subprocess     ▼        │
                              kiro-cli agent "paperstein"
                              cwd = workspaces/<project_id>/
                                      │  gh + git                 submit_experiment
                                      ▼                                  │
                      GitHub org: fork per repo,                         ▼
                      branch per project                    ExperimentQueue (one run at a time)
                                                                         │
                                                                    WorkerPool
                                                          ┌──────────────┴──────────────┐
                                                local CPU subprocess          SkyPilot ──► Slurm cluster
```

The full requirements, design, and task list are in `.kiro/specs/backend-systems-design/`.

## Result: fastText on Slurm

The agent reproduced Table 1 (AG News) of *Bag of Tricks for Efficient Text Classification*
(Joulin et al., arXiv 1607.01759) from `facebookresearch/fastText`, running experiments on the
Purdue Scholar Slurm cluster through SkyPilot. The agent recorded all three columns itself.
Accuracy, in percent:

| AG News accuracy | Paper | Baseline (fastText default, lr 0.1) | Fixed (paper's settings, lr 0.25) |
| ---------------- | ----- | ----------------------------------- | --------------------------------- |
| Unigram          | 91.5  | 91.7                                | 91.5                              |
| Bigram           | 92.5  | 92.4                                | 92.4                              |

Upstream's dataset links are dead and it has no single AG News entry point, so the agent added
`reproduce_agnews.sh` (build, download from a working mirror, preprocess, train, write
metrics) on
[`Paperstein/fastText`, branch `paperstein/bd33194f-…`](https://github.com/Paperstein/fastText/tree/paperstein/bd33194f-8c11-415f-a47a-bb41d2dd4e8a).
Setup, two earlier runs, caveats, and the problems found along the way are in
`.kiro/specs/skypilot-slurm/results.md`.

## How Kiro was used

- **Specs.** `.kiro/specs/` holds two specs written before the code: `backend-systems-design`
  (requirements in EARS form, design, tasks, and eight property-based test targets) and
  `skypilot-slurm` (the Slurm integration and the verified paper run). Each task became one PR.
- **Steering.** Six files in `.kiro/steering/` (`product`, `structure`, `tech`,
  `python-standards`, `typescript-standards`, `workflow`) set the stack, layout, standards, and
  the one-concern-per-PR, green-CI-only merge workflow.
- **Hook.** `.kiro/hooks/block-gh-admin-merge.json` blocks any shell command containing
  `--admin`, which stops `--admin` merges.
- **Custom agent and MCP server.** `.kiro/agents/paperstein.json` defines the agent that is the
  product's engine: its prompt, tool allow-list, and shell command rules. The backend's MCP
  server (`backend/app/mcp_server.py`) is how that agent reports back.
- **Sub-agents.** Independent changes were built as parallel PRs, each in its own git worktree
  and branch, by sub-agents.
- **Kiro CLI headless as the engine.** Kiro is not only the development tool. The running product
  launches the Kiro CLI in headless mode (`KIRO_API_KEY`) for every project.

## Try it

**Browse the app (no credentials).** This starts the stack with example data and the default
local CPU worker.

```bash
cp .env.example .env        # set JWT_SECRET (e.g. `openssl rand -hex 32`); other keys can stay empty
docker compose up --build
docker compose exec backend python -m app.seed
```

Open http://localhost:8080 and log in as `alice` with password `paperstein`. The seed includes
completed, rejected, failed, and in-progress projects, a feed, and knowledge bases. The seeded
projects are invented examples, labelled "(example data)": their fixes and metrics are made up,
and they link only to the real upstream repositories. To see the
real pipeline code run over the local worker without Kiro, run
`cd backend && uv run pytest tests/test_e2e_cpu_pipeline.py --no-cov` (needs Postgres, see CI).

**Run the real agent.** This needs `kiro-cli`, `git`, `gh`, a `KIRO_API_KEY`, and a
`GITHUB_TOKEN` scoped to your fork organization. Run the backend on the host with only the
database in Compose (see [Running the real agent](#running-the-real-agent)), create an account
with `python -m app.create_user` (see [Judging access](#judging-access)), log in, create a
team, and submit a paper. Watch the project page for activity, or
`tail -f transcripts/<project_id>.md`. A small CPU paper such as fastText takes about ten
minutes. For Slurm, see [Running experiments on a Slurm cluster](#running-experiments-on-a-slurm-cluster-skypilot).

## Deploy, video, and submission

- **Deploy:** `deploy/DEPLOY.md` covers Render (`render.yaml` blueprint, free tier) and Fly.io
  (`deploy/fly/`). Both run browse mode over a copy of the local database;
  `deploy/sanitize.sql` disables the seeded users first. The hosted site has no `kiro-cli`, so
  it is for browsing results: submitting a paper there fails with an error.
- **Demo video:** `video/` is a [Revideo](https://re.video) project. `npm run results`,
  `npm run screenshots`, `npm run narration`, and `npm run render` pull live numbers and
  screenshots from a running Paperstein, generate a voice-over, and write
  `video/out/paperstein-final.mp4`. See `video/README.md`.
- **Submission text:** `docs/kiroween-submission.md`.

## Judging access

Self-service sign-up is off by default: `POST /api/users` returns 403 and the sign-up page only
shows a notice. Set `PAPERSTEIN_SIGNUP_ENABLED=true` (also accepts `1`/`yes`) to turn the API
back on; the local Compose stack sets it for you, a public deployment should not. The example
users from `app.seed` exist only in local databases, since the seed refuses non-local hosts.

New submissions are on by default. A host that cannot run the Kiro agent (the free-tier hosted demo)
sets `PAPERSTEIN_SUBMISSIONS_ENABLED=false` (`render.yaml` and `deploy/fly/backend.fly.toml` do):
`POST /api/teams/{id}/projects` then returns 503 before creating anything, `GET /api/config` reports
the state, and the UI shows a notice on every page. Accepts `1/true/yes` or `0/false/no`; any other
value stops the backend at startup. Compose leaves it unset.

The operator creates the judge account, optionally adding it to an existing team as a member:

```bash
cd backend && python -m app.create_user --username judge --name "Kiroween judge" --team-id <team>
```

The command works against whatever `DATABASE_URL` points at. It prints the username and password
once to stdout. Set `PAPERSTEIN_NEW_USER_PASSWORD` to choose the password, otherwise a random one
is generated. It refuses an existing username or a missing team.

## Known limitations

- **Private projects have public code.** The agent pushes its fixes to a fork in the `Paperstein`
  GitHub organization, and a fork of a public repository is always public on GitHub. A project
  marked private in Paperstein hides its page from people outside the team, but its
  `paperstein/<project id>` branch on GitHub can be read by anyone.
- **Future work: private repositories.** For a private project, the agent would push to a private
  copy in the organization instead of a fork, and Paperstein would invite the project's team members
  by GitHub username so they can read it.

## Stack

- **Backend:** Python 3.14, FastAPI, SQLModel, Postgres with pgvector (served via Uvicorn).
- **Frontend:** TypeScript, Vite, Bun.
- **Infra:** Docker + Docker Compose (separate backend/frontend containers plus a
  Postgres `db` service).

See `.kiro/steering/` for the full project context, standards, and workflow.

## Running locally with Docker

```bash
cp .env.example .env        # then fill in JWT_SECRET, and KIRO_API_KEY / GITHUB_TOKEN for the real agent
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

Run only one backend per database. On startup the backend fails every queued or running
experiment run and every launched, running project, so starting a second one (for example the
Compose `backend` next to a host backend) fails the first one's work.

Watch a run live with `tail -f transcripts/<project_id>.md` (the project page also shows the
current activity and the transcript path). Optional settings, all in `.env.example`:
`PAPERSTEIN_WORKSPACE_DIR`, `PAPERSTEIN_AGENT_DEF`, `PAPERSTEIN_TRANSCRIPT_DIR`,
`PAPERSTEIN_MCP_ENDPOINT`, `PAPERSTEIN_AGENT_BUDGET_SECONDS` (end-to-end agent budget,
default 3600), and `PAPERSTEIN_PARALLEL_RUNS` (experiments at once, default 1; values above 1
need `WORKER_BACKEND=skypilot` and the backend refuses to start otherwise).

To run a list of papers through a live backend (the test bed used to harden the
pipeline), edit `scripts/papers.json` and run
`backend/.venv/bin/python scripts/batch_papers.py --concurrency 2`. It skips papers that
already completed, makes finished projects public, and `touch scripts/PAUSE` holds new
submissions. The script defaults to `--api http://localhost:8001` (a backend run on the host);
for the Compose stack pass `--api http://localhost:8000`. It logs in as the seeded `alice`
(`PAPERSTEIN_USER` / `PAPERSTEIN_PASSWORD`), which exists only in local data.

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
rows directly, so it never starts the pipeline. Log in as a seeded user with
`POST /api/sessions` (or the login page): the password for every seeded user is `paperstein`.

| User (username)           | Teams                                       |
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
TOKEN=$(curl -s -X POST localhost:8000/api/sessions -H 'Content-Type: application/json' \
  -d '{"username":"alice","password":"paperstein"}' | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')
curl -H "Authorization: Bearer $TOKEN" localhost:8000/api/feed
```
