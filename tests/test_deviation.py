"""Unit tests for the inequality-expected-value handling in
``src/viz/utils/deviation.py``.

Scoped to the fix for PR #64's comment that inequality strings
(``">=70"``, ``"<=100"``, ``">5"``, ``"<10"``) used to render as blank
in the deviation table. They now:

- show up literally in the table's ``expected`` column
- drive the pass/fail verdict with the correct tolerance geometry
  (closed side extended by ``tolerance``, open side unbounded)
- still supply a numeric threshold for the ``deviation`` and
  ``normalized`` columns

Tests exercise:

- ``per_step_deviation`` on synthetic runs with inequality expected
  cells, including whitespace handling and the init-step operator-strip
- the underlying regex (``_INEQ_RE``) that recognizes inequality strings
- the pass/fail comparator (``_compare_inequality``) across operator
  forms and boundary / non-finite inputs
- the operator-stripping helper (``_strip_operator``) used for
  init-step display
"""

from __future__ import annotations

from typing import Optional

import pandas as pd
import pytest

from viz.data.run import StepWindow

# Aliased: pytest's collector treats any ``Test*`` name imported into a test
# module as a potential test class, which TestScript isn't.
from viz.data.script import TestScript as _TestScript
from viz.utils.deviation import (
    _INEQ_RE,
    _compare_inequality,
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
    One row per step — enough to exercise the explicit-label lookup path.
    """
    rows = []
    for block, step, t, cells in step_rows:
        rows.append({"time": t, "test_block": block, "test_step": step, **cells})
    return pd.DataFrame(rows)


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


# --------------------------------------------------------------------------
# Inequality handling — the PR #64 comment fix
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


# --------------------------------------------------------------------------
# Direct tests for the inequality-specific helpers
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
