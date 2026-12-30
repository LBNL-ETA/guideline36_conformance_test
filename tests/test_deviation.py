"""Unit tests for ``src/viz/utils/deviation.py``.

Covers the edge cases Tim called out on PR #64 plus the ones the module's
internals say they handle: inequality-string parsing with literal display,
blank / ``"nan"`` expected cells standing in for ANY, zero-duration steps,
boundary-slop timestamps for the "conditions met" row pick, explicit-label
vs time-window lookup in ``_expected_from_csv``, missing Tolerance column,
init-step rendering, and the old-format Excel fallback path.

Does NOT cover ``=LAST`` / ``=ANY`` / reference-expression evaluation: in
the new-format CSVs the runner pre-resolves those before writing, and the
viz never re-evaluates them (see ``MEMORY.md`` ->
``project_expected_values_pre_resolved.md``). The one-line old-format
``=LAST`` / ``=expr`` branch IS exercised to confirm it stays a "see test
script" note.
"""

from __future__ import annotations

import math
from typing import Optional

import pandas as pd
import pytest

from viz.data.run import StepWindow

# Aliased: pytest's collector treats any ``Test*`` name imported into a test
# module as a potential test class, which TestScript isn't.
from viz.data.script import TestScript as _TestScript
from viz.utils.deviation import (
    _INEQ_RE,
    _actual_at_end,
    _compare,
    _compare_inequality,
    _expected_from_csv,
    _strip_operator,
    per_step_deviation,
)


# --------------------------------------------------------------------------
# Test fixtures / helpers
# --------------------------------------------------------------------------


class _StubRun:
    """Minimal replacement for ``RunHandle`` — ``per_step_deviation`` only
    touches ``load_values`` and ``load_expected_values``."""

    def __init__(
        self,
        values: pd.DataFrame,
        expected_values: Optional[pd.DataFrame] = None,
    ):
        self._values = values
        self._expected = expected_values

    def load_values(self) -> pd.DataFrame:
        return self._values

    def load_expected_values(self) -> Optional[pd.DataFrame]:
        return self._expected


def _window(
    step: int,
    label: str,
    t_start: float,
    t_end: float,
    checked: bool = True,
) -> StepWindow:
    return StepWindow(
        step_number=step,
        label=label,
        t_start=float(t_start),
        t_end=float(t_end),
        passed=None,
        checked=checked,
    )


def _script(
    step_labels: list[str],
    outputs: dict,
    tolerances: Optional[dict] = None,
) -> _TestScript:
    """Build a minimal TestScript. ``outputs`` is ``{step_label: {name: cell}}``
    — the "cell" may be a number or any of the string forms (``"ANY"``,
    ``"=LAST(...)"``, ``">=70"``, ...) the runner might produce."""
    outputs_df = pd.DataFrame.from_dict(outputs, orient="index")
    return _TestScript(
        step_labels=step_labels,
        inputs=pd.DataFrame(),
        outputs=outputs_df,
        conditions=pd.DataFrame(),
        tolerances=tolerances or {},
    )


def _as_py(v):
    """Unwrap a numpy scalar to its Python equivalent; leave ``None`` alone.

    ``DataFrame.iloc[0]["passed"]`` returns ``np.True_`` / ``np.False_`` for
    bool-dtype columns, and those don't pass ``is True`` / ``is False``
    identity checks. This helper lets the assertions stay readable
    (``assert _as_py(row["passed"]) is True``) without sprinkling
    ``bool(...)`` calls through the tests."""
    if v is None:
        return None
    if hasattr(v, "item"):
        return v.item()
    return v


def _new_format_expected(
    step_rows: list[tuple[str, int, float, dict]],
) -> pd.DataFrame:
    """Build a new-format expected_values DataFrame.

    ``step_rows`` is a list of ``(test_block, test_step, time, {name: cell})``.
    The frame carries one row per step — enough to exercise the explicit-label
    lookup path in ``_expected_from_csv``.
    """
    rows = []
    for block, step, t, cells in step_rows:
        rows.append({"time": t, "test_block": block, "test_step": step, **cells})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------
# Inequality handling — PR #64 comment 4
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ineq, actual, tol, should_pass",
    [
        (">=70", 72.0, 0.5, True),   # clearly above
        (">=70", 68.0, 0.5, False),  # clearly below the (thresh - tol) band
        (">=70", 69.5, 0.5, True),   # at boundary (thresh - tol)
        (">=70", 69.4, 0.5, False),  # just outside the tolerance
        ("<=100", 99.0, 0.5, True),
        ("<=100", 101.0, 0.5, False),
        ("<=100", 100.5, 0.5, True),  # at upper tolerance boundary
        (">5", 5.0, 0.0, False),      # strict, equal fails
        (">5", 5.1, 0.0, True),
        ("<10", 10.0, 0.0, False),
        ("<10", 9.9, 0.0, True),
    ],
)
def test_inequality_passfail(ineq, actual, tol, should_pass):
    """Each operator form with its tolerance geometry."""
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [actual, actual]})
    expected = _new_format_expected([("A", 1, 10.0, {"y1": ineq})])
    run = _StubRun(values, expected)
    script = _script(["A1"], {"A1": {"y1": ineq}}, {"y1": tol})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert _as_py(row["passed"]) is should_pass
    assert row["expected"] == ineq  # literal inequality string preserved
    assert row["note"].startswith("inequality")


def test_inequality_whitespace_tolerated():
    """``" >= 70 "`` still parses as an inequality (``_INEQ_RE`` allows slop)."""
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [72.0, 72.0]})
    expected = _new_format_expected([("A", 1, 10.0, {"y1": "  >= 70  "})])
    run = _StubRun(values, expected)
    script = _script(["A1"], {"A1": {"y1": ">=70"}}, {"y1": 0.5})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert _as_py(row["passed"]) is True
    # The display preserves the stripped original (we use ``csv_raw.strip()``).
    assert row["expected"] == ">= 70"


def test_inequality_deviation_uses_threshold():
    """``expected`` is a string, but ``deviation`` is still ``actual − threshold``.
    This is the regression the feedback flagged: the cell can't go blank
    just because we show the operator."""
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [72.0, 72.0]})
    expected = _new_format_expected([("A", 1, 10.0, {"y1": ">=70"})])
    run = _StubRun(values, expected)
    script = _script(["A1"], {"A1": {"y1": ">=70"}}, {"y1": 1.0})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert row["expected"] == ">=70"
    assert row["deviation"] == pytest.approx(2.0)      # 72 − 70
    assert row["normalized"] == pytest.approx(2.0)     # |2| / tol(1.0)


# --------------------------------------------------------------------------
# ANY / blank / "nan" handling
# --------------------------------------------------------------------------


@pytest.mark.parametrize("cell", ["nan", "", None, float("nan")])
def test_any_marker_variants(cell):
    """Every "no expected value" marker the runner might write turns into
    the same ANY pass with ``expected = None``."""
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [42.0, 42.0]})
    expected = _new_format_expected([("A", 1, 10.0, {"y1": cell})])
    run = _StubRun(values, expected)
    script = _script(["A1"], {"A1": {"y1": cell}}, {"y1": 0.5})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert _as_py(row["passed"]) is True
    assert row["note"] == "expected = ANY"
    assert row["expected"] is None
    assert row["deviation"] is None
    assert row["normalized"] is None


# --------------------------------------------------------------------------
# Normal numeric pass/fail
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "actual, expected, tol, should_pass",
    [
        (70.0, 70.3, 0.5, True),
        (70.0, 71.5, 0.5, False),
        (70.0, 70.0, 0.0, True),
        (70.0, 70.1, 0.0, False),
        (70.5, 70.0, 0.5, True),   # at tolerance boundary
    ],
)
def test_numeric_passfail(actual, expected, tol, should_pass):
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [actual, actual]})
    exp = _new_format_expected([("A", 1, 10.0, {"y1": expected})])
    run = _StubRun(values, exp)
    script = _script(["A1"], {"A1": {"y1": expected}}, {"y1": tol})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert _as_py(row["passed"]) is should_pass
    assert row["expected"] == pytest.approx(expected)
    assert row["deviation"] == pytest.approx(actual - expected)


# --------------------------------------------------------------------------
# Init step: checked=False
# --------------------------------------------------------------------------


def test_init_step_strips_operator_for_display():
    """For a not-checked init step the display shows the bare threshold
    (not the inequality), and ``passed`` is None regardless of actual."""
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [68.0, 68.0]})
    expected = _new_format_expected([("A", 1, 10.0, {"y1": ">=70"})])
    run = _StubRun(values, expected)
    script = _script(["A1"], {"A1": {"y1": ">=70"}}, {"y1": 0.5})
    windows = [_window(2, "A1", 0.0, 10.0, checked=False)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert row["passed"] is None
    assert row["note"] == "not checked (init step)"
    assert row["expected"] == pytest.approx(70.0)


def test_init_step_numeric_expected():
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [5.0, 5.0]})
    expected = _new_format_expected([("A", 1, 10.0, {"y1": 5.0})])
    run = _StubRun(values, expected)
    script = _script(["A1"], {"A1": {"y1": 5.0}}, {"y1": 0.1})
    windows = [_window(2, "A1", 0.0, 10.0, checked=False)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert row["passed"] is None
    assert row["note"] == "not checked (init step)"
    assert row["expected"] == pytest.approx(5.0)


# --------------------------------------------------------------------------
# _actual_at_end / _canonical_row_index — boundary-row selection
# --------------------------------------------------------------------------


def test_actual_at_end_single_row():
    """Degenerate 1-row subset — just return it."""
    values = pd.DataFrame({"time": [0.0], "y1": [1.0]})
    assert _actual_at_end(values, 0.0)["y1"] == 1.0


def test_actual_at_end_two_row_group_picks_last():
    """Final step of a run has no next-step init row, so the boundary is
    two rows and the "conditions met" row is the last one."""
    values = pd.DataFrame(
        {
            "time": [0.0, 10.0, 10.0 + 1e-7],
            "y1": [1.0, 2.0, 3.0],
        }
    )
    # subset (time <= 10 + 1e-6) keeps all three rows; boundary group is
    # the last two (gap < 1s between them), so the picked row is n − 1.
    assert _actual_at_end(values, 10.0)["y1"] == 3.0


def test_actual_at_end_three_row_group_picks_middle():
    """Typical mid-run boundary: three rows ~1e-7s apart. The runner's
    "conditions met" print is the second of the three — ``n − 2``."""
    values = pd.DataFrame(
        {
            "time": [0.0, 5.0, 10.0, 10.0 + 1e-7, 10.0 + 2e-7],
            "y1": [0.0, 1.0, 2.0, 3.0, 4.0],
        }
    )
    assert _actual_at_end(values, 10.0)["y1"] == 3.0


def test_actual_at_end_tolerates_microsecond_slop():
    """``t_end`` from ``test_times.csv`` is rounded to 6 decimals, but the
    rows that follow sit a hair later. The ±1e-6s slop lets them in."""
    values = pd.DataFrame(
        {
            "time": [10.0000001, 10.00000019999999, 20.0000002],
            "y1": [1.0, 2.0, 3.0],
        }
    )
    # t_end=10.0 (what %f prints). Two rows at ~10+1e-7 pass the slop
    # filter — 2-row group → pick the last one.
    row = _actual_at_end(values, 10.000000)
    assert row["y1"] == 2.0


def test_actual_at_end_empty_before_t_end():
    """If every row is after t_end + slop, fall back to the first row."""
    values = pd.DataFrame({"time": [100.0, 110.0], "y1": [1.0, 2.0]})
    row = _actual_at_end(values, 0.0)
    assert row["y1"] == 1.0


# --------------------------------------------------------------------------
# _expected_from_csv — label vs time-window lookup
# --------------------------------------------------------------------------


def test_expected_from_csv_label_lookup():
    """With ``test_block`` + ``test_step`` columns, match by exact label."""
    expected_df = pd.DataFrame(
        {
            "time": [0.0, 10.0, 20.0],
            "test_block": ["A", "A", "B"],
            "test_step": [1, 2, 1],
            "y1": [10.0, 20.0, 30.0],
        }
    )
    w = _window(2, "A2", 10.0, 20.0)
    assert _expected_from_csv(expected_df, w, "y1") == 20.0


def test_expected_from_csv_zero_duration_step():
    """Zero-duration step (``t_start == t_end``) — label lookup still finds
    the right row even when the time window is a single instant shared
    with neighbors."""
    expected_df = pd.DataFrame(
        {
            "time": [10.0, 10.0, 10.0],
            "test_block": ["A", "A", "A"],
            "test_step": [1, 2, 3],
            "y1": [10.0, 20.0, 30.0],
        }
    )
    w = _window(3, "A2", 10.0, 10.0)
    assert _expected_from_csv(expected_df, w, "y1") == 20.0


def test_expected_from_csv_falls_back_to_time_window():
    """Without ``test_block`` / ``test_step``, the time window selects rows
    strictly inside the step (``>= t_start + 1e-5``)."""
    expected_df = pd.DataFrame({"time": [5.0, 15.0, 25.0], "y1": [10.0, 20.0, 30.0]})
    w = _window(2, "A2", 10.0, 20.0)
    assert _expected_from_csv(expected_df, w, "y1") == 20.0


def test_expected_from_csv_label_doesnt_match_regex_falls_back():
    """A label that doesn't match ``^([A-Za-z]+)(\\d+)$`` (e.g., unusual
    naming with no digits) falls through to the time-window filter even
    when ``test_block`` / ``test_step`` columns are present. In practice
    every runner-produced label has digits — this covers the defensive
    code path."""
    expected_df = pd.DataFrame(
        {
            "time": [5.0, 15.0],
            "test_block": ["A", "A"],
            "test_step": [1, 2],
            "y1": [10.0, 20.0],
        }
    )
    w = _window(2, "A", 10.0, 20.0)   # no digit → regex won't match
    assert _expected_from_csv(expected_df, w, "y1") == 20.0


def test_expected_from_csv_two_letter_block_prefix():
    """``AA``-style block prefixes (seen in real new-format foo CSVs)
    are parsed correctly."""
    expected_df = pd.DataFrame(
        {
            "time": [0.0, 10.0, 20.0],
            "test_block": ["AA", "AA", "BB"],
            "test_step": [1, 2, 1],
            "y1": [10.0, 20.0, 30.0],
        }
    )
    w = _window(3, "AA2", 10.0, 20.0)
    assert _expected_from_csv(expected_df, w, "y1") == 20.0


def test_expected_from_csv_missing_row_returns_nan():
    """A label that doesn't appear in the expected frame returns NaN —
    the caller then treats it as ANY."""
    expected_df = pd.DataFrame(
        {
            "time": [0.0],
            "test_block": ["A"],
            "test_step": [1],
            "y1": [10.0],
        }
    )
    w = _window(5, "Z9", 100.0, 110.0)
    result = _expected_from_csv(expected_df, w, "y1")
    assert isinstance(result, float) and math.isnan(result)


# --------------------------------------------------------------------------
# Old-format fallback: no expected_values frame, use script.outputs
# --------------------------------------------------------------------------


def test_old_format_numeric_expected():
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [72.0, 72.0]})
    run = _StubRun(values, expected_values=None)
    script = _script(["A1"], {"A1": {"y1": 72.0}}, {"y1": 0.5})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert _as_py(row["passed"]) is True
    assert row["expected"] == pytest.approx(72.0)


def test_old_format_any_string():
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [42.0, 42.0]})
    run = _StubRun(values, expected_values=None)
    script = _script(["A1"], {"A1": {"y1": "ANY"}}, {"y1": 0.5})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert _as_py(row["passed"]) is True
    assert row["note"] == "expected = ANY"
    assert row["expected"] is None


def test_old_format_last_expression_is_skipped():
    """Old-format ``=LAST`` / ``=expr`` expressions can't be evaluated in
    the viz (only the runner knows the resolution); mark them as
    "expression (see test script)" with ``passed = None``."""
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [42.0, 42.0]})
    run = _StubRun(values, expected_values=None)
    script = _script(["A1"], {"A1": {"y1": "=LAST(ts_y1)"}}, {"y1": 0.5})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert row["passed"] is None
    assert row["note"] == "expression (see test script)"
    assert row["expected"] is None


def test_old_format_equal_expression_is_skipped():
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [42.0, 42.0]})
    run = _StubRun(values, expected_values=None)
    script = _script(["A1"], {"A1": {"y1": "=TZon"}}, {"y1": 0.5})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert row["passed"] is None
    assert row["note"] == "expression (see test script)"


def test_old_format_missing_step_label_leaves_row_undetermined():
    """Old-format: ``script.outputs`` lacks a row for this label → the
    expected-row stub is all NaN. NaN-the-float does NOT go through the
    old-format "ANY" branch (that one is guarded by ``isinstance(str)``),
    so the row comes out undetermined: expected/passed/deviation all None,
    no note. This is the current behavior — recording it so a future
    change doesn't silently flip these rows to pass or fail."""
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [42.0, 42.0]})
    run = _StubRun(values, expected_values=None)
    script = _script(["A2"], {"A2": {"y1": 99.0}}, {"y1": 0.5})  # A1 absent
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert row["passed"] is None
    assert row["expected"] is None
    assert row["deviation"] is None
    assert row["note"] == ""


# --------------------------------------------------------------------------
# Tolerance handling
# --------------------------------------------------------------------------


def test_missing_tolerance_treated_as_zero():
    """When ``script.tolerances`` omits a key, ``tol`` becomes NaN; _compare
    coerces that to 0.0 (exact match required)."""
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [70.0, 70.0]})
    expected = _new_format_expected([("A", 1, 10.0, {"y1": 70.0})])
    run = _StubRun(values, expected)
    script = _script(["A1"], {"A1": {"y1": 70.0}}, tolerances={})  # no tol
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert row["tolerance"] is None            # NaN → None in output
    assert _as_py(row["passed"]) is True       # exact match still passes
    assert row["normalized"] is None           # no tol → normalized undefined


def test_zero_tolerance_nonzero_deviation_gives_infinite_normalized():
    """Zero tolerance + non-zero deviation → normalized is +inf (any
    departure is infinitely worse than "zero tolerance allowed")."""
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [70.5, 70.5]})
    expected = _new_format_expected([("A", 1, 10.0, {"y1": 70.0})])
    run = _StubRun(values, expected)
    script = _script(["A1"], {"A1": {"y1": 70.0}}, {"y1": 0.0})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert _as_py(row["passed"]) is False
    assert math.isinf(row["normalized"])


def test_zero_tolerance_zero_deviation_normalized_is_none():
    """Zero tolerance + zero deviation — pass, but the ratio |0|/0 is
    undefined so we report ``normalized = None`` rather than NaN."""
    values = pd.DataFrame({"time": [0.0, 10.0], "y1": [70.0, 70.0]})
    expected = _new_format_expected([("A", 1, 10.0, {"y1": 70.0})])
    run = _StubRun(values, expected)
    script = _script(["A1"], {"A1": {"y1": 70.0}}, {"y1": 0.0})
    windows = [_window(2, "A1", 0.0, 10.0)]

    df = per_step_deviation(run, script, windows)
    row = df.iloc[0]
    assert _as_py(row["passed"]) is True
    assert row["normalized"] is None


# --------------------------------------------------------------------------
# Multi-window / multi-output: public shape
# --------------------------------------------------------------------------


def test_multi_window_multi_output_shape():
    """One row per (window, output) with the stable column order."""
    values = pd.DataFrame(
        {
            "time": [0.0, 5.0, 10.0, 15.0, 20.0],
            "y1": [1.0, 2.0, 3.0, 4.0, 5.0],
            "y2": [10.0, 20.0, 30.0, 40.0, 50.0],
        }
    )
    expected = _new_format_expected(
        [
            ("A", 1, 10.0, {"y1": 2.0, "y2": 20.0}),
            ("A", 2, 20.0, {"y1": 4.0, "y2": 40.0}),
        ]
    )
    run = _StubRun(values, expected)
    script = _script(
        ["A1", "A2"],
        {
            "A1": {"y1": 2.0, "y2": 20.0},
            "A2": {"y1": 4.0, "y2": 40.0},
        },
        {"y1": 0.1, "y2": 1.0},
    )
    windows = [
        _window(2, "A1", 0.0, 10.0),
        _window(3, "A2", 10.0, 20.0),
    ]

    df = per_step_deviation(run, script, windows)
    assert len(df) == 4
    assert set(df["output"].unique()) == {"y1", "y2"}
    assert set(df["step_label"].unique()) == {"A1", "A2"}
    assert list(df.columns) == [
        "step_number",
        "step_label",
        "output",
        "expected",
        "actual",
        "tolerance",
        "deviation",
        "normalized",
        "passed",
        "note",
    ]


# --------------------------------------------------------------------------
# Direct tests for the small helpers
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "s, op, number",
    [
        (">=70", ">=", "70"),
        ("<=100", "<=", "100"),
        (">5", ">", "5"),
        ("<10", "<", "10"),
        ("  >= 70.5  ", ">=", "70.5"),
        (">=-3.14", ">=", "-3.14"),
        (">+42", ">", "+42"),
    ],
)
def test_ineq_regex_parses(s, op, number):
    m = _INEQ_RE.match(s.strip())
    assert m is not None
    assert m.group(1) == op
    assert m.group(2) == number


@pytest.mark.parametrize("s", ["70", "", "ANY", "==70", "> =70", "abc", "=LAST"])
def test_ineq_regex_rejects_non_inequalities(s):
    """The regex must reject anything that isn't a proper one-sided
    inequality — otherwise normal numbers would get the inequality branch."""
    assert _INEQ_RE.match(s) is None


@pytest.mark.parametrize(
    "op, actual, thresh, tol, expected",
    [
        (">=", 70.0, 70.0, 0.5, True),   # at threshold
        (">=", 69.5, 70.0, 0.5, True),   # at threshold − tol
        (">=", 69.4, 70.0, 0.5, False),
        (">", 70.0, 70.0, 0.0, False),   # strict: equal fails
        (">", 70.1, 70.0, 0.0, True),
        ("<=", 100.0, 100.0, 0.5, True),
        ("<=", 100.5, 100.0, 0.5, True), # at threshold + tol
        ("<=", 100.6, 100.0, 0.5, False),
        ("<", 100.0, 100.0, 0.0, False),
        ("<", 99.9, 100.0, 0.0, True),
        # Non-finite actual
        (">=", float("nan"), 70.0, 0.5, None),
        (">=", None, 70.0, 0.5, None),
    ],
)
def test_compare_inequality(op, actual, thresh, tol, expected):
    assert _compare_inequality(actual, thresh, op, tol) is expected


@pytest.mark.parametrize(
    "actual, expected, tol, result",
    [
        (70.0, 70.3, 0.5, True),
        (70.0, 71.0, 0.5, False),
        (70.0, 70.0, 0.0, True),
        (70.0, 70.1, 0.0, False),
        # None / NaN propagate
        (None, 70.0, 0.5, None),
        (70.0, None, 0.5, None),
        (float("nan"), 70.0, 0.5, None),
        # NaN tolerance coerces to 0.0 → exact-match semantics
        (70.0, 70.0, float("nan"), True),
        (70.0, 70.1, float("nan"), False),
    ],
)
def test_compare(actual, expected, tol, result):
    assert _compare(actual, expected, tol) is result


@pytest.mark.parametrize(
    "raw, out",
    [
        (">=70", "70"),
        ("<=100", "100"),
        (">5.5", "5.5"),
        ("70", "70"),           # not an inequality — pass through
        ("", ""),
        (None, None),
        (3.14, 3.14),           # non-string returns as-is
    ],
)
def test_strip_operator(raw, out):
    assert _strip_operator(raw) == out
