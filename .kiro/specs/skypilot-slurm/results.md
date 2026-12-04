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

## Confirmation run (after #91)

A second project (`e66f2762-d8ca-4ac0-8cea-2bea87671c86`) ran the same paper on the same
setup to check the fork and reporting fixes. It completed with both experiments reproduced.
Its "baseline" runs followed upstream's own recipe from `classification-results.sh` (the same
preprocessing and training command), with only the dead Google Drive download replaced by a
working mirror; its "fixed" runs used the agent's `scripts/agnews_table1.sh`.

| AG News accuracy | Paper | Baseline (upstream recipe) | Fixed (agent's script) |
| ---------------- | ----- | -------------------------- | ---------------------- |
| Unigram          | 91.5  | 91.2                       | 91.4                   |
| Bigram           | 92.5  | 92.2                       | 92.3                   |

The agent reused the existing `Paperstein/fastText` fork, left `main` untouched, pushed
[branch `paperstein/e66f2762-d8ca-4ac0-8cea-2bea87671c86`](https://github.com/Paperstein/fastText/tree/paperstein/e66f2762-d8ca-4ac0-8cea-2bea87671c86),
and reported that URL in `write_report` itself.

## Third run: paper numbers recorded by the agent (after #95)

A third project (`bd33194f-8c11-415f-a47a-bb41d2dd4e8a`) ran after the agent could record the
paper's own numbers (`paper_metrics`, #95) and the paper's title. It completed with both
experiments reproduced, and the agent filled in all three columns itself. Both variants run
the agent's `reproduce_agnews.sh`; the "baseline" keeps fastText's default learning rate (0.1)
and the "fixed" run uses the paper's settings (learning rate 0.25, dim 10, 5 epochs, bigrams
hashed into 10M buckets, seed 1).

| AG News accuracy | Paper | Baseline (fastText default, lr 0.1) | Fixed (paper's settings, lr 0.25) |
| ---------------- | ----- | ----------------------------------- | --------------------------------- |
| Unigram          | 91.5  | 91.7                                | 91.5                              |
| Bigram           | 92.5  | 92.4                                | 92.4                              |

Code:
[branch `paperstein/bd33194f-8c11-415f-a47a-bb41d2dd4e8a`](https://github.com/Paperstein/fastText/tree/paperstein/bd33194f-8c11-415f-a47a-bb41d2dd4e8a)
(`reproduce_agnews.sh`, `REPRODUCE.md`). This is the public project on the demo feed.

## Caveats

- No baseline runs in the first project. Upstream has no working AG News script, so the agent
  submitted only "fixed" runs, and "reproduced" means "matches the paper's numbers". The
  later runs include baselines, but what "baseline" means differs per run (see each table).
- The agent judges "reproduced"; every number in the tables above is within 0.4 points of the
  paper.
- The first project's branch and report repo URL were set by hand. #91 makes the agent push to
  a per-project branch and report its URL itself, which the confirmation run verified.
- Earlier attempts created extra forks `Paperstein/fastText-1` to `fastText-6`. They have
  been deleted.

## Problems found and fixed

| Problem | Fix |
| ------- | --- |
| SDK usage telemetry blocked `sky.launch` forever | #89 |
| Agent's MCP config hardcoded port 8000, so a host backend's agent reported to the Compose backend | #90 |
| A new numbered fork per project; reports had no repo URL | #91 |
| Restarts left projects and runs `running` forever | #92, #93 |
