"""The shared per-project agent-token gate.

Two agent-facing surfaces authorize a request by a per-project agent token
rather than by a logged-in :class:`~app.models.User`: the internal
experiment-submission route (:mod:`app.routes.internal`) and the in-process MCP
tools (:mod:`app.mcp_server`). Both must gate identically — load the named
Project, resolve its expected token, and compare the presented token in
constant time, failing closed on any gap — so the security logic lives here
once rather than being duplicated (and able to drift) across the two call
sites.

The token is minted at the Project's agent-container launch
(:func:`app.pipeline.orchestrator._mint_agent_token`, Req 17.2) and stored on
the Project's free-form ``project_metadata`` JSONB under the ``agent_token``
key; :func:`resolve_project_token` is the single substitutable seam that reads
it. An absent, non-string, or blank/whitespace-only minted token resolves to
``None`` and therefore matches no presented token, so the gate stays fully
fail-closed regardless of what the minting code writes.

The gate is deliberately transport-neutral: it raises :class:`AgentAuthError`
(an unknown Project is :attr:`AgentAuthError.not_found`; a token mismatch is
not) and leaves each caller to map that onto its own protocol — the route
turns it into a ``404``/``403`` :class:`~fastapi.HTTPException`, and the MCP
tools turn it into a :class:`~fastmcp.exceptions.ToolError`. No API keys
(``KIRO_API_KEY`` / ``GITHUB_TOKEN``) are ever read or returned here; this gate
only concerns the per-project agent token.
"""

import hmac
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models import Project


class AgentAuthError(Exception):
    """Raised when a per-project agent-token gate check fails.

    ``not_found`` distinguishes the two failure shapes the callers map onto
    different protocol statuses: ``True`` when the referenced Project does not
    exist (the route's ``404``), ``False`` when the Project exists but the
    presented token does not match it (the route's ``403``). ``detail`` is a
    short human-readable message reused verbatim by both call sites so their
    error text stays identical.
    """

    def __init__(self, detail: str, *, not_found: bool) -> None:
        super().__init__(detail)
        self.detail = detail
        self.not_found = not_found


def resolve_project_token(project: Project) -> str | None:
    """Return the per-project agent token expected for ``project``, or ``None``.

    The token is minted at the Project's agent-container launch (Req 17.2) and
    stored on the Project's free-form ``project_metadata`` JSONB under the
    ``agent_token`` key. A Project with no minted token returns ``None`` and
    therefore matches no presented token. An empty or whitespace-only minted
    token is likewise treated as absent (``None``) so the gate stays fully
    fail-closed: a blank expected token can never authorize a request,
    regardless of what the minting code writes. This single lookup is the
    substitutable seam the real launch minting can repoint without changing the
    gate logic.
    """
    token = project.project_metadata.get("agent_token")
    if not isinstance(token, str) or not token.strip():
        return None
    return token


async def authenticate_agent(project_id: UUID, agent_token: str, session: AsyncSession) -> Project:
    """Load ``project_id`` and verify ``agent_token`` matches it; return the Project.

    Loads the referenced Project first: an unknown ``project_id`` raises
    :class:`AgentAuthError` with ``not_found=True`` (the route's ``404``). The
    presented ``agent_token`` is then compared against the Project's expected
    token (resolved through :func:`resolve_project_token`) using a constant-time
    comparison (:func:`hmac.compare_digest`) to avoid a timing side-channel;
    both operands are encoded to bytes first so a non-ASCII presented token can
    never raise :class:`TypeError` (it simply fails to match). A mismatch — or a
    Project with no resolvable minted token — raises :class:`AgentAuthError`
    with ``not_found=False`` (the route's ``403``). On a match the authorized
    Project is returned so the caller can scope every further lookup to it.

    Raises:
        AgentAuthError: ``not_found=True`` on an unknown Project, or
            ``not_found=False`` when the token does not match the Project.
    """
    result = await session.execute(select(Project).where(Project.id == project_id))
    project = result.scalars().first()
    if project is None:
        raise AgentAuthError("Project not found", not_found=True)

    expected_token = resolve_project_token(project)
    if expected_token is None or not hmac.compare_digest(
        agent_token.encode(), expected_token.encode()
    ):
        raise AgentAuthError("Agent token does not match the project", not_found=False)
    return project
