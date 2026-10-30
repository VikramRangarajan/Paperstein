---
inclusion: fileMatch
fileMatchPattern: 'backend/**/*.py'
---

# Python standards

Applies to all Python under `backend/`. Run every command from inside `backend/`.

## Tooling (non-negotiable)

- **uv** for all dependency and environment work. Never call `pip`, `poetry`, or
  `python -m venv` directly. Add deps with `uv add` / `uv add --dev` so
  `pyproject.toml` and `uv.lock` stay in sync, and commit the updated `uv.lock`.
  The project targets **Python 3.14** — keep `requires-python = ">=3.14"` in
  `pyproject.toml` and a matching `.python-version`.
- **ruff** for both linting and formatting. Do not add Black, isort, Flake8, or
  autopep8 — ruff covers all of it.
- **pyrefly** for type checking. Code must pass `uv run pyrefly check` clean.
- **pytest** + **httpx2** (Pydantic's maintained fork of httpx) for tests, with
  **pytest-cov** for coverage. Add it via `uv add --dev pytest-cov`.

## Required local checks before committing

```bash
uv run ruff format .
uv run ruff check .
uv run pyrefly check
uv run pytest            # runs with coverage (fails under 100%)
```

All four must pass. CI runs the same checks.

## Style

- Target Python **3.14**. Use modern syntax: `X | None` over `Optional[X]`,
  built-in generics (`list[str]`, `dict[str, int]`).
- **Prefer `Literal` type aliases over enums for fixed value sets.** Use
  `type ProjectStatus = Literal["submitted", "analyzing", "completed"]` rather
  than subclassing `Enum`. It is simpler, needs no imports, and pyrefly narrows
  `Literal` unions precisely (exhaustiveness checking, no `.value` access). If a
  runtime enum is genuinely required (iteration over members, attached
  behavior), use `enum.StrEnum` — never `class X(str, Enum)`.
- **Type-annotate everything**: all function signatures (params + return) and
  module-level constants. pyrefly is strict; untyped code will fail.
- Line length **100** (configured in ruff). Let `ruff format` decide formatting;
  do not hand-format.
- Use `snake_case` for functions/variables, `PascalCase` for classes (and
  SQLModel models), `UPPER_SNAKE_CASE` for constants.
- Prefer small, pure functions. Keep side effects (DB writes, env reads, network
  calls, subprocess/`git` invocations) at the edges.

## FastAPI / SQLModel conventions

- Define SQLModel models in `app/models.py`; give table models `table=True`.
- Centralize the engine/session and `DATABASE_URL` handling in `app/db.py`.
  Read `DATABASE_URL` from the environment and require a Postgres URL — there is
  **no SQLite fallback**. Fail fast if `DATABASE_URL` is missing or not a
  Postgres connection string.
- Use FastAPI dependency injection (`Depends`) for DB sessions; do not create
  global sessions.
- Use explicit Pydantic/SQLModel request and response models — do not return raw
  ORM rows or untyped dicts from endpoints.
- **Validate domain values with Pydantic's semantic types, not bare `str`.**
  When a field has a well-defined format, type it so Pydantic validates it at
  the edge and FastAPI returns a clean `422` automatically — never hand-roll the
  check in the handler, and never persist or act on an unvalidated value. Use:
  - `HttpUrl` / `AnyUrl` for URLs (rejects malformed input and unsafe schemes
    such as `javascript:`) — e.g. repository URLs,
  - `EmailStr` for email addresses (needs the `email-validator` extra),
  - `PositiveInt`, `conint(...)`, `constr(...)` and friends for bounded numbers
    and constrained strings,
  - and the other `pydantic` / `pydantic_extra_types` types for their respective
    domains.
  These types validate on input but are not always plain strings: e.g. in
  Pydantic v2 `HttpUrl` is a URL object, so convert with `str(value)` before
  storing it in a `str` column. Keep DB columns a storable type (`str`, `int`)
  and apply the semantic type on the request/response model.
- Group routes by concern under `app/routes/` and include them via
  `app.include_router(...)` in `app/main.py`.
- Raise `HTTPException` with the correct status code for errors.

## LLM & repository operations

- Keep LLM calls behind a small, typed client interface in its own module; do
  not scatter provider SDK calls across the codebase. Read keys/model names from
  the environment.
- Keep `git`/host-CLI operations (fork, clone, commit) behind a service layer so
  they can be mocked in tests. Never shell out with unsanitized, user-provided
  strings — build commands from validated values.

## Tests

- Put tests under `backend/tests/`, named `test_*.py`.
- Use httpx2's ASGI transport (or FastAPI's `TestClient`) to call the app
  in-process; no live server needed.
- Run tests against an **isolated, ephemeral Postgres** (a dedicated test
  database or a throwaway Postgres container, e.g. via Docker Compose or
  Testcontainers) so they exercise the same engine as dev/prod but never touch
  real data. Do **not** use SQLite in tests — the app targets Postgres only.
- Mock external calls (LLM providers, GitHub, `git` subprocesses) in tests; do
  not hit the network or real repositories.
- Cover each endpoint's happy path and at least one error path.

## Coverage (100%, enforced)

- Test coverage for `app/` must be **100%** — the build fails below it. This is
  enforced by **pytest-cov** via `--cov-fail-under=100`, wired into pytest's
  default options so a bare `uv run pytest` fails on any gap. Do not lower the
  threshold.
- When a line genuinely cannot or should not be tested, exclude it explicitly
  with a `# pragma: no cover` comment rather than dropping the global threshold.
  Keep these rare and justified.
- Cover both happy and error paths — reaching 100% means exercising the failure
  branches (bad input, unknown IDs, upstream errors), not just the success case.

## Config lives in `pyproject.toml`

Keep ruff, pyrefly, and pytest (including coverage) configuration in
`backend/pyproject.toml` so there is a single source of truth. Do not scatter
tool config across extra dotfiles. The pytest config pins the coverage target
and the 100% gate, e.g.:

```toml
[tool.pytest.ini_options]
addopts = "--cov=app --cov-report=term-missing --cov-fail-under=100"
```
