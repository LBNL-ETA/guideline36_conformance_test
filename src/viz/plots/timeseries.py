"""Time-series plot: trajectories with expected-value markers + tolerance
error bars, arranged as stacked subplots grouped by unit.

Layout
------
Variables sharing a unit (from the point-map's ``Unit`` column, which
matches ``unit_in_test`` in ``point_properties.csv``) stack into the same
subplot so their magnitudes are directly comparable. Any variable named
in ``isolate`` is pulled into its own subplot even if others share its
unit — useful when the user wants the expected/tolerance for one signal
to dominate the row. Variables with no unit fall into a single
"(unitless)" bucket at the bottom.

For each output, the actual is drawn as a solid line and one "expected"
marker per test step (⊗ — circle-x) is placed at the step's **end time**,
which is when the runner's ``assert_output`` actually evaluates.

X-axis modes
------------
* ``x_mode="time"`` — real seconds since test start. Step i spans
  ``[w.t_start, w.t_end]``; data retains its true temporal shape.
* ``x_mode="steps"`` — evenly-spaced per-step. Step i (1-based) occupies
  ``[i-1, i]`` on x regardless of its real duration. Data points inside
  step i are linearly remapped to that unit range so a short settle step
  gets the same visual width as a long dwell. X-axis ticks become step
  labels instead of seconds. The figure fits the Streamlit container
  width (no horizontal overflow); long runs just get a denser x-axis,
  and the ribbon above shares those exact pixel bounds so each cell
  sits over the step it describes.

Tolerance glyph (F3)
--------------------
At each step's ``t_end`` we draw a vertical error bar rooted at the
expected value:

* **Exact expected** (``v``): whisker ``v-tol → v+tol``; horizontal
  dash cap (``line-ew``) at each finite bound.
* **Inequality expected** (``>=v`` / ``>v``): dash cap at ``v-tol``
  (closed side, below); upward-pointing triangle arrow at
  ``v + 0.15·y_span`` (open side).
* **Inequality expected** (``<=v`` / ``<v``): dash cap at ``v+tol``
  (closed side, above); downward-pointing triangle arrow at
  ``v − 0.15·y_span`` (open side).
* When a side's whisker length is zero (``tol == 0`` on the closed
  side, or a strict inequality that starts at the expected value),
  that side is skipped — just the marker, or marker + arrow.

All expected markers share one legend entry ("Expected value") and all
tolerance glyphs share one ("Tolerance"), regardless of how many
outputs or subplots are shown.

Overlays
--------
Steps where an output actually failed are shaded red across the plot's
full height. Step boundaries are marked with thin vertical lines; block
changes (A → B) use a heavier dark line and the step label sits above
the topmost subplot with a bolder block-letter header above that. Every
other step gets a faint grey band so the eye can latch onto "cells".
These overlays use ``yref="paper"`` so they span every subplot.

Inputs (as opposed to outputs) get only the actual line — there is no
expected/tolerance to draw.
"""

from __future__ import annotations

import math
import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from ..data.run import RunHandle, StepWindow
from ..data.script import TestScript
from ..utils.deviation import per_step_deviation
from .passfail import (
    BLOCK_LINE_COLOR,
    BLOCK_LINE_WIDTH,
    FAIL_SHADE,
    STEP_LINE_COLOR,
    STEP_LINE_WIDTH,
    add_alternating_step_bands,
    add_block_headers,
    add_failure_shading,
    add_step_and_block_lines,
    add_step_labels,
    full_x_range,
    step_x_bounds,
)


SAFE_PALETTE = [
    "#257de0",  # blue
    "#f47230",  # orange
    "#00b894",  # aqua
    "#f2a600",  # yellow
    "#ee7fac",  # magenta
    "#008a17",  # green
    "#6a4ce2",  # violet
    "#ec4647",  # red
]

# Composite encoding for subplots with more than 8 signals: within one
# subplot we cycle color first, then advance dash. Different subplots are
# spatially separated (different y-axis, different unit) so palette_i
# resets at each group — a cfm trace and a °F trace never need to be told
# apart by hue. vav_rh's biggest subplots can carry ~11 signals; dashed
# lines after the 8th give each one a distinct (hue, dash) pair.
LINE_DASH_CYCLE = ["solid", "dot", "dash", "longdash", "dashdot", "longdashdot"]

TOLERANCE_GLYPH_COLOR = "rgba(40, 40, 40, 1.0)"
FAIL_VALUE_COLOR = "#CF222E"
UNITLESS_LABEL = "(unitless)"
ARROW_OPEN_FRACTION = 0.15

_EXPECTED_LEGEND_GROUP = "expected"
_TOLERANCE_LEGEND_GROUP = "tolerance"
_FAIL_VALUE_LEGEND_GROUP = "fail_value"


@dataclass
class ExpectedSpec:
    """One step's expected value for one output, parsed into a form the
    plotter can render: a marker location plus a tolerance-band extent
    (either two-sided or one-sided).

    ``lower`` / ``upper`` = ``None`` means the band is open in that direction
    (drawn as an arrow pointing outward). ``value`` = the marker's y position.
    """

    value: float
    lower: Optional[float]
    upper: Optional[float]
    kind: str


_INEQ_RE = re.compile(r"^\s*(>=|<=|>|<)\s*([-+]?\d+(?:\.\d+)?)\s*$")
_STEP_LABEL_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


def _split_step_label(label: str) -> tuple[Optional[str], Optional[int]]:
    """Split a step label like ``"AA4"`` into ``("AA", 4)``.

    Falls back to ``(None, None)`` for labels that don't follow the
    block+number pattern (e.g. the synthesized ``step7`` fallback used
    when the Excel script has no ``Test Block`` row). Callers can use
    this as a signal to skip the explicit-label lookup path."""
    m = _STEP_LABEL_RE.match(label)
    if not m:
        return None, None
    return m.group(1), int(m.group(2))


def _resolve_expected(
    script: TestScript,
    values: pd.DataFrame,
    w: StepWindow,
    name: str,
    expected_values: Optional[pd.DataFrame] = None,
) -> Optional[ExpectedSpec]:
    tol = script.tolerances.get(name)
    tol_f = float(tol) if tol is not None and not (isinstance(tol, float) and math.isnan(tol)) else 0.0

    # New-format CSVs (issue 72) carry the resolved expected value — plus
    # the operator for inequalities — in `expected_out.<name>` columns.
    # Use that path when available; otherwise fall back to parsing the
    # Excel script so old runs still render.
    if expected_values is not None and name in expected_values.columns:
        return _expected_from_csv(expected_values, w, name, tol_f)

    if w.label not in script.outputs.index:
        return None
    raw = script.outputs.loc[w.label].get(name)

    if raw is None:
        return None

    if not isinstance(raw, str):
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return None
        if math.isnan(v):
            return None
        return ExpectedSpec(value=v, lower=v - tol_f, upper=v + tol_f, kind="exact")

    s = raw.strip()
    if not s or "ANY" in s:
        return None

    m = _INEQ_RE.match(s)
    if m:
        op, thresh = m.group(1), float(m.group(2))
        if op in (">=", ">"):
            return ExpectedSpec(value=thresh, lower=thresh - tol_f, upper=None, kind=op)
        return ExpectedSpec(value=thresh, lower=None, upper=thresh + tol_f, kind=op)

    if s.startswith("=") and "(" not in s and "LAST" not in s:
        ref = s[1:].strip()
        if ref in values.columns:
            sub = values[values["time"] <= w.t_end + 1e-6]
            if sub.empty:
                sub = values.iloc[[0]]
            v = _try_float_scalar(sub.iloc[-1][ref])
            if v is not None:
                return ExpectedSpec(
                    value=v, lower=v - tol_f, upper=v + tol_f, kind=f"ref:{ref}"
                )

    return None


def _expected_from_csv(
    expected_values: pd.DataFrame,
    w: StepWindow,
    name: str,
    tol_f: float,
) -> Optional[ExpectedSpec]:
    """Build an ExpectedSpec from one cell of the new-format expected table.

    Values are constant across a step by construction (runner writes the
    same resolved number on every row in the step). Two lookup paths:

    1. **Explicit label lookup** (preferred, when the runner wrote
       ``test_block``/``test_step`` columns per issue 60): find rows whose
       ``test_block`` + ``test_step`` match this window's label and take
       the first. This is exact — it works even for zero-duration steps
       and for adjacent steps whose rows share a microsecond-rounded
       timestamp, both of which the time-based fallback can't resolve.

    2. **Time-window fallback** (older CSVs without the block/step
       columns): filter by ``[t_start + 10 µs, t_end + 1 µs]``. The
       left-edge slop skips the 2-3 boundary rows that the runner writes
       with the PREVIOUS step's ``current_expected_op`` right before it
       advances (``test_times.csv`` rounds ``start_time`` to microseconds
       while the runner emits rows ~1e-7 s apart, so those stale rows land
       inside ``[t_start - 1 µs, t_start + 1 µs]``). The right-edge clamp
       prevents an empty filter from accidentally spilling into the next
       step. Zero-duration steps return ``None`` here — the label path
       above is the only way to resolve them.
    """
    if "test_block" in expected_values.columns and "test_step" in expected_values.columns:
        block, step_in_block = _split_step_label(w.label)
        if block is not None and step_in_block is not None:
            step_nums = pd.to_numeric(expected_values["test_step"], errors="coerce")
            sub = expected_values[
                (expected_values["test_block"].astype(str) == block)
                & (step_nums == step_in_block)
            ]
            if sub.empty:
                return None
            raw = sub.iloc[0][name]
            return _parse_expected_cell(raw, tol_f)

    boundary_slop = 1e-5
    sub = expected_values[
        (expected_values["time"] >= w.t_start + boundary_slop)
        & (expected_values["time"] <= w.t_end + 1e-6)
    ]
    if sub.empty:
        return None
    raw = sub.iloc[0][name]
    return _parse_expected_cell(raw, tol_f)


def _parse_expected_cell(raw, tol_f: float) -> Optional[ExpectedSpec]:
    """Turn one CSV cell value into an :class:`ExpectedSpec`.

    Handles the three forms the runner can write: a numeric scalar, an
    inequality string like ``">=70"``, and the ``nan`` / blank cases that
    stand in for ``=ANY`` or unresolvable expressions."""
    if isinstance(raw, str):
        s = raw.strip()
        if not s or s.lower() == "nan":
            return None
        m = _INEQ_RE.match(s)
        if m:
            op, thresh = m.group(1), float(m.group(2))
            if op in (">=", ">"):
                return ExpectedSpec(value=thresh, lower=thresh - tol_f, upper=None, kind=op)
            return ExpectedSpec(value=thresh, lower=None, upper=thresh + tol_f, kind=op)
        v = _try_float_scalar(s)
    else:
        v = _try_float_scalar(raw)
    if v is None:
        return None
    return ExpectedSpec(value=v, lower=v - tol_f, upper=v + tol_f, kind="exact")


def _try_float_scalar(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f):
        return None
    return f


def _plot_y_edges(values: pd.DataFrame, variables: list[str]) -> tuple[float, float]:
    """Return (lo, hi) that comfortably encloses the actual traces so
    one-sided (inequality) tolerance arrows land inside the plot area."""
    lows, highs = [], []
    for name in variables:
        if name in values.columns:
            col = pd.to_numeric(values[name], errors="coerce").dropna()
            if not col.empty:
                lows.append(float(col.min()))
                highs.append(float(col.max()))
    if not lows:
        return -1.0, 1.0
    lo, hi = min(lows), max(highs)
    span = hi - lo if hi > lo else max(abs(hi), 1.0)
    return lo - 0.5 * span, hi + 0.5 * span


def _unit_for(pointmap: Optional[pd.DataFrame], name: str) -> str:
    """Return the stripped unit string for ``name`` from the point map, or
    an empty string if not found or blank."""
    if pointmap is None or name not in pointmap.index:
        return ""
    u = pointmap.loc[name].get("unit")
    if u is None:
        return ""
    s = str(u).strip()
    return "" if s.lower() in ("", "none", "nan") else s


def _group_variables(
    variables: list[str],
    pointmap: Optional[pd.DataFrame],
    isolate: Optional[list[str]],
) -> list[tuple[str, list[str]]]:
    """Return list of ``(group_label, [variables])`` in row order.

    Rules:

    * Every variable in ``isolate`` gets its own group, labeled
      ``"<var> (<unit>)"`` when a unit is known, else just ``"<var>"``.
    * Remaining variables group by unit (stripped, case-insensitive).
    * Empty/None units collapse into a single ``(unitless)`` bucket.
    * Isolated groups appear first in the order the user selected them;
      grouped-by-unit rows follow, sorted alphabetically by unit;
      ``(unitless)`` is always last.
    """
    isolate_set = set(isolate or [])
    groups: list[tuple[str, list[str]]] = []

    for name in variables:
        if name in isolate_set:
            unit = _unit_for(pointmap, name)
            label = f"{name} ({unit})" if unit else name
            groups.append((label, [name]))

    by_unit: OrderedDict[str, list[str]] = OrderedDict()
    for name in variables:
        if name in isolate_set:
            continue
        unit = _unit_for(pointmap, name) or UNITLESS_LABEL
        by_unit.setdefault(unit, []).append(name)

    def _sort_key(unit: str) -> tuple[int, str]:
        return (1, "") if unit == UNITLESS_LABEL else (0, unit.lower())

    for unit in sorted(by_unit.keys(), key=_sort_key):
        groups.append((unit, by_unit[unit]))

    return groups


def _remap_time_to_steps(
    times: np.ndarray, windows: list[StepWindow]
) -> np.ndarray:
    """Map each real time in ``times`` to the evenly-spaced x position.

    Step i (1-based) occupies ``[i-1, i]``. A point at time t within step i
    becomes ``(i - 1) + (t - t_start) / (t_end - t_start)``. Points not
    falling inside any step window become ``NaN`` so Plotly leaves a gap.
    """
    out = np.full_like(times, np.nan, dtype=float)
    for i, w in enumerate(windows, start=1):
        if w.t_end > w.t_start:
            in_step = (times >= w.t_start) & (times <= w.t_end)
            out[in_step] = (i - 1) + (times[in_step] - w.t_start) / (w.t_end - w.t_start)
    return out


def _expected_x_for_step(w: StepWindow, idx: int, x_mode: str) -> float:
    """x-coordinate at which the expected marker/tolerance glyph should sit
    for step at 1-based position ``idx`` — right edge of the step in both
    modes (that's where ``assert_output`` evaluates)."""
    _, x_end = step_x_bounds(w, idx, x_mode)
    return x_end


def _add_tolerance_errorbar(
    fig: go.Figure,
    *,
    x: float,
    spec: ExpectedSpec,
    y_edge: tuple[float, float],
    row: int,
    show_legend_entry: bool,
) -> bool:
    """Draw the error-bar tolerance glyph at ``x`` for one (step, output).

    Returns ``True`` if a legend-visible trace was added (so the caller
    can suppress subsequent duplicates). Layout:

    * Whisker: vertical line from ``lower`` to ``upper`` (or between the
      value and the arrow tip on the open side of an inequality).
    * Closed terminal: ``line-ew`` marker (horizontal dash).
    * Open terminal (inequality): ``triangle-up`` / ``triangle-down`` at
      the value ± ``ARROW_OPEN_FRACTION * y_span``.

    Sides whose whisker length is zero (e.g. ``tol == 0`` on the closed
    side of an exact expected) are skipped.
    """
    v = spec.value
    y_lo, y_hi = y_edge
    y_span = y_hi - y_lo if y_hi > y_lo else max(abs(y_hi), 1.0)
    open_ext = ARROW_OPEN_FRACTION * y_span

    lower_finite = spec.lower is not None
    upper_finite = spec.upper is not None
    lower_end = spec.lower if lower_finite else v - open_ext
    upper_end = spec.upper if upper_finite else v + open_ext
    draw_lower = lower_end < v - 1e-12
    draw_upper = upper_end > v + 1e-12

    legend_used = False

    def _next_show() -> bool:
        nonlocal legend_used
        if show_legend_entry and not legend_used:
            legend_used = True
            return True
        return False

    line_kw = dict(color=TOLERANCE_GLYPH_COLOR, width=3)
    marker_line_kw = dict(color=TOLERANCE_GLYPH_COLOR, width=3)

    if draw_lower:
        fig.add_trace(
            go.Scatter(
                x=[x, x],
                y=[lower_end, v],
                mode="lines",
                line=line_kw,
                name="Tolerance",
                legendgroup=_TOLERANCE_LEGEND_GROUP,
                showlegend=_next_show(),
                hoverinfo="skip",
            ),
            row=row,
            col=1,
        )
        if lower_finite:
            fig.add_trace(
                go.Scatter(
                    x=[x],
                    y=[lower_end],
                    mode="markers",
                    marker=dict(
                        symbol="line-ew",
                        size=22,
                        color=TOLERANCE_GLYPH_COLOR,
                        line=marker_line_kw,
                    ),
                    name="Tolerance",
                    legendgroup=_TOLERANCE_LEGEND_GROUP,
                    showlegend=_next_show(),
                    hoverinfo="skip",
                ),
                row=row,
                col=1,
            )
        else:
            fig.add_trace(
                go.Scatter(
                    x=[x],
                    y=[lower_end],
                    mode="markers",
                    marker=dict(
                        symbol="triangle-down",
                        size=18,
                        color=TOLERANCE_GLYPH_COLOR,
                    ),
                    name="Tolerance",
                    legendgroup=_TOLERANCE_LEGEND_GROUP,
                    showlegend=_next_show(),
                    hoverinfo="skip",
                ),
                row=row,
                col=1,
            )

    if draw_upper:
        fig.add_trace(
            go.Scatter(
                x=[x, x],
                y=[v, upper_end],
                mode="lines",
                line=line_kw,
                name="Tolerance",
                legendgroup=_TOLERANCE_LEGEND_GROUP,
                showlegend=_next_show(),
                hoverinfo="skip",
            ),
            row=row,
            col=1,
        )
        if upper_finite:
            fig.add_trace(
                go.Scatter(
                    x=[x],
                    y=[upper_end],
                    mode="markers",
                    marker=dict(
                        symbol="line-ew",
                        size=22,
                        color=TOLERANCE_GLYPH_COLOR,
                        line=marker_line_kw,
                    ),
                    name="Tolerance",
                    legendgroup=_TOLERANCE_LEGEND_GROUP,
                    showlegend=_next_show(),
                    hoverinfo="skip",
                ),
                row=row,
                col=1,
            )
        else:
            fig.add_trace(
                go.Scatter(
                    x=[x],
                    y=[upper_end],
                    mode="markers",
                    marker=dict(
                        symbol="triangle-up",
                        size=18,
                        color=TOLERANCE_GLYPH_COLOR,
                    ),
                    name="Tolerance",
                    legendgroup=_TOLERANCE_LEGEND_GROUP,
                    showlegend=_next_show(),
                    hoverinfo="skip",
                ),
                row=row,
                col=1,
            )

    return legend_used


def _add_overlay_legend_entries(fig: go.Figure) -> None:
    """Three invisible traces that put the step/block/fail overlays in the
    legend so the viewer knows what the shapes mean."""
    fig.add_trace(
        go.Scatter(
            x=[None],
            y=[None],
            mode="lines",
            line=dict(color=STEP_LINE_COLOR, width=STEP_LINE_WIDTH),
            name="Step boundary",
            showlegend=True,
            hoverinfo="skip",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=[None],
            y=[None],
            mode="lines",
            line=dict(color=BLOCK_LINE_COLOR, width=BLOCK_LINE_WIDTH),
            name="Block change",
            showlegend=True,
            hoverinfo="skip",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=[None],
            y=[None],
            mode="markers",
            marker=dict(symbol="square", size=14, color=FAIL_SHADE),
            name="Failed step",
            showlegend=True,
            hoverinfo="skip",
        )
    )


def build_timeseries(
    run: RunHandle,
    script: TestScript,
    variables: list[str],
    windows: Optional[list[StepWindow]] = None,
    time_range: Optional[tuple[float, float]] = None,
    show_expected: bool = True,
    show_tolerance: bool = True,
    pointmap: Optional[pd.DataFrame] = None,
    isolate: Optional[list[str]] = None,
    x_mode: str = "time",
) -> go.Figure:
    values = run.load_values()
    expected_values = run.load_expected_values()
    all_windows = windows or run.step_windows(script)

    # In steps mode we only draw data that falls inside a plotted step —
    # the x-axis has no coordinates for the gaps between/around steps.
    render_windows = all_windows
    if time_range is not None and x_mode == "time":
        render_windows = [
            w for w in all_windows if w.t_end >= time_range[0] and w.t_start <= time_range[1]
        ] or all_windows

    if x_mode == "steps":
        # When the user filters to a block or a single step, the evenly-
        # spaced view only shows those steps — index resets to 1.
        render_windows = [w for w in all_windows if time_range is None or (
            w.t_end >= time_range[0] and w.t_start <= time_range[1]
        )] or all_windows

    dev = per_step_deviation(run, script, all_windows)

    # Only the runner's aborted step counts as a "failed step" for the
    # viz — that's what the ribbon shows above the plot (StepWindow.passed
    # comes from test_times.csv's step=-1 marker). Our own per-step
    # deviation table may flag additional drift at earlier steps that the
    # runner never asserted on (iteration order in assert_output; LAST / =
    # expressions the viz doesn't evaluate but the runner does); showing
    # those as red diamonds would contradict the "FAIL at Xn" header and
    # the ribbon. We trust the runner's verdict here and let the deviation
    # table under the plot surface the per-step drift separately.
    abort_step_numbers = {w.step_number for w in all_windows if w.passed is False}

    # Lookup: (step_number, output) -> actual value, for each output that
    # was out of tolerance at the aborted step. One red diamond per failing
    # output labels the actual (failing) reading so the user can see what
    # was wrong without opening the deviation table.
    fail_actuals: dict[tuple[int, str], float] = {}
    for _, r in dev.iterrows():
        step_num = int(r["step_number"])
        if step_num not in abort_step_numbers:
            continue
        if r["passed"] is not False:
            continue
        v = _try_float_scalar(r["actual"])
        if v is None:
            continue
        fail_actuals[(step_num, r["output"])] = v

    plottable = [v for v in variables if v in values.columns]
    groups = _group_variables(plottable, pointmap, isolate)
    n_rows = max(len(groups), 1)

    fig = make_subplots(
        rows=n_rows,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.05,
    )

    tolerance_shown_in_legend = False
    expected_shown_in_legend = False
    failed_value_shown_in_legend = False

    times = values["time"].to_numpy()
    if x_mode == "steps":
        x_values = _remap_time_to_steps(times, render_windows)
    else:
        x_values = times

    for r_idx, (group_label, group_vars) in enumerate(groups, start=1):
        y_edge = _plot_y_edges(values, group_vars)

        for sig_i, name in enumerate(group_vars):
            color = SAFE_PALETTE[sig_i % len(SAFE_PALETTE)]
            dash = LINE_DASH_CYCLE[(sig_i // len(SAFE_PALETTE)) % len(LINE_DASH_CYCLE)]
            is_output = name in script.outputs.columns
            # Show the CSV-header prefix in the legend / hover so the plot
            # labels match the column names the user saw in values.csv and
            # in the sidebar picker. Internal lookups (values[name],
            # script.outputs.columns) still use the bare short-name.
            display_name = f"{'out.' if is_output else 'in.'}{name}"

            fig.add_trace(
                go.Scatter(
                    x=x_values,
                    y=values[name],
                    mode="lines",
                    line=dict(color=color, width=2, dash=dash),
                    name=display_name,
                    legendgroup=name,
                    customdata=times,
                    hovertemplate=(
                        f"{display_name}<br>t=%{{customdata:.1f}}s<br>value=%{{y}}<extra></extra>"
                    ),
                    connectgaps=False,
                ),
                row=r_idx,
                col=1,
            )

            if not (is_output and show_expected):
                continue

            for idx, w in enumerate(render_windows, start=1):
                spec = _resolve_expected(script, values, w, name, expected_values)
                if spec is None:
                    continue

                x_marker = _expected_x_for_step(w, idx, x_mode)

                # Draw order (bottom -> top): expected ⊗ marker, then the
                # tolerance whisker + caps on top of it, then the failing-
                # value diamond on top of everything. If tolerance went
                # first it would be invisible for small tol values — the
                # 14 px ⊗ marker would completely cover a short whisker.
                # White fill + border coloured by the output's own trace,
                # so a lone expected marker (e.g. one that only has a
                # specified value at a single step while the rest are
                # ANY / LAST / blank) is visually tied to the signal it
                # belongs to.
                fig.add_trace(
                    go.Scatter(
                        x=[x_marker],
                        y=[spec.value],
                        mode="markers",
                        marker=dict(
                            symbol="circle-x",
                            size=14,
                            color="white",
                            line=dict(color=color, width=2),
                        ),
                        name="Expected value",
                        legendgroup=_EXPECTED_LEGEND_GROUP,
                        showlegend=not expected_shown_in_legend,
                        hovertemplate=(
                            f"expected_out.{name} · {w.label}<br>"
                            f"expected {spec.kind} %{{y}}<extra></extra>"
                        ),
                    ),
                    row=r_idx,
                    col=1,
                )
                expected_shown_in_legend = True

                if show_tolerance:
                    added = _add_tolerance_errorbar(
                        fig,
                        x=x_marker,
                        spec=spec,
                        y_edge=y_edge,
                        row=r_idx,
                        show_legend_entry=not tolerance_shown_in_legend,
                    )
                    if added:
                        tolerance_shown_in_legend = True

                actual = fail_actuals.get((w.step_number, name))
                if actual is not None:
                    fig.add_trace(
                        go.Scatter(
                            x=[x_marker],
                            y=[actual],
                            mode="markers+text",
                            marker=dict(
                                symbol="diamond",
                                size=14,
                                color=FAIL_VALUE_COLOR,
                                line=dict(color="#000", width=1),
                            ),
                            text=[f"<b>{actual:.4g}</b>"],
                            textposition="top right",
                            textfont=dict(size=12, color=FAIL_VALUE_COLOR),
                            name="Actual (failed)",
                            legendgroup=_FAIL_VALUE_LEGEND_GROUP,
                            showlegend=not failed_value_shown_in_legend,
                            hovertemplate=(
                                f"out.{name} · {w.label}<br>"
                                f"actual %{{y:.4g}} (FAIL)<extra></extra>"
                            ),
                        ),
                        row=r_idx,
                        col=1,
                    )
                    failed_value_shown_in_legend = True

    add_alternating_step_bands(fig, render_windows, x_mode=x_mode)
    add_step_and_block_lines(fig, render_windows, x_mode=x_mode)
    add_step_labels(fig, render_windows, x_mode=x_mode)
    add_block_headers(fig, render_windows, x_mode=x_mode)

    # Shade the runner's aborted step across all subplots, intersected
    # with the variables actually plotted — if no selected output failed
    # at the aborted step we leave the shading off even though the step
    # itself failed (another output we don't plot was the cause).
    plotted_fail_steps = {
        step_num
        for (step_num, output) in fail_actuals.keys()
        if output in variables
    }
    if plotted_fail_steps:
        add_failure_shading(fig, render_windows, which_steps=plotted_fail_steps, x_mode=x_mode)

    _add_overlay_legend_entries(fig)

    plot_area_height = 300 + 240 * max(0, n_rows - 1)
    # Reserve extra top margin for the bold block-letter headers that sit
    # above the per-step labels (both are paper-referenced annotations).
    top_margin = 110

    # Legend sizing. With ``in.<short>`` / ``out.<short>`` labels, Plotly's
    # horizontal legend fits ~9 items per row at a typical Streamlit
    # container width — not 5 as the earlier estimate assumed. Count
    # overlays too: three step/block/fail entries, plus one each for the
    # expected and tolerance glyphs when shown.
    n_legend_items = len(variables) + 3
    if show_expected:
        n_legend_items += 1
    if show_tolerance:
        n_legend_items += 1
    items_per_row = 9
    legend_rows = max(1, math.ceil(n_legend_items / items_per_row))

    # Pixel layout below the plot: axis tick labels + title first, then
    # the legend. Previous versions pinned the figure height to the plot
    # area and let the bottom margin eat into it, so a many-signal legend
    # ended up overlapping the last subplot. Instead, keep the plot area
    # at its target height and GROW the figure to hold the legend's
    # bottom margin. The legend's top edge is pinned in pixel terms
    # (converted to paper-y at the end) just below the x-axis area, so it
    # doesn't climb into the plot regardless of how many rows it occupies.
    xaxis_label_space = 50  # px for axis labels + title
    legend_row_h = 22        # px per legend row
    legend_pad = 20          # px padding above + below legend items
    legend_h = legend_rows * legend_row_h + legend_pad
    bottom_margin = xaxis_label_space + legend_h + 10
    figure_height = top_margin + plot_area_height + bottom_margin
    # yanchor="top" means ``y`` pins the legend's top edge; legend then
    # extends downward into the margin we just reserved.
    legend_y_offset = -(xaxis_label_space / plot_area_height)

    layout_kwargs = dict(
        height=figure_height,
        margin=dict(l=72, r=24, t=top_margin, b=bottom_margin),
        legend=dict(
            orientation="h",
            yanchor="top",
            y=legend_y_offset,
            xanchor="left",
            x=0,
            font=dict(size=13, color="#000"),
        ),
        plot_bgcolor="white",
        paper_bgcolor="white",
        hovermode="x unified",
        font=dict(size=13, color="#000"),
    )

    # The figure always fits the Streamlit container width — matching the
    # ribbon above means both share the same plot-area pixel bounds, so
    # each ribbon cell sits over the step it describes. Tests reaching
    # block E stay inside the tab (no horizontal overflow); the x-axis
    # just gets denser.
    fig.update_layout(**layout_kwargs)

    if x_mode == "steps":
        xaxis_range = list(full_x_range(render_windows, x_mode))
        tickvals = [(i - 0.5) for i in range(1, len(render_windows) + 1)]
        ticktext = [w.label for w in render_windows]
        x_title_text = "test step"
    else:
        xaxis_range = (
            list(time_range) if time_range is not None else list(full_x_range(render_windows, x_mode))
        )
        tickvals = None
        ticktext = None
        x_title_text = "time (s since test start)"

    for r_idx in range(1, n_rows + 1):
        xaxis_key = "xaxis" if r_idx == 1 else f"xaxis{r_idx}"
        yaxis_key = "yaxis" if r_idx == 1 else f"yaxis{r_idx}"
        xaxis_cfg = dict(
            range=xaxis_range,
            title=dict(
                text=x_title_text if r_idx == n_rows else "",
                font=dict(color="#000"),
            ),
            tickfont=dict(color="#000"),
            linecolor="#000",
            showgrid=True,
            gridcolor="rgba(0,0,0,0.08)",
            zeroline=False,
        )
        if x_mode == "steps" and tickvals is not None:
            xaxis_cfg["tickmode"] = "array"
            xaxis_cfg["tickvals"] = tickvals
            xaxis_cfg["ticktext"] = ticktext
            # Step labels print above the plot — hide the axis tick labels
            # to avoid duplication, keep the tick marks for orientation.
            xaxis_cfg["showticklabels"] = False
        fig.update_layout(
            **{
                xaxis_key: xaxis_cfg,
                yaxis_key: dict(
                    title=dict(
                        text=groups[r_idx - 1][0] if groups else "",
                        font=dict(color="#000"),
                    ),
                    tickfont=dict(color="#000"),
                    linecolor="#000",
                    showgrid=True,
                    gridcolor="rgba(0,0,0,0.08)",
                    zeroline=False,
                ),
            }
        )

    return fig
