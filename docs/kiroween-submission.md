# Kiroween submission kit

Copy-paste material for the submission form, plus the checklist for the last steps.
Numbers marked with `<!-- update -->` should be refreshed right before submitting.

## Category

Frankenstein: Paperstein stitches dead research code (broken links, missing dependencies,
no entry point) into a repository that installs, runs, and reproduces the paper.

## Elevator pitch (one line)

Submit a paper; a headless Kiro agent forks its repo, fixes the code, runs the experiments
on a Slurm cluster, and tells you which results actually reproduce.

## What it does

A user submits an academic paper and its GitHub repository. Paperstein launches a Kiro CLI
agent in headless mode for that project. The agent:

1. reads the paper and records an analysis (method, data, compute, the experiments it reports);
2. forks the repository into the `Paperstein` GitHub organization, on a per-project branch,
   so the original is never touched;
3. fixes the code: dependencies, entry points, dead data links, documentation, seeds;
4. declares each experiment with the paper's own numbers, then submits a "baseline" run of the
   original code and a "fixed" run of its cleaned code to a worker pool (local CPU or a Slurm
   cluster through SkyPilot);
5. writes a verdict per experiment: reproduced, not reproduced, or rejected for compute.

The web app shows each project's live activity, the fixes, a Paper / Baseline / Fixed metrics
table, and a team knowledge base (a graph of papers, authors, and keywords with semantic
search). Example: fastText on AG News, paper 91.5 / 92.5, Paperstein's fixed run 91.5 / 92.4.

## How we built it (and how Kiro was used)

- **Specs first.** `.kiro/specs/backend-systems-design` holds requirements in EARS form, a
  design, and a task list with eight property-based test targets. `.kiro/specs/skypilot-slurm`
  covers the cluster integration. Each task became one pull request.
- **Steering.** Six files in `.kiro/steering/` fix the stack (FastAPI, SQLModel, Postgres,
  Vite + TypeScript, Bun), the layout, Python and TypeScript standards, and the workflow:
  one concern per PR, squash merge, merge only on green CI (100% line coverage on the frontend gate, 100% on the backend).
- **Hooks.** `.kiro/hooks/block-gh-admin-merge.json` is a PreToolUse hook that refuses any
  shell command containing `--admin`, which blocks `--admin` merges.
- **Custom agent + MCP.** `.kiro/agents/paperstein.json` is the product's engine. The backend
  serves seven token-gated MCP tools (`write_analysis`, `set_activity`, `declare_experiment`,
  `submit_experiment`, `get_experiment_result`, `record_fix`, `write_report`). The agent
  reports only through them and never touches the database.
- **Sub-agents and parallel worktrees.** Independent changes were built in parallel, each in
  its own git worktree and branch.
- **Long autonomous sessions.** Overnight runs worked through a written plan, one PR per item,
  merging only on green CI, and ran papers through the pipeline as a test bed, fixing the
  pipeline when a paper exposed a bug (for example, SkyPilot's rsync dropped
  `requirements.txt` from repos whose `.gitignore` re-includes it with `!`).

## What Kiro changed for us

- Specs kept a large backend (auth, teams, projects, knowledge base, pipeline, MCP) coherent
  across 120+ small PRs. <!-- update -->
- Steering made every PR follow the same conventions without restating them.
- The hook turned a policy ("never merge with `--admin`") into something enforced.
- Running Kiro headless as the product's agent meant the same tool that wrote the code also
  does the work for users.

## Challenges

- Research repos fail in many ways: dead Google Drive links, Python 2/TF1 code, missing files.
  The agent needs a debug channel (`get_experiment_result` returns the log path and tail).
- Remote clusters add minutes of provisioning per run, so the agent budget had to grow and
  experiments share a single queue.
- Deciding "reproduced" honestly: the agent records the paper's numbers next to its own.

## Built with

Kiro (IDE and CLI), Python 3.14, FastAPI, SQLModel, Postgres + pgvector, TypeScript, Vite,
Bun, Biome, Docker Compose, SkyPilot, Slurm, GitHub CLI, MCP, Revideo.

## Links

- Code: https://github.com/VikramRangarajan/Paperstein
- Forks made by the agent: https://github.com/Paperstein
- Demo: `https://<prefix>.fly.dev` (see `deploy/DEPLOY.md`) <!-- update -->
- Video: render with `cd video && npm install && npm run render` (see `video/README.md`)

## Final checklist

1. `cd video && npm run render`; watch `video/out/paperstein-final.mp4`. Optional: record your
   own voice per line of `video/src/script.ts` into `video/public/audio/<id>.wav`.
2. Update the PR and paper counts in `video/src/stats.json` and this file.
3. Deploy with `deploy/DEPLOY.md`, create the judge account, put its credentials in the form.
4. Upload the video (YouTube, unlisted is fine) and paste the links above.
