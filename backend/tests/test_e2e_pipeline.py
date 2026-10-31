"""True black-box end-to-end pipeline tests through the public ``/api`` surface (Task 18.1).

These tests treat the Paperstein backend as a black box and drive it *only*
through its public HTTP ``/api`` surface — an httpx2 ``ASGITransport`` against the
real ``app`` from :mod:`app.main`. A submission is POSTed to
``POST /api/teams/{team_id}/projects`` and the terminal outcome is read back from
``GET /api/projects/{project_id}``; nothing reaches inside the application between
those two HTTP calls.

**Only the external seams and the database are faked.** Everything *between* the
HTTP boundary and the response is the real code under test, exercised unchanged:
the submission/retrieval routes, the member guard, :func:`app.pipeline.launch.launch_pipeline`,
the orchestrator DAG (:func:`app.pipeline.orchestrator.run_pipeline`), the
serialized :class:`~app.pipeline.queue.ExperimentQueue`, the status machine
(:func:`app.pipeline.status.advance_status`), :func:`app.pipeline.verify.reproduced`
and report persistence (:func:`app.pipeline.report.persist_report`). The faked
layers are strictly the integration edges — the coding agent
(:class:`~tests.fakes.FakeAgentRunner`) and the worker pool
(:class:`~tests.fakes.FakeWorkerPool`), substituted through
:mod:`app.pipeline.providers` — plus a test-owned :class:`~app.pipeline.queue.ExperimentQueue`
registered through the same provider seam. The point is to prove that, treated as
a black box, the paper-verification / reproduction pipeline is a sound end-to-end
setup: a valid submission really does flow through the whole machine to a terminal
state and a single retrievable :class:`~app.models.Report`.

Caveat — the one faked layer below the HTTP boundary is the **database** itself.
There is no local Postgres in this environment, so an in-memory identity-map store
(:mod:`tests.e2e_support`) stands in for it, shared across the request-path session
and the background pipeline's own sessions so they see the same rows. The real
SQL/constraints are exercised in CI's Postgres 17 service-container run, not here;
locally the store faithfully models the cross-session identity-map semantics
(``expire_on_commit=False``) the pipeline depends on, so the black-box behaviour it
asserts carries over.

Determinism: the pipeline is a fire-and-forget background ``asyncio`` task plus the
queue's single consumer. Rather than sleeping, each test deterministically waits
for completion by awaiting the background task(s) captured in
:data:`app.pipeline.launch._tasks` and then the queue's
:meth:`~app.pipeline.queue.ExperimentQueue.join`, before issuing the retrieval GET.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from uuid import UUID, uuid4

import httpx2
import pytest

from app import db
from app.db import get_session
from app.main import app
from app.models import Membership, Team, User
from app.pipeline import launch, providers
from app.pipeline.queue import ExperimentQueue
from tests.e2e_support import FakeSession, FakeSessionFactory, Store
from tests.fakes import FakeAgentRunner, FakeWorkerPool

_AUTH_REFERENCE = "auth-ref-e2e"
_REPO_URL = "https://github.com/acme/demo"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _seed_member(store: Store) -> tuple[UUID, UUID]:
    """Seed a User + Team + Membership so the member guard authorises the call.

    Returns the ``(team_id, user_id)`` pair; the User's ``auth_reference`` is the
    value the test sends in the ``X-Auth-Reference`` header so
    :func:`app.deps.get_current_user` resolves it and
    :func:`app.deps.require_team_member` finds the Membership.
    """
    user = User(name="E2E Member", auth_reference=_AUTH_REFERENCE)
    team = Team(name="E2E Team")
    membership = Membership(user_id=user.id, team_id=team.id, role="member")
    store.users[user.id] = user
    store.teams[team.id] = team
    store.memberships[membership.id] = membership
    return team.id, user.id


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Generator[Store]:
    """Build the shared in-memory store and point every DB seam at it.

    Overrides BOTH the request-path DB dependency (``app.dependency_overrides[get_session]``,
    yielding a :class:`~tests.e2e_support.FakeSession` over the store) AND the
    session factory the orchestrator and queue consumer open their own sessions
    from (``app.db.get_session_factory``), so the submission request and the
    background pipeline see the same rows. Resets the overrides on teardown.
    """
    store = Store()
    factory = FakeSessionFactory(store)
    monkeypatch.setattr(db, "get_session_factory", lambda: factory)

    async def _override_get_session() -> AsyncGenerator[FakeSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    yield store
    app.dependency_overrides.clear()


@pytest.fixture
async def queue(store: Store) -> AsyncGenerator[ExperimentQueue]:
    """Register and start a real ExperimentQueue bound to the fake session factory.

    This is the one seam the lifespan would normally own; the test registers its
    own queue over the shared store (via the already-patched
    ``app.db.get_session_factory``) through :func:`app.pipeline.providers.use_experiment_queue`
    and drives ``app`` with ASGITransport without the real DB-opening lifespan.
    The real serialized consumer runs every ExperimentRun — it is part of the
    black box under test, not a fake. The fixture is async so the consumer task is
    created inside the test's running event loop; it stops the queue (draining the
    consumer) and resets the providers on teardown.
    """
    queue = ExperimentQueue(session_factory=db.get_session_factory)
    queue.start()
    providers.use_experiment_queue(queue)
    yield queue
    await queue.stop()
    providers.reset_providers()


@pytest.fixture(autouse=True)
def _credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Supply the two credentials the orchestrator preconditions require."""
    monkeypatch.setenv("KIRO_API_KEY", "kiro-key")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")


def _client() -> httpx2.AsyncClient:
    """An in-process httpx2 client speaking to the real ASGI ``app``."""
    transport = httpx2.ASGITransport(app=app)
    return httpx2.AsyncClient(transport=transport, base_url="http://testserver")


async def _drain_pipeline(queue: ExperimentQueue) -> None:
    """Deterministically wait for the fire-and-forget pipeline to finish.

    No sleeping/polling: await every in-flight background pipeline task captured
    in :data:`app.pipeline.launch._tasks` (each runs
    :func:`app.pipeline.orchestrator.run_pipeline` to its terminal transition),
    then join the queue so any trailing enqueued ExperimentRun is fully processed
    by the single consumer before the retrieval GET reads the persisted Report.
    """
    while launch._tasks:
        await next(iter(launch._tasks))
    await queue.join()


@pytest.mark.anyio
async def test_completed_run_submits_advances_and_persists_a_retrievable_report(
    store: Store, queue: ExperimentQueue
) -> None:
    """A valid submission flows through the whole machine to ``completed`` + one Report.

    Black-box: POST a valid submission, let the real background pipeline run with
    SUCCESS fakes (the agent returns a ``config_found`` experiment; the worker
    pool returns identical baseline/fixed metrics so ``verify.reproduced`` passes
    within tolerance), then GET the project. Asserts the Project genuinely reached
    the ``completed`` terminal, that exactly one Report is persisted and returned,
    that it lists the reproduced experiment and carries the cleaned ``repo_url``,
    and that ``rejected_for_resources`` is False (Req 1.1, 5.1, 16.1, 16.4).
    """
    team_id, _user_id = _seed_member(store)
    providers.use_agent_runner(FakeAgentRunner())
    providers.use_worker_pool(FakeWorkerPool())

    headers = {"X-Auth-Reference": _AUTH_REFERENCE}
    async with _client() as client:
        submit = await client.post(
            f"/api/teams/{team_id}/projects",
            json={"source_ref": "arxiv:1234.5678", "repository_url": _REPO_URL},
            headers=headers,
        )
        assert submit.status_code == 201
        body = submit.json()
        project_id = body["id"]
        # The Project starts life ``submitted`` (Req 1.1).
        assert body["status"] == "submitted"

        # Deterministically wait for the fire-and-forget pipeline + queue.
        await _drain_pipeline(queue)

        detail = await client.get(f"/api/projects/{project_id}", headers=headers)

    assert detail.status_code == 200
    payload = detail.json()

    # Status genuinely reached the ``completed`` terminal state (Req 5.1).
    assert payload["status"] == "completed"

    # Exactly one Report persisted for the Project (Req 16.1) and returned by the
    # public retrieval surface (Req 16.4).
    assert len(store.reports) == 1
    report = payload["report"]
    assert report is not None

    # The Report lists the reproduced experiment and none not-reproduced, and the
    # listed id is the real persisted Experiment.
    assert len(store.experiments) == 1
    experiment_id = next(iter(store.experiments))
    assert report["reproduced"] == [str(experiment_id)]
    assert report["not_reproduced"] == []

    # The Report carries the cleaned/acquired repo URL and is not a resource
    # rejection.
    assert report["repo_url"] == _REPO_URL
    assert report["rejected_for_resources"] is False
    assert report["rejection_reason"] is None

    # End-to-end soundness check on the runs the real queue executed: one
    # baseline and one fixed run, both succeeded, so the gate had real metrics to
    # compare (not an empty-metrics false reproduce).
    baseline_runs = [run for run in store.runs.values() if run.variant == "baseline"]
    fixed_runs = [run for run in store.runs.values() if run.variant == "fixed"]
    assert len(baseline_runs) == 1
    assert len(fixed_runs) == 1
    assert baseline_runs[0].status == "succeeded"
    assert fixed_runs[0].status == "succeeded"


@pytest.mark.anyio
async def test_rejected_run_submits_advances_and_persists_a_resource_rejection_report(
    store: Store, queue: ExperimentQueue
) -> None:
    """A capability-gap submission flows to ``rejected`` + one resource-rejection Report.

    Black-box: POST a valid submission with the agent fake configured to report a
    ``rejection_reason`` (a capability gap). Let the real pipeline run, then GET.
    Asserts the Project reached the ``rejected`` terminal, that exactly one Report
    is persisted and returned, and that it is marked ``rejected_for_resources``
    with the ``rejection_reason`` surfaced (Req 1.1, 5.1, 16.1, 16.4).
    """
    team_id, _user_id = _seed_member(store)
    rejection_reason = "Experiments require a GPU; too heavy for the CPU-only demo."
    providers.use_agent_runner(FakeAgentRunner(rejection_reason=rejection_reason))
    providers.use_worker_pool(FakeWorkerPool())

    headers = {"X-Auth-Reference": _AUTH_REFERENCE}
    async with _client() as client:
        submit = await client.post(
            f"/api/teams/{team_id}/projects",
            json={"source_ref": "arxiv:9999.0000", "repository_url": _REPO_URL},
            headers=headers,
        )
        assert submit.status_code == 201
        project_id = submit.json()["id"]

        await _drain_pipeline(queue)

        detail = await client.get(f"/api/projects/{project_id}", headers=headers)

    assert detail.status_code == 200
    payload = detail.json()

    # Status genuinely reached the distinct ``rejected`` terminal state (Req 5.1).
    assert payload["status"] == "rejected"
    # The rejection reason is surfaced on the Project detail (Req 5.5).
    assert payload["rejection_reason"] == rejection_reason

    # Exactly one Report persisted (Req 16.1) and returned (Req 16.4).
    assert len(store.reports) == 1
    report = payload["report"]
    assert report is not None

    # It is a resource rejection carrying the reason (Req 16.3), and — the agent
    # rejected right after analysis — nothing was reproduced.
    assert report["rejected_for_resources"] is True
    assert report["rejection_reason"] == rejection_reason
    assert report["reproduced"] == []
    assert report["not_reproduced"] == []

    # A capability-gap rejection persists no partial success data and enqueues no
    # experiment runs.
    assert store.runs == {}
    assert store.experiments == {}


@pytest.mark.anyio
async def test_unknown_project_id_after_pipeline_is_not_found(
    store: Store, queue: ExperimentQueue
) -> None:
    """A well-formed but unknown project id reads back as ``404`` (retrieval guard).

    Exercises the retrieval surface's not-found path through the public API with
    the same seeded member, confirming the black-box GET distinguishes an unknown
    id from a persisted one (Req 5.6).
    """
    _seed_member(store)
    headers = {"X-Auth-Reference": _AUTH_REFERENCE}
    async with _client() as client:
        detail = await client.get(f"/api/projects/{uuid4()}", headers=headers)
    assert detail.status_code == 404
