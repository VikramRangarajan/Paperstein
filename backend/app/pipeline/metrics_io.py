"""Shared, pure helpers for reading experiment metrics and log tails.

Both :class:`~app.pipeline.cpu_worker.SubprocessWorkerPool` and
:class:`~app.pipeline.skypilot_worker.SkyPilotWorkerPool` turn a finished
experiment into an :class:`~app.pipeline.containers.ExperimentOutcome` the same
way: parse a ``name -> number`` metrics JSON the experiment wrote, and carry a
short tail of the per-run log file inline. Those two concerns are small, pure,
and identical regardless of *where* the experiment ran (a local subprocess or a
remote SkyPilot node), so they live here once rather than being duplicated per
pool. The metrics validation in particular is the single source of truth for
what counts as a valid metric (a JSON object of real numbers, booleans
rejected), so both pools reject a malformed metrics file identically.

Both functions are pure except for the single file read they each perform, and
neither raises for a missing log tail — a tail is only a convenience, so an
unreadable log yields ``None`` rather than failing the whole outcome.
"""

from __future__ import annotations

import json
from pathlib import Path

DEFAULT_LOG_TAIL_LINES: int = 50
"""How many trailing lines of a per-run log file to carry inline as ``log_tail``."""


def read_metrics(metrics_path: Path) -> dict[str, float]:
    """Read and validate the experiment's metrics file at ``metrics_path``.

    Reads the file and returns the parsed ``name -> number`` map. Raises
    ``ValueError`` when the file is missing, is not valid JSON, is not a JSON
    object, or holds a non-numeric value, so the caller records an ordinary run
    failure (never a resource rejection). Booleans are rejected even though they
    are ``int`` in Python, since a metric is a measured number. This is the
    single validation shared by every worker pool, so a malformed metrics file
    is rejected identically no matter where the experiment ran.
    """
    try:
        raw = metrics_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"metrics file {metrics_path.name!r} was not written") from exc
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"metrics file {metrics_path.name!r} is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"metrics file {metrics_path.name!r} must be a JSON object")
    metrics: dict[str, float] = {}
    for name, value in parsed.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"metric {name!r} is not a number")
        metrics[name] = float(value)
    return metrics


def log_tail(log_path: Path, *, lines: int = DEFAULT_LOG_TAIL_LINES) -> str | None:
    """Return the last ``lines`` lines of ``log_path`` as a string.

    A short convenience tail carried inline on an
    :class:`~app.pipeline.containers.ExperimentOutcome`; the full log stays on
    disk at ``log_path`` for the agent to grep later. Returns ``None`` when the
    log file could not be read, since the tail is only a convenience and must
    never fail the outcome.
    """
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return "\n".join(text.splitlines()[-lines:])


__all__ = ["DEFAULT_LOG_TAIL_LINES", "log_tail", "read_metrics"]
