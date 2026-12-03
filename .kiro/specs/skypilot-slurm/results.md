# Task 7: paper reproduction on Scholar (2026-12-03)

## Paper

Joulin et al., *Bag of Tricks for Efficient Text Classification* (fastText),
arXiv 1607.01759, repository `facebookresearch/fastText` (archived). Scope: Table 1,
AG News only. Chosen as the cheapest paper with code: CPU only, seconds of training.

## Setup

- Host backend (`WORKER_BACKEND=skypilot`), Postgres from Compose.
- `SKYPILOT_INFRA=slurm/scholar`, no accelerator, `PAPERSTEIN_RUN_CPUS=4`,
  `PAPERSTEIN_RUN_MEMORY_MB=8192`, `PAPERSTEIN_RUN_WALLCLOCK_SECONDS=1800`.
- SkyPilot `slurm.cluster_configs.scholar.workdir` on `$SCRATCH`, so job `HOME`, the
  uploaded workspace and logs never touch the home directory.
- Forks go to the `Paperstein` GitHub organization.

## Result

The project completed in about 10 minutes and both experiments were reported reproduced.

| AG News accuracy | Paper | Run 1 | Run 2 |
| ---------------- | ----- | ----- | ----- |
| Unigram          | 91.5  | 91.3  | 91.1  |
| Bigram           | 92.5  | 92.5  | 92.5  |

The agent's code is on
[`Paperstein/fastText`, branch `paperstein/421cc8a8-c8da-47a8-99e8-6895208e9c84`](https://github.com/Paperstein/fastText/tree/paperstein/421cc8a8-c8da-47a8-99e8-6895208e9c84):
`reproduce/run_agnews.py` downloads AG News from a working mirror (the original Google Drive
links are dead), trains both models with the paper's hyperparameters and a fixed seed, and
writes `metrics.json`.

## Caveats

- No baseline runs. Upstream has no working AG News script, so the agent submitted only
  "fixed" runs, and "reproduced" means "matches the paper's numbers".
- The agent's final branch and the report's repo URL were set by hand for this run. #91 makes
  the agent push to a per-project branch and report its URL itself.
- Earlier attempts created extra forks `Paperstein/fastText-1` to `fastText-6`. They are
  unused and can be deleted.

## Problems found and fixed

| Problem | Fix |
| ------- | --- |
| SDK usage telemetry blocked `sky.launch` forever | #89 |
| Agent's MCP config hardcoded port 8000, so a host backend's agent reported to the Compose backend | #90 |
| A new numbered fork per project; reports had no repo URL | #91 |
| Restarts left projects and runs `running` forever | #92, #93 |
