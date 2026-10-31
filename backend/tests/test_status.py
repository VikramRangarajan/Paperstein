"""Unit tests for ``app.pipeline.status``: the ProjectStatus state machine.

These tests never open a live database. The pure transition logic
(:data:`~app.pipeline.status.LEGAL_TRANSITIONS`,
:func:`~app.pipeline.status.is_legal_transition`) is checked directly, and
:func:`~app.pipeline.status.advance_status` is driven with a small fake async
session that records the ``add``/``commit``/``refresh`` calls it makes, so the
persistence side effect is exercised to 100% coverage without Postgres (and
without SQLite, which this project never uses).
"""

import asyncio
from typing import Any
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.models import Project, ProjectStatus
from app.pipeline import status
from app.pipeline.status import (
    LEGAL_TRANSITIONS,
    advance_status,
    is_legal_transition,
    is_terminal,
)

TERMINAL_STATES: tuple[ProjectStatus, ...] = ("completed", "failed", "rejected")
ALL_STATES: tuple[ProjectStatus, ...] = (
    "submitted",
    "analyzing",
    "forking",
    "fixing",
    "verifying",
    "completed",
    "failed",
    "rejected",
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _FakeSession:
    """A fake async session recording the persistence calls ``advance_status`` makes.

    It mirrors only the methods the helper touches (``add``/``commit``/
    ``refresh``) so the persistence side effect is exercised without a database.
    """

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.commits = 0
        self.refreshed: list[Any] = []

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    async def commit(self) -> None:
        self.commits += 1

    async def refresh(self, instance: Any) -> None:
        self.refreshed.append(instance)


def _project(initial: ProjectStatus) -> Project:
    """Build a minimal Project fixed at ``initial`` status."""
    return Project(
        name="demo",
        team_id=UUID(int=1),
        paper_id=UUID(int=2),
        created_by_user_id=UUID(int=3),
        status=initial,
    )


def test_every_status_has_a_transition_entry() -> None:
    assert set(LEGAL_TRANSITIONS) == set(ALL_STATES)


def test_terminal_states_are_absorbing() -> None:
    for terminal in TERMINAL_STATES:
        assert LEGAL_TRANSITIONS[terminal] == frozenset()


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("submitted", "analyzing"),
        ("analyzing", "forking"),
        ("analyzing", "failed"),
        ("analyzing", "rejected"),
        ("forking", "fixing"),
        ("forking", "failed"),
        ("fixing", "verifying"),
        ("fixing", "failed"),
        ("fixing", "rejected"),
        ("verifying", "completed"),
        ("verifying", "failed"),
    ],
)
def test_is_legal_transition_accepts_legal_edges(
    current: ProjectStatus, target: ProjectStatus
) -> None:
    assert is_legal_transition(current, target) is True


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("submitted", "forking"),
        ("analyzing", "completed"),
        ("forking", "rejected"),
        ("verifying", "rejected"),
        ("submitted", "submitted"),
    ],
)
def test_is_legal_transition_rejects_illegal_edges(
    current: ProjectStatus, target: ProjectStatus
) -> None:
    assert is_legal_transition(current, target) is False


LEGAL_EDGES: tuple[tuple[ProjectStatus, ProjectStatus], ...] = tuple(
    (current, target)
    for current, targets in LEGAL_TRANSITIONS.items()
    for target in sorted(targets)
)
"""Every ``(current, target)`` pair that is a legal transition.

Derived from :data:`LEGAL_TRANSITIONS` so the persisting success-path test below
covers *all* legal edges: dropping an edge from the mapping (e.g. a regressed
``verifying → completed``) removes the corresponding parametrization case, and a
mapping/persistence regression on any surviving edge is caught by the assertions.
"""


@pytest.mark.anyio
@pytest.mark.parametrize(("current", "target"), LEGAL_EDGES)
async def test_advance_status_persists_a_legal_transition(
    current: ProjectStatus, target: ProjectStatus
) -> None:
    project = _project(current)
    session = _FakeSession()

    result = await advance_status(project, target, session)  # type: ignore[arg-type]

    # The returned object is the same instance, moved to the target status.
    assert result is project
    assert project.status == target
    # Exactly one add + one commit + one refresh persist the transition.
    assert session.added == [project]
    assert session.commits == 1
    assert session.refreshed == [project]


@pytest.mark.anyio
async def test_advance_status_rejects_an_illegal_transition() -> None:
    project = _project("submitted")
    session = _FakeSession()

    with pytest.raises(ValueError, match="Illegal status transition"):
        await advance_status(project, "completed", session)  # type: ignore[arg-type]

    # The project is untouched and nothing is persisted on an illegal request.
    assert project.status == "submitted"
    assert session.added == []
    assert session.commits == 0
    assert session.refreshed == []


@pytest.mark.anyio
@pytest.mark.parametrize("terminal", TERMINAL_STATES)
@pytest.mark.parametrize("target", ALL_STATES)
async def test_advance_status_rejects_leaving_absorbing_state(
    terminal: ProjectStatus, target: ProjectStatus
) -> None:
    project = _project(terminal)
    session = _FakeSession()

    with pytest.raises(ValueError, match="Illegal status transition"):
        await advance_status(project, target, session)  # type: ignore[arg-type]

    assert project.status == terminal
    assert session.commits == 0


def test_status_module_exports_are_consistent() -> None:
    # The re-exported names refer to the same objects as the module attributes.
    assert status.advance_status is advance_status
    assert status.is_legal_transition is is_legal_transition
    assert status.LEGAL_TRANSITIONS is LEGAL_TRANSITIONS


# ---------------------------------------------------------------------------
# Property-based tests (Hypothesis)
# ---------------------------------------------------------------------------
# Feature: backend-systems-design, Property 1: Project status only advances
# through legal transitions
#
# Property 1 (design.md): "For any Project and any sequence of status advances
# applied through the orchestrator, each applied transition is a member of the
# legal transition set, and once the Project reaches completed, failed, or
# rejected no further transition is accepted." (Validates Req 2.1, 3.1, 4.1,
# 4.4, 4.7.)
#
# The oracle/model for both halves below is LEGAL_TRANSITIONS itself: a target
# is a legal successor of a current status exactly when it is a member of
# ``LEGAL_TRANSITIONS[current]``. Two halves are established:
#   (a) PURE relation invariant: is_legal_transition / is_terminal agree with
#       the mapping for every (current, target) pair over all 8 statuses, and
#       terminals accept no transition.
#   (b) SEQUENCE / model invariant: driving advance_status with a random
#       sequence of targets never accepts a transition the model forbids and
#       always accepts one the model allows, leaving status unchanged on an
#       illegal (ValueError) request, with terminals absorbing.

_status_strategy = st.sampled_from(ALL_STATES)


@settings(max_examples=200)
@given(current=_status_strategy, target=_status_strategy)
def test_property1_is_legal_transition_matches_the_mapping(
    current: ProjectStatus, target: ProjectStatus
) -> None:
    """(a) ``is_legal_transition`` is the membership test of the mapping oracle.

    For any ``current`` and ``target`` drawn from all 8 ProjectStatus values,
    ``is_legal_transition(current, target)`` is True iff
    ``target in LEGAL_TRANSITIONS[current]``.
    """
    assert is_legal_transition(current, target) is (target in LEGAL_TRANSITIONS[current])


@settings(max_examples=200)
@given(current=_status_strategy)
def test_property1_is_terminal_iff_no_legal_successor(current: ProjectStatus) -> None:
    """(a) ``is_terminal`` iff the status has an empty legal-successor set."""
    assert is_terminal(current) is (len(LEGAL_TRANSITIONS[current]) == 0)


@settings(max_examples=200)
@given(terminal=st.sampled_from(TERMINAL_STATES), target=_status_strategy)
def test_property1_terminal_accepts_no_transition(
    terminal: ProjectStatus, target: ProjectStatus
) -> None:
    """(a) Once terminal, no transition to any status is ever accepted."""
    assert is_terminal(terminal) is True
    assert is_legal_transition(terminal, target) is False


@settings(max_examples=200, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    targets=st.lists(_status_strategy, min_size=0, max_size=12),
    start=_status_strategy,
)
def test_property1_advance_status_is_a_model_of_the_transition_relation(
    targets: list[ProjectStatus], start: ProjectStatus
) -> None:
    """(b) ``advance_status`` is a faithful model of ``LEGAL_TRANSITIONS``.

    Starting from an arbitrary ``start`` status, apply an arbitrary sequence of
    target statuses one at a time through the async ``advance_status`` and
    cross-check each step against the mapping oracle:

    * a target legal from the then-current status succeeds, moves the Project to
      that target, and persists exactly one add/commit/refresh;
    * an illegal target raises ``ValueError`` and leaves the status unchanged
      with nothing persisted;
    * once the Project reaches a terminal state every later advance is rejected
      (terminals are absorbing).

    Hypothesis generates the sequence; the async driver runs in a fresh event
    loop per example via ``asyncio.run`` so generation stays outside event-loop
    concerns and each example is deterministic.
    """

    async def _drive() -> None:
        project = _project(start)
        reached_terminal = is_terminal(start)

        for target in targets:
            before = project.status
            legal = is_legal_transition(before, target)
            # Being in a terminal state means no target is ever legal.
            assert legal is (target in LEGAL_TRANSITIONS[before])
            if reached_terminal:
                assert legal is False

            session = _FakeSession()
            if legal:
                result = await advance_status(project, target, session)  # type: ignore[arg-type]
                assert result is project
                assert project.status == target
                assert session.added == [project]
                assert session.commits == 1
                assert session.refreshed == [project]
                if is_terminal(target):
                    reached_terminal = True
            else:
                with pytest.raises(ValueError, match="Illegal status transition"):
                    await advance_status(project, target, session)  # type: ignore[arg-type]
                # Illegal request leaves the Project untouched and unpersisted.
                assert project.status == before
                assert session.added == []
                assert session.commits == 0
                assert session.refreshed == []

    asyncio.run(_drive())
