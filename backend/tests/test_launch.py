"""Unit test for the pipeline-launch seam.

The route tests substitute :func:`app.pipeline.launch.launch_pipeline` to assert
it is invoked on a successful submission; this test exercises the real stub body
directly so the no-op default is covered. When the real orchestrator replaces
the stub (Task 15) this test is updated alongside it.
"""

from uuid import uuid4

from app.pipeline.launch import launch_pipeline


def test_launch_pipeline_is_a_noop_stub() -> None:
    # The default seam performs no work and returns ``None`` for any project id.
    assert launch_pipeline(uuid4()) is None
