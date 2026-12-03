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
The copy's ``paperstein`` MCP server URL is set to the backend's configured MCP
endpoint, so an agent always reports to the backend that launched it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import UUID

WORKSPACE_DIR_ENV = "PAPERSTEIN_WORKSPACE_DIR"
"""Env var overriding the base directory holding per-project workspaces."""

AGENT_DEF_ENV = "PAPERSTEIN_AGENT_DEF"
"""Env var overriding the source ``paperstein.json`` agent definition path."""

DEFAULT_WORKSPACE_DIR = "workspaces"
"""Default base directory, resolved against the process working directory."""

_AGENT_DEF_RELATIVE = Path(".kiro") / "agents" / "paperstein.json"
_MCP_SERVER_NAME = "paperstein"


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


def _with_mcp_url(definition_text: str, mcp_url: str) -> str:
    """Return the agent definition with the ``paperstein`` MCP server pointed at ``mcp_url``."""
    try:
        definition = json.loads(definition_text)
    except json.JSONDecodeError as exc:
        raise AgentDefinitionError(f"The agent definition is not valid JSON: {exc}") from exc
    if not isinstance(definition, dict):
        raise AgentDefinitionError("The agent definition must be a JSON object.")
    servers = definition.setdefault("mcpServers", {})
    servers.setdefault(_MCP_SERVER_NAME, {})["url"] = mcp_url
    return json.dumps(definition, indent=2) + "\n"


def provision_workspace(project_id: UUID, mcp_url: str) -> Path:
    """Create the project's workspace and install the agent definition into it.

    The installed copy's ``paperstein`` MCP server URL is set to ``mcp_url``.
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
        definition = _with_mcp_url(source.read_text(encoding="utf-8"), mcp_url)
        target = workspace / _AGENT_DEF_RELATIVE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(definition, encoding="utf-8")
    except OSError as exc:
        raise AgentDefinitionError(f"Could not prepare the agent workspace: {exc}") from exc
    return workspace
