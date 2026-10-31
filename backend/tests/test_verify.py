"""Unit tests for ``app.pipeline.verify``: the per-metric reproduced predicate.

These are plain pure-function tests (no database, no I/O) exercising
:func:`~app.pipeline.verify.reproduced` directly, mirroring the pure-logic style
of ``test_status.py``. They cover exact matches, within/just-outside tolerance,
the zero-baseline exact-match collapse, negative values, a custom ``rtol``,
multi-metric failure, and the set-handling contract (comparison ranges over the
baseline's keys, a baseline metric missing from the fixed run is not reproduced,
fixed-only metrics are ignored, and the empty-baseline case).
"""

from hypothesis import given, settings
from hypothesis import strategies as st

from app.pipeline import verify
from app.pipeline.verify import DEFAULT_RTOL, reproduced


def test_default_rtol_is_two_percent() -> None:
    assert DEFAULT_RTOL == 0.02


def test_exact_match_reproduces() -> None:
    metrics = {"accuracy": 0.9, "loss": 0.1}
    assert reproduced(metrics, metrics) is True


def test_within_tolerance_reproduces() -> None:
    # 100 vs 101 is a 1% deviation, inside the default 2% tolerance.
    assert reproduced({"score": 101.0}, {"score": 100.0}) is True


def test_at_tolerance_boundary_reproduces() -> None:
    # Exactly 2% deviation: the inclusive ``<=`` bound still reproduces.
    assert reproduced({"score": 102.0}, {"score": 100.0}) is True


def test_just_outside_tolerance_does_not_reproduce() -> None:
    # 100 vs 103 is a 3% deviation, outside the default 2% tolerance.
    assert reproduced({"score": 103.0}, {"score": 100.0}) is False


def test_zero_baseline_requires_exact_match() -> None:
    # rtol * abs(0) == 0, so only an exact fixed value is within tolerance.
    assert reproduced({"score": 0.0}, {"score": 0.0}) is True
    assert reproduced({"score": 0.001}, {"score": 0.0}) is False


def test_negative_values_use_absolute_value() -> None:
    # abs(baseline) handles the sign: -100 vs -101 is a 1% deviation.
    assert reproduced({"score": -101.0}, {"score": -100.0}) is True
    assert reproduced({"score": -103.0}, {"score": -100.0}) is False


def test_custom_rtol_widens_the_tolerance() -> None:
    # A 5% deviation fails the default but passes a 10% rtol.
    assert reproduced({"score": 105.0}, {"score": 100.0}) is False
    assert reproduced({"score": 105.0}, {"score": 100.0}, rtol=0.1) is True


def test_one_failing_metric_fails_the_whole_comparison() -> None:
    fixed = {"accuracy": 0.90, "loss": 0.50}
    baseline = {"accuracy": 0.90, "loss": 0.10}
    assert reproduced(fixed, baseline) is False


def test_fixed_only_metric_is_ignored() -> None:
    # ``extra`` exists only in fixed, so it has no baseline counterpart and is
    # ignored; the one shared, in-tolerance metric drives the True result.
    fixed = {"shared": 100.0, "extra": 999.0}
    baseline = {"shared": 101.0}
    assert reproduced(fixed, baseline) is True


def test_baseline_metric_missing_from_fixed_does_not_reproduce() -> None:
    # ``missing`` is recorded by the baseline but absent from the fixed run: a
    # non-reproduction, returned as False without raising KeyError.
    fixed = {"shared": 100.0}
    baseline = {"shared": 101.0, "missing": -999.0}
    assert reproduced(fixed, baseline) is False


def test_empty_baseline_reproduces() -> None:
    # all(...) over no baseline metrics is True; a fixed-only metric is ignored.
    assert reproduced({}, {}) is True
    assert reproduced({"only_fixed": 1.0}, {}) is True


def test_verify_module_exports_are_consistent() -> None:
    assert verify.reproduced is reproduced
    assert verify.DEFAULT_RTOL is DEFAULT_RTOL


# --- Property-based test -----------------------------------------------------

# Bounded, finite floats: NaN/inf are excluded because they make the ``<=``
# relative-tolerance comparison meaningless (NaN is unordered; inf arithmetic
# yields NaN for ``inf - inf``), so the reproduced predicate is only
# well-defined on finite magnitudes. The magnitude bound keeps the arithmetic
# well-conditioned while still covering zero, positive, and negative baselines.
_metric_values = st.floats(
    allow_nan=False,
    allow_infinity=False,
    min_value=-1e9,
    max_value=1e9,
)
# A small shared key universe forces overlapping, disjoint, and missing keys to
# arise across the baseline and fixed maps rather than being astronomically rare.
_metric_names = st.sampled_from(["accuracy", "loss", "f1", "score", "extra", "missing"])
_metric_maps = st.dictionaries(_metric_names, _metric_values, max_size=6)
# Non-negative relative tolerance, including 0 (exact-match required).
_rtols = st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=10.0)


def _oracle(
    metrics_fixed: dict[str, float],
    metrics_baseline: dict[str, float],
    rtol: float,
) -> bool:
    """Independent reimplementation of the reproduced iff condition.

    Encodes the REAL production contract in a deliberately different shape from
    the production ``all(...)`` generator, so a shared transcription or
    mental-model slip would surface as a disagreement rather than being copied:

    1. every baseline key must appear in fixed, checked up front via set
       containment (``set(baseline) <= set(fixed)``); a baseline-only key means
       not reproduced; fixed-only keys never enter this check, so they are
       ignored;
    2. then an explicit short-circuiting loop compares each baseline metric,
       computing the absolute difference and the allowed deviation as separate
       named quantities and returning :data:`False` on the first violation;
    3. an empty baseline skips both the set check (``set() <= anything``) and the
       loop, so the function returns :data:`True` vacuously.
    """
    if not set(metrics_baseline.keys()) <= set(metrics_fixed.keys()):
        return False
    for name, baseline_value in metrics_baseline.items():
        difference = abs(metrics_fixed[name] - baseline_value)
        allowed = rtol * abs(baseline_value)
        if difference > allowed:
            return False
    return True


# Feature: backend-systems-design, Property 5: Reproduced flag matches the
# per-metric relative-tolerance comparison
@settings(max_examples=200)
@given(fixed=_metric_maps, baseline=_metric_maps, rtol=_rtols)
def test_reproduced_matches_per_metric_relative_tolerance_oracle(
    fixed: dict[str, float],
    baseline: dict[str, float],
    rtol: float,
) -> None:
    """``reproduced`` agrees with the independent iff oracle on every input.

    This exercises overlapping/disjoint/missing keys, zero baselines (tolerance
    collapses to exact match), negative values (``abs`` handles sign),
    baseline-only keys (=> False), fixed-only keys (ignored), the empty baseline
    (=> True), and ``rtol == 0`` (exact match required), all drawn from the
    strategies above.
    """
    assert reproduced(fixed, baseline, rtol) == _oracle(fixed, baseline, rtol)
