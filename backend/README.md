# Paperstein backend

FastAPI service for Paperstein. Managed with [uv](https://docs.astral.sh/uv/)
and pinned to Python 3.14.

## Commands

Run all commands from inside `backend/`:

```bash
uv python install 3.14  # ensure Python 3.14 is available
uv sync                 # create venv + install exactly from uv.lock
uv run ruff format .    # auto-format
uv run ruff check .     # lint
uv run pyrefly check    # type check
uv run pytest           # run tests (100% coverage gate)
```
