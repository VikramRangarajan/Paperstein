"""The pure per-metric relative-tolerance comparison for verification.

An Experiment is *reproduced* when its ``fixed`` ExperimentRun matches its
``baseline`` counterpart within a relative tolerance on every compared metric
(Req 14.2). :func:`reproduced` encodes exactly that predicate as a small, pure
function over two metric mappings (each a ``name -> value`` map, mirroring the
``metrics`` shape persisted on :class:`~app.models.ExperimentRun`).

The real verification loop (Task 15.3) owns re-running experiments, retries, and
status transitions; this module is only the comparison it delegates to, so it is
side-effect free: no DB, no I/O, no mutation of its arguments.

Set-handling contract (not pinned by design.md beyond "every compared metric",
so documented here): metrics are compared over the keys present in **both**
mappings — the comparable metrics. Keys unique to one side are ignored rather
than treated as failures, since there is no counterpart to compare them against.
When there are no comparable metrics the result is :data:`True` ("nothing failed
to reproduce"), making the function total and well-defined on empty input.
"""

from collections.abc import Mapping

DEFAULT_RTOL = 0.02
"""Default relative tolerance for the per-metric comparison (Req 14.2)."""


def reproduced(
    metrics_fixed: Mapping[str, float],
    metrics_baseline: Mapping[str, float],
    rtol: float = DEFAULT_RTOL,
) -> bool:
    """Return whether the fixed metrics reproduce the baseline within ``rtol``.

    Pure per-metric predicate (Req 14.2): returns :data:`True` if and only if
    every *comparable* metric satisfies
    ``abs(fixed - baseline) <= rtol * abs(baseline)``. Comparable metrics are the
    keys present in both ``metrics_fixed`` and ``metrics_baseline``; keys unique
    to one side are ignored. With no comparable metrics the result is
    :data:`True`.

    The bound uses ``abs(baseline)``, so it handles negative values naturally and
    collapses to an exact-match requirement when ``baseline`` is ``0`` (the
    allowed deviation ``rtol * 0`` is ``0``). ``rtol`` is the configurable
    relative tolerance, defaulting to :data:`DEFAULT_RTOL`.
    """
    return all(
        abs(metrics_fixed[name] - baseline) <= rtol * abs(baseline)
        for name, baseline in metrics_baseline.items()
        if name in metrics_fixed
    )
