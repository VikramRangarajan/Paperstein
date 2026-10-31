"""Unit test for the experiment-run enqueue seam.

The internal-route tests substitute :func:`app.pipeline.enqueue.enqueue_experiment_run`
to assert it is invoked on a valid submission; this test exercises the real stub
body directly so the no-op default is covered. When the real ExperimentQueue
replaces the stub (Task 14) this test is updated alongside it.
"""

from uuid import uuid4

from app.pipeline.enqueue import enqueue_experiment_run


def test_enqueue_experiment_run_is_a_noop_stub() -> None:
    # The default seam performs no work and returns ``None`` for any experiment id/variant.
    assert enqueue_experiment_run(uuid4(), "baseline") is None
