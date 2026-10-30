---
inclusion: always
---

# Workflow: CI/CD & repo hygiene

## Branches & PRs (one concern at a time)

- Work in **small, single-purpose branches**. One concern per branch, one concern
  per PR. Do not bundle unrelated changes.
- Branch names: `feat/...`, `fix/...`, `chore/...`, `docs/...`, `refactor/...`.
- Open a PR per branch with a **clear description**: what changed, why, and how it
  was verified. Link the relevant task/issue.
- PRs are **created, reviewed, and merged one at a time** — finish and merge the
  current PR before starting the next. This keeps the history linear and reviews
  focused.

## Commits

- Use **Conventional Commits**: `type: summary` where type is one of
  `feat`, `fix`, `chore`, `docs`, `refactor`, `test`, `ci`.
- Keep the summary imperative and under ~72 chars. Add a body when the change
  needs context.

## Merge & auto-merge policy

- Merge strategy: **squash merge** to keep a clean, one-commit-per-PR history.
- **Only merge after required CI checks pass.** Never merge on red CI, and never
  merge with unresolved review comments.
- Auto-merge is allowed **only** gated on green CI, e.g.:
  ```bash
  gh pr merge --auto --squash
  ```
  with branch protection requiring the CI checks, **or** by polling CI status and
  merging only once it reports success. If no automated gate is available, do not
  auto-merge — wait for green and merge manually.
- Delete the branch after merge.

## CI/CD standards (GitHub Actions)

CI lives in `.github/workflows/ci.yml` and runs on **every pull request** (and on
pushes to `main`). Standards:

- **Run lint + typecheck + tests (with 100% coverage) on every PR.** A PR cannot
  merge until these are green (enforce via branch protection / required checks).
  Tests enforce **100% coverage** on both sides, so a coverage gap fails CI.
- **Separate jobs for backend and frontend** so failures are isolated and the two
  can run in parallel.
- **Backend job:** set up uv, install **Python 3.14** (`uv python install 3.14`),
  `uv sync`, then `uv run ruff format --check .`, `uv run ruff check .`,
  `uv run pyrefly check`, `uv run pytest` (pytest-cov gates at
  `--cov-fail-under=100`). Tests need Postgres (there is no SQLite fallback), so
  run a **Postgres service container** in the job and point `DATABASE_URL` at it.
- **Frontend job:** set up Bun, `bun install`, then `bun run lint`,
  `bun run build` (includes typecheck), `bun test --coverage` (fails under 100%).
- **Cache dependencies** (uv cache and Bun's cache / lockfile-keyed) to keep runs
  fast.
- **Block merge on red** — required status checks must pass.
- Keep workflows minimal and correct; do not add deploy steps until there is a
  deploy target.

## Repo hygiene

- Keep `.gitignore` current for both stacks (Python: venv/`.venv`,
  `__pycache__`; Node/TS: `node_modules`, `dist`) and for Docker (`.env`). Postgres
  data lives in a Docker volume, not in the repo. **Commit** lock files
  (`uv.lock`, `bun.lock`) for reproducible installs.
- Never commit secrets or real `DATABASE_URL`, `LLM_API_KEY`, or `GITHUB_TOKEN`
  values. Use `.env` locally (ignored) and platform env config in production.
- No unrelated formatting churn in feature PRs; run the formatters so diffs stay
  minimal and intentional.
