"""Property-based test for Property 7: attribution is always set (Task 4.7).

Feature: backend-systems-design, Property 7: Attribution is always set.

Property 7 (design.md, validates Req 9.3, 11.1, 13.1): "For any persisted
Project, ``created_by_user_id`` references an existing User; and for any
persisted AgentSession, ``started_by_user_id`` references an existing User."

This is the strongest black-box form of the invariant: rather than asserting it
on hand-constructed rows, it *drives the real code that creates those rows* and
checks the attribution it stamps. For every Hypothesis-generated valid
submission the test POSTs through the public ``/api`` surface and lets the real
background pipeline run (exactly as :mod:`tests.test_e2e_pipeline` does), then
asserts:

* (a) the created :class:`~app.models.Project`'s ``created_by_user_id`` equals
  the acting member User's id — and that id resolves to an existing
  :class:`~app.models.User` in the store (never null, never dangling); and
* (b) after the pipeline runs, the recorded
  :class:`~app.models.AgentSession`'s ``started_by_user_id`` equals that same
  acting User id — again an existing User in the store.

The REAL code under test on each example is the submission route
(:func:`app.routes.projects.submit_project`, which sets
``created_by_user_id = membership.user_id``), the member guard, the launch seam
(:func:`app.pipeline.launch.launch_pipeline`, which threads the submitting
User's id through to the pipeline), and the orchestrator
(:func:`app.pipeline.orchestrator._record_agent_session`, which stamps
``started_by_user_id`` on the AgentSession). Only the external integration seams
and the DB are faked, reusing the black-box harness from
:mod:`tests.test_e2e_pipeline`: the in-memory identity-map :class:`Store` +
:class:`FakeSessionFactory`, the :class:`FakeAgentRunner` /
:class:`FakeWorkerPool` success fakes substituted through
:mod:`app.pipeline.providers`, a real serialized :class:`ExperimentQueue`, and
the deterministic :func:`_drain_pipeline` completion wait (no sleeps/polling).

Hypothesis varies the inputs across examples — the ``source_ref`` string
(including Unicode and boundary lengths), whether a ``repository_url`` is
supplied and its ``{owner}/{name}`` shape, and which seeded member/team the
submission is attributed to (a store may seed several members across several
teams) — and the attribution invariant is asserted for every generated case.
Each example runs the full real pipeline once under a fresh event loop via
``asyncio.run`` with ``max_examples=100``, keeping generation outside event-loop
concerns and every example deterministic.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID

import httpx2
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app import db
from app.db import get_session
from app.main import app
from app.models import Knowledge_Base, Membership, Team
from app.pipeline import launch, providers
from app.pipeline.queue import ExperimentQueue
from app.security import create_access_token
from tests.auth_helpers import bearer, make_user
from tests.e2e_support import FakeSession, FakeSessionFactory, Store
from tests.fakes import FakeAgentRunner, FakeEdgeBuilder, FakeEmbeddingService, FakeWorkerPool

# ---------------------------------------------------------------------------
# Input strategies
# ---------------------------------------------------------------------------
# A GitHub ``{owner}/{name}`` segment that the submission route's URL validator
# accepts: non-empty and free of the ``/ ? #`` characters that would break the
# ``https://github.com/{owner}/{name}`` shape (see ``_GITHUB_URL_PATTERN`` in
# ``app.routes.projects``). Pydantic's ``HttpUrl`` also rejects whitespace and
# control characters in the path, so the segment is kept to URL-safe ASCII.
# Bare dot-segments (``.`` and ``..``) are excluded because Pydantic ``HttpUrl``
# normalizes RFC-3986 dot-segments away (e.g. ``https://github.com/0/.`` ->
# ``https://github.com/0/`` and ``.../0/..`` -> ``https://github.com/``), which
# collapses the ``{owner}/{name}`` shape and would make the route reject the
# resulting URL (422). Segments like ``.b``, ``b.``, ``a.b`` and ``..b``
# normalize to themselves and are accepted, so only the exact ``.``/``..``
# values are filtered out.
_segment_strategy = st.text(
    alphabet=st.characters(
        min_codepoint=0x21,
        max_codepoint=0x7E,
        blacklist_characters="/?#%\\",
    ),
    min_size=1,
    max_size=24,
).filter(lambda segment: segment not in (".", ".."))

# ``source_ref`` is a 1–2048 char free string (Req 1.1). Exercise Unicode and
# the length boundaries, excluding NUL and surrogate codepoints: the value is
# JSON-encoded as UTF-8 over HTTP, which cannot encode lone surrogates.
_source_ref_strategy = st.text(
    alphabet=st.characters(blacklist_characters="\x00", blacklist_categories=("Cs",)),
    min_size=1,
    max_size=64,
)


@st.composite
def _submissions(draw: st.DrawFn) -> dict[str, str]:
    """Build a valid project-submission body with varied shape.

    Every drawn body satisfies the route's "source_ref or repository_url
    required" rule (Req 1.4): ``source_ref`` is always present and a
    ``repository_url`` is included on roughly half of the examples, so the
    with-repo and without-repo code paths are both exercised while the
    attribution invariant is asserted on each.
    """
    body: dict[str, str] = {"name": "Prop7 Project", "source_ref": draw(_source_ref_strategy)}
    if draw(st.booleans()):
        owner = draw(_segment_strategy)
        name = draw(_segment_strategy)
        body["repository_url"] = f"https://github.com/{owner}/{name}"
    return body


# ---------------------------------------------------------------------------
# Black-box harness (mirrors tests.test_e2e_pipeline, driven per Hypothesis example)
# ---------------------------------------------------------------------------
_GITHUB_URL_PATTERN = re.compile(r"^https://github\.com/[^/?#]+/[^/?#]+$")


def _seed_members(store: Store, count: int) -> list[tuple[UUID, UUID]]:
    """Seed ``count`` distinct member Users, each on their own Team.

    Returns a list of ``(team_id, user_id)`` pairs. Each User has a Membership in
    its Team so the real member guard authorises a submission made with that
    User's bearer token. Seeding several members lets an example attribute its
    submission to any one of them, varying the acting User across generated
    cases.
    """
    seeded: list[tuple[UUID, UUID]] = []
    for index in range(count):
        user = make_user(name=f"Member {index}", username=f"prop7-{index}")
        team = Team(name=f"Team {index}")
        membership = Membership(user_id=user.id, team_id=team.id, role="member")
        knowledge_base = Knowledge_Base(team_id=team.id)
        store.users[user.id] = user
        store.teams[team.id] = team
        store.memberships[membership.id] = membership
        # Every API-created Team owns one KB; seed it so the submission auto-add
        # resolves the Team KB and stages the KB_Node through the real path.
        store.knowledge_bases[knowledge_base.id] = knowledge_base
        seeded.append((team.id, user.id))
    return seeded


def _client() -> httpx2.AsyncClient:
    """An in-process httpx2 client speaking to the real ASGI ``app``."""
    transport = httpx2.ASGITransport(app=app)
    return httpx2.AsyncClient(transport=transport, base_url="http://testserver")


async def _drain_pipeline(queue: ExperimentQueue) -> None:
    """Deterministically wait for the fire-and-forget pipeline to finish.

    No sleeping/polling: await every in-flight background pipeline task captured
    in :data:`app.pipeline.launch._tasks`, then join the queue so any trailing
    enqueued ExperimentRun is fully processed by the single consumer before the
    attribution assertions read the persisted rows.
    """
    while launch._tasks:
        await next(iter(launch._tasks))
    await queue.join()


@asynccontextmanager
async def _harness(store: Store) -> AsyncGenerator[ExperimentQueue]:
    """Wire every DB/provider/queue seam at the shared store, cleaning up on exit.

    Mirrors the fixtures of :mod:`tests.test_e2e_pipeline` but as an explicit
    async context manager so each Hypothesis example sets up and tears down its
    own real pipeline deterministically (Hypothesis drives the examples, not
    pytest fixtures). On enter it points both the request-path DB dependency and
    the orchestrator/queue session factory at ``store``, registers the agent/
    worker fakes, supplies the two credentials the orchestrator's preconditions
    require (so the Project enters ``running`` where ``_record_agent_session``
    runs, rather than failing at the credential gate), and starts a real
    serialized queue. On exit it always stops the queue, clears every override,
    and restores the credentials even if an assertion raised.
    """
    previous_env = {name: os.environ.get(name) for name in ("KIRO_API_KEY", "GITHUB_TOKEN")}
    os.environ["KIRO_API_KEY"] = "kiro-key"
    os.environ["GITHUB_TOKEN"] = "gh-token"

    factory = FakeSessionFactory(store)
    original_factory = db.get_session_factory
    db.get_session_factory = lambda: factory  # type: ignore[assignment]

    async def _override_get_session() -> AsyncGenerator[FakeSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    providers.use_agent_runner(FakeAgentRunner())
    providers.use_worker_pool(FakeWorkerPool())
    # The submission auto-adds the Paper to the Team KB, reaching the KB seams.
    providers.use_embedding_service(FakeEmbeddingService())
    providers.use_edge_builder(FakeEdgeBuilder())

    queue = ExperimentQueue(session_factory=db.get_session_factory)
    queue.start()
    providers.use_experiment_queue(queue)
    try:
        yield queue
    finally:
        await queue.stop()
        providers.reset_providers()
        app.dependency_overrides.clear()
        db.get_session_factory = original_factory  # type: ignore[assignment]
        for name, value in previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


# ---------------------------------------------------------------------------
# Property 7
# ---------------------------------------------------------------------------
@settings(max_examples=100, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    submission=_submissions(),
    member_count=st.integers(min_value=1, max_value=4),
    member_pick=st.integers(min_value=0, max_value=3),
)
def test_property7_attribution_is_always_set(
    submission: dict[str, str], member_count: int, member_pick: int
) -> None:
    """Every created Project/AgentSession is attributed to an existing User.

    For a Hypothesis-generated valid submission made by one of several seeded
    member Users, drive the REAL submission route and the REAL background
    pipeline through the public ``/api`` surface, then assert the attribution
    invariant (Property 7):

    * (a) the created Project's ``created_by_user_id`` equals the acting User's
      id, and that id resolves to an existing User in the store; and
    * (b) the AgentSession the orchestrator recorded has ``started_by_user_id``
      equal to that same acting User id, again an existing User.

    Neither attribution field is ever null or dangling. The event loop is fresh
    per example (``asyncio.run``) so generation stays outside event-loop
    concerns and each example is deterministic.
    """

    async def _drive() -> None:
        store = Store()
        members = _seed_members(store, member_count)
        # Pick one seeded member to act; the generated index is clamped to the
        # seeded range so any valid member can be the acting User.
        team_id, acting_user_id = members[member_pick % len(members)]
        headers = bearer(create_access_token(acting_user_id))

        async with _harness(store) as queue:
            async with _client() as client:
                submit = await client.post(
                    f"/api/teams/{team_id}/projects",
                    json=submission,
                    headers=headers,
                )
                assert submit.status_code == 201
                project_id = UUID(submit.json()["id"])

                await _drain_pipeline(queue)

        # (a) Project attribution: the real submission route stamped the acting
        # member's id, and that id is an existing User row in the store.
        project = store.projects[project_id]
        assert project.created_by_user_id == acting_user_id
        assert project.created_by_user_id in store.users

        # (b) AgentSession attribution: the real orchestrator recorded exactly
        # one AgentSession for this project, attributed to the same acting User,
        # which is an existing User row. The launcher records the session right
        # after entering ``running`` (before invoking the agent), so a session is
        # always recorded for a valid submission regardless of the agent outcome.
        sessions = [session for session in store.agent_sessions if session.project_id == project_id]
        assert len(sessions) == 1
        agent_session = sessions[0]
        assert agent_session.started_by_user_id == acting_user_id
        assert agent_session.started_by_user_id in store.users

        # Sanity on the generated input shape: a supplied repository_url really
        # matched the required GitHub form, so the with-repo branch of the route
        # was genuinely exercised on those examples.
        repository_url = submission.get("repository_url")
        if repository_url is not None:
            assert _GITHUB_URL_PATTERN.fullmatch(repository_url) is not None

    asyncio.run(_drive())
