"""The pure :data:`~app.models.ProjectStatus` state machine.

A Project advances through a deliberately tiny lifecycle:
``submitted → running → completed | failed | rejected``. ``running`` is the
single active state — once a Project is submitted the orchestrator mints the
agent token, records the AgentSession, moves it to ``running``, and launches the
long-running coding agent, which does *everything* (analyze, fork/create the
repo, implement and clean the code, declare/submit/debug experiments, decide
reproduced-or-not) and reports its verdict back through the in-process MCP
tools. The three terminal states ``completed`` (the agent wrote a
reproduced/not-reproduced report), ``failed`` (an error or the end-to-end budget
was exceeded), and ``rejected`` (a capability gap for this demo deployment, from
the agent's verdict or a per-experiment resource cap breach) are **absorbing**:
no transition out of them is legal. All three are legal successors of
``running`` — the single active state can end any of the three ways.

:data:`LEGAL_TRANSITIONS` encodes that graph as a pure mapping from each status
to the set of statuses that may legally follow it. It is the single source of
truth consulted by :func:`advance_status`, the only function here that performs a
side effect: it validates the requested transition against the mapping and, when
legal, mutates the Project and persists the change through the session. The
validation itself (:func:`is_legal_transition`) is pure and testable without a
database.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Project, ProjectStatus

LEGAL_TRANSITIONS: dict[ProjectStatus, frozenset[ProjectStatus]] = {
    "submitted": frozenset({"running"}),
    "running": frozenset({"completed", "failed", "rejected"}),
    "completed": frozenset(),
    "failed": frozenset(),
    "rejected": frozenset(),
}
"""Legal successor states for each :data:`~app.models.ProjectStatus`.

Every status is a key, so a lookup never raises ``KeyError``. The three terminal
states map to an empty set, which makes them absorbing: no target is a legal
successor, so :func:`advance_status` rejects any attempt to leave them.
"""


def is_legal_transition(current: ProjectStatus, target: ProjectStatus) -> bool:
    """Return whether ``target`` is a legal successor of ``current``.

    Pure: consults :data:`LEGAL_TRANSITIONS` only. An attempt to leave an
    absorbing terminal state (``completed``/``failed``/``rejected``) is never
    legal because those map to an empty successor set.
    """
    return target in LEGAL_TRANSITIONS[current]


def is_terminal(status: ProjectStatus) -> bool:
    """Return whether ``status`` is an absorbing terminal state.

    Pure: a status is terminal exactly when it has no legal successor in
    :data:`LEGAL_TRANSITIONS` (``completed``/``failed``/``rejected``). Derived
    from the single source of truth rather than hardcoding the terminal set, so
    the two stay consistent if the lifecycle graph ever changes.
    """
    return not LEGAL_TRANSITIONS[status]


async def advance_status(project: Project, target: ProjectStatus, session: AsyncSession) -> Project:
    """Advance ``project`` to ``target`` and persist the transition.

    Validates the transition against :data:`LEGAL_TRANSITIONS`: the target must
    be a legal successor of the Project's current status. This rejects any
    attempt to leave an absorbing terminal state
    (``completed``/``failed``/``rejected``), since those have no legal
    successor. On success the Project's ``status`` is set to ``target`` and the
    change is flushed and committed through ``session``, then the refreshed
    Project is returned.

    Raises:
        ValueError: when ``target`` is not a legal successor of
            ``project.status`` (including any transition out of a terminal
            state).
    """
    if not is_legal_transition(project.status, target):
        raise ValueError(f"Illegal status transition: {project.status!r} -> {target!r}")
    project.status = target
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return project
