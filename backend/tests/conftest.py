"""Shared pytest configuration.

Sets a ``JWT_SECRET`` for the whole test session so token signing/verification
(:mod:`app.security`) and the startup validation in the app lifespan work under
a bare ``uv run pytest`` without each test wiring the env var itself. Individual
tests still ``monkeypatch.setenv`` / ``delenv`` to exercise the missing-secret
and wrong-secret paths; this only provides the default.
"""

import os

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-at-least-32-bytes-long!!")

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_workspace_base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the per-project workspace base at a per-test temp dir.

    Keeps the orchestrator/queue from creating ``workspaces/`` in the repo during
    tests. Individual tests may re-set ``PAPERSTEIN_WORKSPACE_DIR`` themselves.
    """
    monkeypatch.setenv("PAPERSTEIN_WORKSPACE_DIR", str(tmp_path))
    return tmp_path
