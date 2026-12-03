# SkyPilot + Slurm (Scholar) integration

Goal: run Paperstein experiment runs on the Purdue **Scholar** Slurm cluster
through SkyPilot, then reproduce a real paper end to end and inspect the result.

`SkyPilotWorkerPool` (`backend/app/pipeline/skypilot_worker.py`, PR #78) already
exists and is selected with `WORKER_BACKEND=skypilot`. It has only been tested
against a fake `SkyClient`. This spec lists what is needed to make it work on a
real cluster.

## Verified facts (2026-11, from the dev machine)

- `sky` CLI 0.14.2 is installed. `sky check slurm` enables `scholar` and `gilbreth`.
- `ssh scholar` works non-interactively. `sbatch` and `sinfo` exist on the login node.
- `sky launch -c <name> --infra slurm/scholar --cpus 1 --memory 2 '<cmd>'` ran a job
  on `scholar-a000` and reported SUCCEEDED. `sky down` removed it.
- The compute node's default `python3` is 3.9.25. The backend targets 3.14.
- `backend/uv.lock` pins `skypilot` 0.10.3. The SDK is a client of the local SkyPilot
  API server, so the SDK version must match the CLI/server (0.14.x).

## Gaps and requirements

R1. **SDK version.** `skypilot` in `backend/pyproject.toml` is `>=0.14.2` and the lock
    resolves 0.14.x. Slurm support does not exist in 0.10.

R2. **Target selection.** `SkyPilotConfig` gains `infra` (env `SKYPILOT_INFRA`, e.g.
    `slurm/scholar`) and optional `partition`/account passthrough if SkyPilot supports
    it. `_to_sky_task` passes `infra=` to `sky.Resources`. The default
    `SKYPILOT_ACCELERATOR` becomes empty (CPU) so a GPU is opt-in. Accelerator naming
    must be checked against `sky show-gpus --infra slurm/scholar`.

R3. **Time limit.** `TaskSpec.timeout_seconds` is enforced on the cluster (Slurm time
    limit, or `timeout` around the run line). A job that hits it classifies as a
    resource rejection (`cap_exceeded=True`), as the existing state mapping intends.

R4. **Remote environment with uv.** The task bootstraps uv on the node
    (`curl -LsSf https://astral.sh/uv/install.sh | sh`, no root) and agent `setup`/`run`
    lines run with it available on `PATH`. Python 3.14 and per-run venvs come from
    `uv python install` / `uv venv`, not from the node's system Python.

R5. **Code upload.** The local repo directory reaches the node. Use SkyPilot `workdir`
    (not `file_mounts` of a directory over a path that is also written to) and run from it.

R6. **Metrics return path.** `sky.download_logs` returns logs, not arbitrary files. The
    run script prints the metrics file between sentinel lines (for example
    `PAPERSTEIN_METRICS_BEGIN` / `PAPERSTEIN_METRICS_END`). The pool parses them from the
    downloaded log and writes `metrics.json` locally, then reuses `read_metrics`. A missing
    or malformed block is an ordinary failure.

R7. **Lifecycle.** Each run launches on a unique cluster name (`paperstein-<run id>`) or
    reuses a named cluster, and always tears down in a `finally` (`sky.down`). A cancelled
    or timed-out run also cancels its job. No stray Slurm jobs remain (`squeue -u $USER`).

R8. **Agent prompt.** `agent_prompt.py` stops saying no GPU exists. It states the actual
    envelope (CPU or GPU, wall-clock) and that `setup`/`run` execute on a Linux Slurm node
    with uv and no root.

R9. **Live smoke test.** An opt-in pytest marker `live` (excluded by default and in CI) and a
    short script run a toy `RunSpec` through `SkyPilotWorkerPool` against Scholar and assert
    parsed metrics. CI coverage stays at 100% for the non-live code.

R10. **Docs.** README section: one-time `sky check`, SSH/BoilerKey notes, env vars,
     how to run the live smoke test.

R11. **Paper reproduction run.** With `WORKER_BACKEND=skypilot`, submit one real paper
     through the UI/API and record what the agent reproduced, in `docs/` or the PR body.
     Needs `KIRO_API_KEY` and `GITHUB_TOKEN` supplied by the user (not present in the
     dev shell).

## Constraints

- Follow `.kiro/steering/workflow.md`: one concern per branch/PR, Conventional Commits,
  squash merge only on green CI, 100% coverage, ruff + pyrefly clean.
- Never commit secrets. No SSH keys or cluster credentials in the repo.
- The working tree has an unrelated uncommitted change to `.kiro/agents/paperstein.json`
  and an untracked `.bak`. Do not stage or commit them. Stage files by explicit path.
