"""End-to-end CPU pipeline test: real orchestrator + queue + real subprocess worker.

This is the companion to :mod:`tests.test_e2e_pipeline`, but it swaps the canned
:class:`~tests.fakes.FakeWorkerPool` for the **real**
:class:`~app.pipeline.cpu_worker.SubprocessWorkerPool` running a **real** CPU
experiment. It proves the whole reproduce-and-verify loop runs on actual
executed code, not canned metrics: a submission flows through the real
orchestrator DAG, the real serialized :class:`~app.pipeline.queue.ExperimentQueue`,
and the real subprocess worker.

Crucially, it drives the worker through the **run-spec contract** rather than the
default argv contract: every enqueued run carries a :class:`~app.models.RunSpec`
whose ``setup`` + ``run`` shell lines prepare the environment and run a tiny
numerical experiment (the Basel sum ``sum 1/n^2 -> pi^2/6``) that writes its
``abs_error`` to the spec's ``metrics_path``. The orchestrator's enqueue seam is
wrapped (via ``monkeypatch``) so each baseline/fixed run is created with that
RunSpec, so the real worker genuinely executes ``setup`` then ``run`` as shell
commands and reproduces over the resulting metrics. Both the ``baseline`` and
``fixed`` variants compute the same stable value, so the ``fixed`` run reproduces
the ``baseline`` within tolerance and the Project reaches ``completed`` with the
experiment reproduced — and each run carries a per-run log FILE reference.

Only the coding agent (:class:`~tests.fakes.FakeAgentRunner`) and the database
(:mod:`tests.e2e_support`) are faked; the worker pool, queue, orchestrator,
status machine, verify gate, and report persistence are the real code under
test. The fake agent declares one ``config_found`` experiment so the real
baseline/fixed runs are enqueued and executed by the real worker. The queue's
fixed repo-mount path (:data:`app.pipeline.queue._REPO_MOUNT`) is pointed at a
temp fixture directory holding the experiment script, exercising the real
queue→pool ``repo_dir`` plumbing against runnable code.
"""

from __future__ import annotations

import tempfile
from collections.abc import AsyncGenerator, Generator
from pathlib import Path
from uuid import UUID

import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.db import get_session
from app.main import app
from app.models import ExperimentRun, Knowledge_Base, Membership, RunSpec, RunVariant, Team
from app.pipeline import launch, orchestrator, providers
from app.pipeline import queue as queue_module
from app.pipeline.cpu_worker import SubprocessWorkerPool
from app.pipeline.enqueue import enqueue_experiment_run
from app.pipeline.queue import ExperimentQueue
from app.security import create_access_token
from tests.auth_helpers import bearer, make_user
from tests.e2e_support import FakeSession, FakeSessionFactory, Store
from tests.fakes import FakeAgentRunner, FakeEdgeBuilder, FakeEmbeddingService

_USERNAME = "cpu-e2e-member"
_REPO_URL = "https://github.com/acme/demo"

# A real, deterministic, sub-second CPU experiment following the worker's
# metrics contract: it computes the Basel sum (sum 1/n^2, converging to pi^2/6)
# and writes its absolute error vs the true value to the path given as argv.
# Both variants compute the same stable value, so the fixed run reproduces the
# baseline within tolerance. The run-spec ``run`` line invokes this script.
_EXPERIMENT_SOURCE = """\
import json
import math
import sys

total = 0.0
for n in range(1, 100_001):
    total += 1.0 / (n * n)
true_value = math.pi ** 2 / 6
json.dump({"abs_error": abs(total - true_value)}, open(sys.argv[1], "w"))
"""

# The agent-owned workload the test attaches to every run: a setup line that
# announces itself (so the per-run log is non-empty and grep-able) and a run line
# that executes the Basel-sum script, writing metrics to ``results/metrics.json``.
_METRICS_PATH = "results/metrics.json"


def _basel_run_spec() -> RunSpec:
    """Build the RunSpec that runs the Basel-sum experiment via shell lines."""
    return RunSpec(
        setup=["echo preparing-basel-experiment", "mkdir -p results"],
        run=[f"python basel.py {_METRICS_PATH}"],
        metrics_path=_METRICS_PATH,
    )


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _seed_member(store: Store) -> tuple[UUID, UUID]:
    """Seed a User + Team + Membership + KB so the submission authorises and stages."""
    user = make_user(name="CPU E2E Member", username=_USERNAME)
    team = Team(name="CPU E2E Team")
    membership = Membership(user_id=user.id, team_id=team.id, role="member")
    knowledge_base = Knowledge_Base(team_id=team.id)
    store.users[user.id] = user
    store.teams[team.id] = team
    store.memberships[membership.id] = membership
    store.knowledge_bases[knowledge_base.id] = knowledge_base
    return team.id, user.id


@pytest.fixture
def run_spec_enqueue(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wrap the orchestrator's enqueue seam so every run carries the Basel RunSpec.

    The orchestrator enqueues baseline and fixed runs through
    :func:`app.pipeline.enqueue.enqueue_experiment_run`; wrapping that call to
    pass ``run_spec=_basel_run_spec()`` makes the real worker execute the
    run-spec (``setup`` + ``run`` shell) contract for every run end to end,
    without changing production code. The real enqueue is still used — only the
    ``run_spec`` argument is injected.
    """

    async def _with_run_spec(
        experiment_id: UUID, variant: RunVariant, session: AsyncSession
    ) -> ExperimentRun:
        return await enqueue_experiment_run(
            experiment_id, variant, session, run_spec=_basel_run_spec()
        )

    monkeypatch.setattr(orchestrator, "enqueue_experiment_run", _with_run_spec)


@pytest.fixture
def fixture_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Write the runnable experiment script and point the queue's repo mount at it.

    The real queue hands the worker pool its fixed ``_REPO_MOUNT`` path as the
    run's ``repo_dir``; monkeypatching it to this temp directory exercises the
    real queue→pool ``repo_dir`` plumbing against a directory that actually holds
    a runnable ``basel.py`` (invoked by the RunSpec's ``run`` line).
    """
    (tmp_path / "basel.py").write_text(_EXPERIMENT_SOURCE, encoding="utf-8")
    monkeypatch.setattr(queue_module, "_REPO_MOUNT", tmp_path)
    return tmp_path


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Generator[Store]:
    """Build the shared in-memory store and point every DB seam at it."""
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

    Registers the **real** :class:`~app.pipeline.cpu_worker.SubprocessWorkerPool`
    as the worker-pool seam, so each experiment run executes as a real local
    subprocess, plus the deterministic KB fakes the submission's auto-KB-add
    needs. Resets the providers and drains the consumer on teardown.
    """
    queue = ExperimentQueue(session_factory=db.get_session_factory)
    queue.start()
    providers.use_experiment_queue(queue)
    providers.use_worker_pool(SubprocessWorkerPool())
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
    transport = httpx2.ASGITransport(app=app)
    return httpx2.AsyncClient(transport=transport, base_url="http://testserver")


async def _drain_pipeline(queue: ExperimentQueue) -> None:
    """Deterministically wait for the fire-and-forget pipeline + queue to finish."""
    while launch._tasks:
        await next(iter(launch._tasks))
    await queue.join()


@pytest.mark.anyio
async def test_cpu_experiment_runs_for_real_and_reproduces(
    store: Store, queue: ExperimentQueue, fixture_repo: Path, run_spec_enqueue: None
) -> None:
    """A submission reproduces end to end over metrics from a real run-spec subprocess.

    Black-box: POST a submission, let the real pipeline run the real
    SubprocessWorkerPool against the fixture repo via the run-spec (setup + run
    shell) contract, then GET the project. The baseline and fixed runs both run
    the RunSpec's ``setup`` (``echo`` + ``mkdir``) then ``run`` (``python
    basel.py``) lines, writing a real ``abs_error`` metric to the spec's
    ``metrics_path``; the fixed run reproduces the baseline within tolerance, so
    the Project reaches ``completed`` with the experiment reproduced and a single
    Report. Asserts the runs carry the worker's real computed metrics (a small,
    equal ``abs_error``) and a per-run log FILE reference, proving genuine
    run-spec execution rather than canned values.
    """
    team_id, user_id = _seed_member(store)
    providers.use_agent_runner(FakeAgentRunner())

    headers = bearer(create_access_token(user_id))
    async with _client() as client:
        submit = await client.post(
            f"/api/teams/{team_id}/projects",
            json={
                "name": "Basel sum reproduction",
                "source_ref": "arxiv:1234.5678",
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

    # The Project reached ``completed`` over real, executed metrics.
    assert payload["status"] == "completed"

    # Exactly one Report, listing the one experiment as reproduced.
    assert len(store.reports) == 1
    assert len(store.experiments) == 1
    experiment_id = next(iter(store.experiments))
    report = payload["report"]
    assert report is not None
    assert report["reproduced"] == [str(experiment_id)]
    assert report["not_reproduced"] == []
    assert report["rejected_for_resources"] is False

    # The real worker executed one baseline and one fixed run, both succeeded,
    # and both carry a genuine computed ``abs_error`` (small and equal, since the
    # two variants compute the same stable sum). This is the proof the metrics
    # came from a real subprocess, not a canned fake.
    baseline_runs = [run for run in store.runs.values() if run.variant == "baseline"]
    fixed_runs = [run for run in store.runs.values() if run.variant == "fixed"]
    assert len(baseline_runs) == 1
    assert len(fixed_runs) == 1
    assert baseline_runs[0].status == "succeeded"
    assert fixed_runs[0].status == "succeeded"
    assert "abs_error" in baseline_runs[0].metrics
    assert baseline_runs[0].metrics["abs_error"] < 1e-3
    assert fixed_runs[0].metrics == baseline_runs[0].metrics

    # Every run carried the agent-owned run-spec and the worker wrote a per-run
    # log FILE whose path was persisted as the run's artifact_ref.
    assert baseline_runs[0].run_spec == _basel_run_spec().model_dump()
    assert baseline_runs[0].artifact_ref is not None
    log_path = Path(baseline_runs[0].artifact_ref)
    assert log_path.is_file()
    assert "preparing-basel-experiment" in log_path.read_text(encoding="utf-8")


@pytest.mark.anyio
async def test_cpu_experiment_crash_is_an_ordinary_failure_not_a_rejection(
    store: Store, queue: ExperimentQueue, run_spec_enqueue: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A baseline run whose experiment crashes is an ordinary failure, not a rejection.

    Points the queue's repo mount at a directory with **no** ``basel.py``, so the
    real worker's run-spec ``run`` line (``python basel.py ...``) exits non-zero
    and the pool reports an ordinary ``failed`` outcome (``cap_exceeded`` False —
    not a resource rejection). The baseline run is persisted ``failed`` with empty
    metrics and the Project still completes (Req 14.4) — crucially **never**
    ``rejected``, since a crash is a failure, not a capability gap. (An empty
    baseline metric map is vacuously reproduced by ``verify.reproduced``, which is
    an orthogonal edge case this test does not assert on.)
    """
    team_id, user_id = _seed_member(store)
    providers.use_agent_runner(FakeAgentRunner())

    # A directory with no basel.py: the run-spec's run line fails to exec it.
    with tempfile.TemporaryDirectory() as empty:
        monkeypatch.setattr(queue_module, "_REPO_MOUNT", Path(empty))

        headers = bearer(create_access_token(user_id))
        async with _client() as client:
            submit = await client.post(
                f"/api/teams/{team_id}/projects",
                json={
                    "name": "Crashing experiment",
                    "source_ref": "arxiv:2222.3333",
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

    # A crash is an ordinary failure, not a capability rejection: the Project is
    # not ``rejected``. The baseline run failed with empty metrics; per
    # ``verify.reproduced`` an empty baseline map is vacuously reproduced, so the
    # gate records the experiment as reproduced and the Project still completes
    # (Req 14.4). The point of this test is the status, not that split: a crash
    # must never be a resource rejection.
    assert payload["status"] == "completed"
    assert len(store.experiments) == 1
    report = payload["report"]
    assert report is not None
    assert report["rejected_for_resources"] is False
    assert report["rejection_reason"] is None

    # The real worker ran a baseline run that failed with empty metrics (the
    # subprocess could not exec a missing experiment.py).
    baseline_runs = [run for run in store.runs.values() if run.variant == "baseline"]
    assert len(baseline_runs) == 1
    assert baseline_runs[0].status == "failed"
    assert baseline_runs[0].metrics == {}
