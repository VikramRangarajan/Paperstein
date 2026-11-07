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

Terminal coverage: the black-box tests here exercise every terminal shape of the
pipeline through the public surface — ``completed`` (all reproduced), ``completed``
with ``not_reproduced`` populated (a genuine metric mismatch burning the verify
retry budget), ``failed`` (an agent-error result), and ``rejected`` both from an
agent capability-gap and from a real per-experiment queue cap breach during
``fixing`` (the PR #36 behaviour: the cap breach must end the Project
``rejected`` without verification ever running — asserted here, not xfailed).
They also cover the member guard's negative-auth paths (a non-member submit and a
non-member read of a private vs public Project) and the agent-token mint→validate
round trip: the orchestrator mints ``project_metadata['agent_token']`` and the
real ``POST /api/internal/experiments`` gate validates that exact minted value.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from uuid import UUID, uuid4

import httpx2
import pytest

from app import db
from app.db import get_session
from app.main import app
from app.models import Knowledge_Base, Membership, Project, Team
from app.pipeline import launch, providers
from app.pipeline.orchestrator import DEFAULT_MAX_VERIFY_RETRIES
from app.pipeline.queue import ExperimentQueue
from app.security import create_access_token
from tests.auth_helpers import bearer, make_user
from tests.e2e_support import FakeSession, FakeSessionFactory, Store
from tests.fakes import FakeAgentRunner, FakeEdgeBuilder, FakeEmbeddingService, FakeWorkerPool

_USERNAME = "e2e-member"
_REPO_URL = "https://github.com/acme/demo"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _seed_member(store: Store) -> tuple[UUID, UUID]:
    """Seed a User + Team + Membership so the member guard authorises the call.

    Returns the ``(team_id, user_id)`` pair; the test mints a bearer token for
    ``user_id`` so :func:`app.deps.get_current_user` resolves it and
    :func:`app.deps.require_team_member` finds the Membership.
    """
    user = make_user(name="E2E Member", username=_USERNAME)
    team = Team(name="E2E Team")
    membership = Membership(user_id=user.id, team_id=team.id, role="member")
    knowledge_base = Knowledge_Base(team_id=team.id)
    store.users[user.id] = user
    store.teams[team.id] = team
    store.memberships[membership.id] = membership
    # Every API-created Team owns exactly one Knowledge_Base; seed it so the real
    # submission auto-adds the Project's Paper as a KB_Node through the resolved
    # Team KB without a parallel create path.
    store.knowledge_bases[knowledge_base.id] = knowledge_base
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
    # The submission route auto-adds the Project's Paper to its Team KB, reaching
    # the EmbeddingService / EdgeBuilder seams; register deterministic fakes so
    # that staging runs DB-/network-free. reset_providers() clears them (and the
    # per-test agent/worker fakes) on teardown.
    providers.use_embedding_service(FakeEmbeddingService())
    providers.use_edge_builder(FakeEdgeBuilder())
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
    team_id, user_id = _seed_member(store)
    providers.use_agent_runner(FakeAgentRunner())
    providers.use_worker_pool(FakeWorkerPool())

    headers = bearer(create_access_token(user_id))
    async with _client() as client:
        submit = await client.post(
            f"/api/teams/{team_id}/projects",
            json={
                "name": "E2E Project",
                "source_ref": "arxiv:1234.5678",
                "repository_url": _REPO_URL,
            },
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
    team_id, user_id = _seed_member(store)
    rejection_reason = "Experiments require a GPU; too heavy for the CPU-only demo."
    providers.use_agent_runner(FakeAgentRunner(rejection_reason=rejection_reason))
    providers.use_worker_pool(FakeWorkerPool())

    headers = bearer(create_access_token(user_id))
    async with _client() as client:
        submit = await client.post(
            f"/api/teams/{team_id}/projects",
            json={
                "name": "E2E Project",
                "source_ref": "arxiv:9999.0000",
                "repository_url": _REPO_URL,
            },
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
async def test_failed_run_submits_advances_and_persists_a_failure_report(
    store: Store, queue: ExperimentQueue
) -> None:
    """An agent-error submission flows to ``failed`` + one Report, error surfaced.

    Black-box: POST a valid submission with the agent fake configured to return
    an ``error`` result (the agent could not complete — a malformed/incomplete
    analysis or a failed fix operation). Let the real pipeline run, then GET.
    Asserts the Project reached the ``failed`` terminal, that exactly one Report
    is persisted and returned with empty reproduced/not_reproduced and
    ``rejected_for_resources`` False, and that the ``error_message`` the
    orchestrator recorded is surfaced to the member through the retrieval GET
    (Req 2.5, 5.4, 16.1, 16.4). An error result carries no analysis, so no
    partial Experiment/ExperimentRun data is persisted.
    """
    team_id, user_id = _seed_member(store)
    agent_error = "Analysis was incomplete: no reproducible experiment config located."
    providers.use_agent_runner(FakeAgentRunner(error=agent_error))
    providers.use_worker_pool(FakeWorkerPool())

    headers = bearer(create_access_token(user_id))
    async with _client() as client:
        submit = await client.post(
            f"/api/teams/{team_id}/projects",
            json={
                "name": "E2E Project",
                "source_ref": "arxiv:1111.2222",
                "repository_url": _REPO_URL,
            },
            headers=headers,
        )
        assert submit.status_code == 201
        project_id = submit.json()["id"]

        await _drain_pipeline(queue)

        detail = await client.get(f"/api/projects/{project_id}", headers=headers)

    assert detail.status_code == 200
    payload = detail.json()

    # Status genuinely reached the ``failed`` terminal state (Req 2.5).
    assert payload["status"] == "failed"
    # The error message is surfaced on the Project detail GET (Req 5.4), carrying
    # the agent's reported cause.
    assert payload["error_message"] is not None
    assert agent_error in payload["error_message"]

    # Exactly one Report persisted (Req 16.1) and returned (Req 16.4).
    assert len(store.reports) == 1
    report = payload["report"]
    assert report is not None

    # A Project that failed before verification has no fixed runs, so both
    # reproduction lists are empty and it is not a resource rejection.
    assert report["reproduced"] == []
    assert report["not_reproduced"] == []
    assert report["rejected_for_resources"] is False
    assert report["rejection_reason"] is None

    # An agent-error result carries no analysis, so no partial success data was
    # persisted: no Experiments and no ExperimentRuns.
    assert store.experiments == {}
    assert store.runs == {}


@pytest.mark.anyio
async def test_cap_breach_run_submits_advances_and_persists_a_resource_rejection(
    store: Store, queue: ExperimentQueue
) -> None:
    """A per-experiment cap breach during ``fixing`` flows to ``rejected`` + one Report.

    Black-box guard for the PR #36 fix. POST a valid submission whose agent
    reports a ``config_found`` experiment, but drive the **real** ExperimentQueue
    with a :class:`~tests.fakes.FakeWorkerPool` whose ``cap_exceeded`` outcome
    trips the per-experiment cap on the baseline run while the Project is
    ``fixing``. The queue consumer moves the Project ``fixing → rejected`` and
    persists its one resource-rejection Report from its own session; with the PR
    #36 fix the orchestrator refreshes the Project after the baseline join, sees
    the terminal state, and short-circuits rather than carrying it on to
    ``verifying``/``completed``.

    Asserts the Project reached the ``rejected`` terminal, that exactly one
    Report is persisted and returned marked ``rejected_for_resources`` with a
    ``rejection_reason``, and — the behaviour PR #36 fixed — that verification
    never ran: no ``fixed``-variant ExperimentRun was ever enqueued (only the
    single breached ``baseline`` run exists). No xfail: this is a real passing
    assertion against current main (Req 13.4, 15.2, 16.1, 16.3).
    """
    team_id, user_id = _seed_member(store)
    providers.use_agent_runner(FakeAgentRunner())
    providers.use_worker_pool(FakeWorkerPool(cap_exceeded=True))

    headers = bearer(create_access_token(user_id))
    async with _client() as client:
        submit = await client.post(
            f"/api/teams/{team_id}/projects",
            json={
                "name": "E2E Project",
                "source_ref": "arxiv:3333.4444",
                "repository_url": _REPO_URL,
            },
            headers=headers,
        )
        assert submit.status_code == 201
        project_id = submit.json()["id"]

        await _drain_pipeline(queue)

        detail = await client.get(f"/api/projects/{project_id}", headers=headers)

    assert detail.status_code == 200
    payload = detail.json()

    # The cap breach drove the Project to the distinct ``rejected`` terminal
    # (Req 15.2) — not ``completed``: this is exactly the PR #36 fix.
    assert payload["status"] == "rejected"
    assert payload["rejection_reason"] is not None

    # Exactly one Report persisted (Req 16.1) and returned (Req 16.4), marked a
    # resource rejection carrying the reason (Req 16.3).
    assert len(store.reports) == 1
    report = payload["report"]
    assert report is not None
    assert report["rejected_for_resources"] is True
    assert report["rejection_reason"] is not None

    # Verification never ran: the cap breach ended the Project during ``fixing``,
    # so only the single breached ``baseline`` run exists and NO ``fixed`` run
    # was enqueued. This is the guard for the PR #36 behaviour (a stale post-join
    # read would otherwise have carried the Project on to ``verifying``, enqueued
    # ``fixed`` runs, and wrongly completed it).
    baseline_runs = [run for run in store.runs.values() if run.variant == "baseline"]
    fixed_runs = [run for run in store.runs.values() if run.variant == "fixed"]
    assert len(baseline_runs) == 1
    assert baseline_runs[0].status == "failed"
    assert fixed_runs == []


@pytest.mark.anyio
async def test_completed_run_with_a_genuine_non_reproduction_populates_not_reproduced(
    store: Store, queue: ExperimentQueue
) -> None:
    """A fixed run that never reproduces still completes with the experiment not-reproduced.

    Black-box exercise of the real verify retry loop under a *genuine* metric
    mismatch, using the additively-extended :class:`~tests.fakes.FakeWorkerPool`
    (baseline ``{"accuracy": 0.90}`` vs a fixed ``{"accuracy": 0.50}`` that is
    well outside the default relative tolerance and never drifts back). The gate
    mismatches on every attempt, so the agent-refix retry loop runs to
    exhaustion; per Req 14.4 the Project still reaches ``completed``, with the
    experiment recorded as not-reproduced rather than failing.

    Asserts the Project reached ``completed``, that exactly one Report lists the
    experiment id in ``not_reproduced`` (and nothing in ``reproduced``), and that
    multiple ``fixed`` ExperimentRuns were persisted — the initial fixed run plus
    one per retry — proving the retry loop actually ran rather than short-cutting
    (Req 14.2, 14.3, 14.4, 16.1, 16.4).
    """
    team_id, user_id = _seed_member(store)
    providers.use_agent_runner(FakeAgentRunner())
    # Baseline reproduces nothing: the fixed run reports a metric far outside the
    # default rtol and the single-entry sequence is reused on every retry, so the
    # experiment never reproduces and the loop burns the whole retry budget.
    providers.use_worker_pool(
        FakeWorkerPool(baseline_metrics={"accuracy": 0.90}, fixed_metrics=[{"accuracy": 0.50}])
    )

    headers = bearer(create_access_token(user_id))
    async with _client() as client:
        submit = await client.post(
            f"/api/teams/{team_id}/projects",
            json={
                "name": "E2E Project",
                "source_ref": "arxiv:5555.6666",
                "repository_url": _REPO_URL,
            },
            headers=headers,
        )
        assert submit.status_code == 201
        project_id = submit.json()["id"]

        await _drain_pipeline(queue)

        detail = await client.get(f"/api/projects/{project_id}", headers=headers)

    assert detail.status_code == 200
    payload = detail.json()

    # Retries exhausted without reproduction still completes (Req 14.4).
    assert payload["status"] == "completed"

    # Exactly one Report (Req 16.1), returned (Req 16.4), with the experiment in
    # not_reproduced and nothing reproduced.
    assert len(store.reports) == 1
    assert len(store.experiments) == 1
    experiment_id = next(iter(store.experiments))
    report = payload["report"]
    assert report is not None
    assert report["reproduced"] == []
    assert report["not_reproduced"] == [str(experiment_id)]
    assert report["rejected_for_resources"] is False

    # The retry loop genuinely ran: one baseline run plus the initial fixed run
    # and one fixed re-run per retry (DEFAULT_MAX_VERIFY_RETRIES), each persisted
    # with the worker's real non-reproducing metrics.
    baseline_runs = [run for run in store.runs.values() if run.variant == "baseline"]
    fixed_runs = [run for run in store.runs.values() if run.variant == "fixed"]
    assert len(baseline_runs) == 1
    assert len(fixed_runs) == 1 + DEFAULT_MAX_VERIFY_RETRIES
    assert all(run.metrics == {"accuracy": 0.50} for run in fixed_runs)
    assert all(run.status == "succeeded" for run in fixed_runs)


@pytest.mark.anyio
async def test_non_member_submit_is_forbidden(store: Store, queue: ExperimentQueue) -> None:
    """A non-member submitting to a team is rejected ``403`` by the real member guard.

    Black-box negative-auth: a resolved User who is *not* a member of the path
    team submits. The real :func:`app.deps.require_team_member` guard, driven
    through the predicate-aware e2e fake session's Membership lookup, rejects the
    call with ``403`` before any Project is created (Req 11.3).
    """
    team_id, _member_id = _seed_member(store)
    # A resolved but non-member User (own auth reference, no Membership row).
    outsider = make_user(name="Outsider", username="outsider")
    store.users[outsider.id] = outsider

    async with _client() as client:
        submit = await client.post(
            f"/api/teams/{team_id}/projects",
            json={
                "name": "E2E Project",
                "source_ref": "arxiv:7777.8888",
                "repository_url": _REPO_URL,
            },
            headers=bearer(create_access_token(outsider.id)),
        )

    assert submit.status_code == 403
    # No Project was created by the rejected submission.
    assert store.projects == {}


@pytest.mark.anyio
async def test_non_member_read_follows_project_visibility(
    store: Store, queue: ExperimentQueue
) -> None:
    """A non-member may read a ``public`` Project but not a ``private`` one.

    Black-box visibility guard through the real retrieval route. A non-member
    User reads two seeded Projects owned by the member's team: a ``private`` one
    (default visibility) yields ``403`` while a ``public`` one is readable (Req
    11.3, 11.4). The private read is refused by the real visibility check driven
    through the predicate-aware e2e fake session's Membership lookup.
    """
    team_id, member_id = _seed_member(store)
    outsider = make_user(name="Outsider", username="outsider")
    store.users[outsider.id] = outsider

    private_project = Project(
        name="private",
        team_id=team_id,
        paper_id=uuid4(),
        created_by_user_id=member_id,
        visibility="private",
    )
    public_project = Project(
        name="public",
        team_id=team_id,
        paper_id=uuid4(),
        created_by_user_id=member_id,
        visibility="public",
    )
    store.projects[private_project.id] = private_project
    store.projects[public_project.id] = public_project

    headers = bearer(create_access_token(outsider.id))
    async with _client() as client:
        private_read = await client.get(f"/api/projects/{private_project.id}", headers=headers)
        public_read = await client.get(f"/api/projects/{public_project.id}", headers=headers)

    # Non-member is refused the private Project (Req 11.3) ...
    assert private_read.status_code == 403
    # ... but may read the public one, seeing the discovery-safe subset (Req 11.4).
    assert public_read.status_code == 200
    public_payload = public_read.json()
    assert public_payload["status"] == "submitted"
    # Team-private operational diagnostics are withheld from the non-member.
    assert public_payload["report"] is None
    assert public_payload["error_message"] is None


@pytest.mark.anyio
async def test_minted_agent_token_validates_through_the_real_internal_route(
    store: Store, queue: ExperimentQueue
) -> None:
    """The orchestrator-minted agent token round-trips through the real internal gate.

    Proves mint and validate agree on key *and* value end to end. Run the real
    pipeline so the orchestrator mints ``project_metadata['agent_token']`` and
    persists an Experiment, then read that EXACT minted value back out of the
    persisted Project (never hand-set it) and drive the REAL
    ``POST /api/internal/experiments`` through the public ``/api`` surface:

    * the exact minted token + a declared Experiment → ``202`` with a run
      enqueued (the run is persisted ``queued``);
    * a wrong token → ``403``.

    This catches a key-name/value mismatch between
    :func:`app.pipeline.orchestrator._mint_agent_token` (writer) and
    :func:`app.routes.internal._resolve_project_token` (reader), which each half
    of the existing unit coverage only tests against a canned stand-in of the
    other (Req 17.2, 17.3, 17.4).
    """
    team_id, user_id = _seed_member(store)
    providers.use_agent_runner(FakeAgentRunner())
    providers.use_worker_pool(FakeWorkerPool())

    headers = bearer(create_access_token(user_id))
    async with _client() as client:
        submit = await client.post(
            f"/api/teams/{team_id}/projects",
            json={
                "name": "E2E Project",
                "source_ref": "arxiv:9191.9191",
                "repository_url": _REPO_URL,
            },
            headers=headers,
        )
        assert submit.status_code == 201
        project_id = submit.json()["id"]

        await _drain_pipeline(queue)

        # Read the EXACT minted token out of the persisted Project; do not set it.
        project = store.projects[UUID(project_id)]
        minted_token = project.project_metadata["agent_token"]
        assert isinstance(minted_token, str)
        assert minted_token

        # The orchestrator persisted exactly one declared Experiment for the run.
        assert len(store.experiments) == 1
        experiment_id = next(iter(store.experiments))

        runs_before = len(store.runs)

        accepted = await client.post(
            "/api/internal/experiments",
            json={
                "project_id": project_id,
                "experiment_id": str(experiment_id),
                "variant": "baseline",
            },
            headers={"X-Agent-Token": minted_token},
        )
        # Drain the run the internal route just enqueued on the real queue.
        await _drain_pipeline(queue)

        rejected = await client.post(
            "/api/internal/experiments",
            json={
                "project_id": project_id,
                "experiment_id": str(experiment_id),
                "variant": "baseline",
            },
            headers={"X-Agent-Token": "not-the-minted-token"},
        )

    # The exact minted token validated through the real gate: a run was enqueued
    # (Req 17.2, 17.3) — mint and validate agree on key and value.
    assert accepted.status_code == 202
    accepted_body = accepted.json()
    assert accepted_body["project_id"] == project_id
    assert accepted_body["experiment_id"] == str(experiment_id)
    assert UUID(accepted_body["run_id"]) in store.runs
    assert len(store.runs) == runs_before + 1

    # A wrong token is refused by the same real gate (Req 17.4).
    assert rejected.status_code == 403


@pytest.mark.anyio
async def test_unknown_project_id_after_pipeline_is_not_found(
    store: Store, queue: ExperimentQueue
) -> None:
    """A well-formed but unknown project id reads back as ``404`` (retrieval guard).

    Exercises the retrieval surface's not-found path through the public API with
    the same seeded member, confirming the black-box GET distinguishes an unknown
    id from a persisted one (Req 5.6).
    """
    team_id, user_id = _seed_member(store)
    headers = bearer(create_access_token(user_id))
    async with _client() as client:
        detail = await client.get(f"/api/projects/{uuid4()}", headers=headers)
    assert detail.status_code == 404
