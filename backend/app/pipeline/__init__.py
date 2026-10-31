"""Pipeline package: the Project reproduction orchestrator and its seams.

This package holds the logic that drives a :class:`~app.models.Project` through
its lifecycle: the pure status machine (:mod:`app.pipeline.status`), the
orchestrator, the serialized experiment queue, the agent/container/worker seams,
and the verification loop. Later tasks fill in the remaining modules; this task
contributes the status machine.
"""
