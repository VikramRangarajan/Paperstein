"""Per-project agent workspaces.

Every Project gets its own absolute working directory, ``<base>/<project_id>``.
The agent clones the repository under it, the Kiro CLI runs with it as its
working directory, and the experiment worker pool runs submitted workloads with
it as the working directory. The path is built **only** from the Project UUID and
the configured base directory (never from user-controlled text), so it cannot
traverse out of the base.

Because Kiro discovers workspace agents in ``<cwd>/.kiro/agents/``, the
orchestrator also copies the Paperstein agent definition into the workspace
(:func:`provision_workspace`) so ``--agent paperstein`` resolves from there.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from uuid import UUID

WORKSPACE_DIR_ENV = "PAPERSTEIN_WORKSPACE_DIR"
"""Env var overriding the base directory holding per-project workspaces."""

AGENT_DEF_ENV = "PAPERSTEIN_AGENT_DEF"
"""Env var overriding the source ``paperstein.json`` agent definition path."""

DEFAULT_WORKSPACE_DIR = "workspaces"
"""Default base directory, resolved against the process working directory."""

_AGENT_DEF_RELATIVE = Path(".kiro") / "agents" / "paperstein.json"


class AgentDefinitionError(Exception):
    """Raised when the agent definition cannot be located or copied."""


def workspace_base() -> Path:
    """Return the absolute base directory for per-project workspaces."""
    configured = os.environ.get(WORKSPACE_DIR_ENV)
    return Path(configured or DEFAULT_WORKSPACE_DIR).resolve()


def workspace_path_for(project_id: UUID) -> Path:
    """Return the absolute workspace path ``<base>/<project_id>`` (pure; no I/O)."""
    return workspace_base() / str(project_id)


def agent_definition_source() -> Path:
    """Return the source agent definition path (env override, else the repo's)."""
    configured = os.environ.get(AGENT_DEF_ENV)
    if configured:
        return Path(configured)
    # backend/app/pipeline/workspace.py -> repository root is parents[3].
    return Path(__file__).resolve().parents[3] / _AGENT_DEF_RELATIVE


def provision_workspace(project_id: UUID) -> Path:
    """Create the project's workspace and install the agent definition into it.

    Returns the workspace path. Raises :class:`AgentDefinitionError` when the
    source definition is missing or the workspace cannot be prepared, so the
    caller can fail the Project with a clear message instead of crashing.
    """
    workspace = workspace_path_for(project_id)
    source = agent_definition_source()
    if not source.is_file():
        raise AgentDefinitionError(
            f"The Paperstein agent definition was not found at {source}; "
            f"set {AGENT_DEF_ENV} or run the backend from a checkout that "
            "contains .kiro/agents/paperstein.json."
        )
    try:
        target = workspace / _AGENT_DEF_RELATIVE
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    except OSError as exc:
        raise AgentDefinitionError(f"Could not prepare the agent workspace: {exc}") from exc
    return workspace
