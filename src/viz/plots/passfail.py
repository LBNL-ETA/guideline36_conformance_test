"""Shared helpers for step-boundary annotations and the pass/fail ribbon.

X-axis modes
------------
All overlay helpers accept ``x_mode`` so they can be used with either:

* ``"time"`` — real elapsed seconds (default). Step i spans
  ``[w.t_start, w.t_end]``.
* ``"steps"`` — evenly-spaced: step i (1-based) spans ``[i-1, i]`` on x,
  regardless of its real duration. Short settle steps become readable
  and no step can be visually dominated by a long dwell.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Optional

import plotly.graph_objects as go

from ..data.run import StepWindow, _block_prefix


PASS_COLOR = "rgba(46, 160, 67, 0.55)"
FAIL_COLOR = "rgba(207, 34, 46, 0.55)"
UNCHECKED_COLOR = "rgba(130, 130, 130, 0.35)"

STEP_LINE_COLOR = "rgba(120, 120, 120, 0.45)"
BLOCK_LINE_COLOR = "rgba(30, 30, 30, 0.9)"
FAIL_SHADE = "rgba(207, 34, 46, 0.12)"
ALT_STEP_SHADE = "rgba(0, 0, 0, 0.035)"

STEP_LINE_WIDTH = 0.75
BLOCK_LINE_WIDTH = 3.0


def step_x_bounds(w: StepWindow, idx: int, x_mode: str) -> tuple[float, float]:
    """Return (x_start, x_end) for a step at 1-based position ``idx``."""
    if x_mode == "time":
        return w.t_start, w.t_end
    return float(idx - 1), float(idx)


def full_x_range(windows: list[StepWindow], x_mode: str) -> tuple[float, float]:
    """The x-range spanning all steps in the chosen mode."""
    if not windows:
        return 0.0, 1.0
    if x_mode == "time":
        return windows[0].t_start, windows[-1].t_end
    return 0.0, float(len(windows))


def _grouped_blocks(windows: list[StepWindow]) -> list[tuple[str, int, int]]:
    """Group consecutive steps by block prefix.

    Returns ``[(prefix, start_idx, end_idx)]`` with 1-based inclusive
    bounds. Steps whose label has no alpha prefix are grouped under an
    empty-string "block" of their own.
    """
    blocks: list[tuple[str, int, int]] = []
    current: Optional[str] = None
    current_start = 1
    for idx, w in enumerate(windows, start=1):
        p = _block_prefix(w.label)
        if current is None:
            current = p
            current_start = idx
            continue
        if p != current:
            blocks.append((current, current_start, idx - 1))
            current = p
            current_start = idx
    if current is not None and windows:
        blocks.append((current, current_start, len(windows)))
    return blocks


def add_step_and_block_lines(
    fig: go.Figure,
    windows: list[StepWindow],
    x_mode: str = "time",
    yref: str = "paper",
    y_top: float = 1.0,
    y_bot: float = 0.0,
) -> None:
    """Thin solid vertical line at every step boundary; heavier line when
    the block prefix changes (AA -> BB). Positions are computed from
    ``x_mode``."""
    if not windows:
        return

    prev_prefix: Optional[str] = None
    for idx, w in enumerate(windows, start=1):
        is_block_change = prev_prefix is not None and _block_prefix(w.label) != prev_prefix
        color = BLOCK_LINE_COLOR if is_block_change else STEP_LINE_COLOR
        width = BLOCK_LINE_WIDTH if is_block_change else STEP_LINE_WIDTH
        x_start, _ = step_x_bounds(w, idx, x_mode)

        fig.add_shape(
            type="line",
            xref="x",
            yref=yref,
            x0=x_start,
            x1=x_start,
            y0=y_bot,
            y1=y_top,
            line=dict(color=color, width=width),
            layer="below",
        )
        prev_prefix = _block_prefix(w.label)

    _, x_end = step_x_bounds(windows[-1], len(windows), x_mode)
    fig.add_shape(
        type="line",
        xref="x",
        yref=yref,
        x0=x_end,
        x1=x_end,
        y0=y_bot,
        y1=y_top,
        line=dict(color=STEP_LINE_COLOR, width=STEP_LINE_WIDTH),
        layer="below",
    )


def add_step_labels(
    fig: go.Figure,
    windows: list[StepWindow],
    x_mode: str = "time",
    yref: str = "paper",
    yshift: int = 20,
) -> None:
    """Annotate the midpoint of each step with its label above the plot
    area. The first step of each block renders bold.

    Positioning uses ``yshift`` (absolute pixels above the plot area top)
    rather than a paper-coord fraction, so the step label stays the same
    distance from the data regardless of subplot height. Pairs with
    :func:`add_block_headers`, which sits higher via a larger ``yshift``.
    """
    first_of_block = {start for _, start, _ in _grouped_blocks(windows)}
    for idx, w in enumerate(windows, start=1):
        x_start, x_end = step_x_bounds(w, idx, x_mode)
        x_mid = (x_start + x_end) / 2 if x_end > x_start else x_start
        text = f"<b>{w.label}</b>" if idx in first_of_block else w.label
        fig.add_annotation(
            x=x_mid,
            y=1.0,
            yshift=yshift,
            xref="x",
            yref=yref,
            text=text,
            showarrow=False,
            font=dict(size=13, color="#000"),
            xanchor="center",
        )


def add_block_headers(
    fig: go.Figure,
    windows: list[StepWindow],
    x_mode: str = "time",
    yref: str = "paper",
    yshift: int = 56,
) -> None:
    """Bold block-letter annotations centered above each block's step span.

    Sits ~36 px above the step labels placed by :func:`add_step_labels` —
    enough clearance that the two don't visually collide even when a
    block has only one step (so block and step labels share an x).
    """
    if not windows:
        return
    for prefix, start_idx, end_idx in _grouped_blocks(windows):
        if not prefix:
            continue
        x_start, _ = step_x_bounds(windows[start_idx - 1], start_idx, x_mode)
        _, x_end = step_x_bounds(windows[end_idx - 1], end_idx, x_mode)
        fig.add_annotation(
            x=(x_start + x_end) / 2,
            y=1.0,
            yshift=yshift,
            xref="x",
            yref=yref,
            text=f"<b>{prefix}</b>",
            showarrow=False,
            font=dict(size=18, color="#000"),
            xanchor="center",
        )


def add_alternating_step_bands(
    fig: go.Figure,
    windows: list[StepWindow],
    x_mode: str = "time",
    yref: str = "paper",
) -> None:
    """Shade every other step with a faint grey band across the full plot
    height — pairs with the step boundary lines to form clear 'cells'."""
    for idx, w in enumerate(windows, start=1):
        if idx % 2 == 0:
            x_start, x_end = step_x_bounds(w, idx, x_mode)
            fig.add_shape(
                type="rect",
                xref="x",
                yref=yref,
                x0=x_start,
                x1=x_end,
                y0=0,
                y1=1,
                fillcolor=ALT_STEP_SHADE,
                line=dict(width=0),
                layer="below",
            )


def default_layout_font() -> dict:
    """Shared font/tick-color spec so every plot uses black text on white
    against Plotly's default grey axis labels."""
    return dict(
        font=dict(color="#000"),
        title_font_color="#000",
        legend=dict(font=dict(color="#000")),
        xaxis=dict(title_font=dict(color="#000"), tickfont=dict(color="#000"), linecolor="#000"),
        yaxis=dict(title_font=dict(color="#000"), tickfont=dict(color="#000"), linecolor="#000"),
    )


def add_failure_shading(
    fig: go.Figure,
    windows: list[StepWindow],
    which_steps: Optional[set[int]] = None,
    x_mode: str = "time",
    yref: str = "paper",
) -> None:
    """Shade the x-range of each failing step across the full plot height.

    If ``which_steps`` is provided, only steps whose ``step_number`` appears
    in it are shaded (used to shade only failures relevant to the currently
    plotted variable). If ``None``, shade every step where ``passed is False``.
    """
    for idx, w in enumerate(windows, start=1):
        should_shade = (
            w.passed is False if which_steps is None else w.step_number in which_steps
        )
        if not should_shade:
            continue
        x_start, x_end = step_x_bounds(w, idx, x_mode)
        fig.add_shape(
            type="rect",
            xref="x",
            yref=yref,
            x0=x_start,
            x1=x_end,
            y0=0,
            y1=1,
            fillcolor=FAIL_SHADE,
            line=dict(width=0),
            layer="below",
        )


def build_pass_fail_ribbon(
    windows: list[StepWindow],
    x_mode: str = "time",
    x_range: Optional[tuple[float, float]] = None,
    left_margin: int = 72,
    right_margin: int = 24,
) -> go.Figure:
    """A one-row horizontal ribbon that colors each step by its pass/fail.

    ``x_mode`` and ``x_range`` must match the time-series plot drawn below
    it, otherwise the ribbon's step cells won't line up vertically with
    the data they describe. ``left_margin`` / ``right_margin`` default to
    the time-series plot's own margins for the same reason — when both
    figures use ``use_container_width=True`` and share these margins,
    their plot-area pixel bounds coincide.
    """
    fig = go.Figure()
    if not windows:
        return fig

    for idx, w in enumerate(windows, start=1):
        if not w.checked:
            color = UNCHECKED_COLOR
            status = "not checked"
        elif w.passed is True:
            color = PASS_COLOR
            status = "pass"
        elif w.passed is False:
            color = FAIL_COLOR
            status = "fail"
        else:
            color = UNCHECKED_COLOR
            status = "unknown"

        x0, x1 = step_x_bounds(w, idx, x_mode)
        if x1 <= x0:
            x1 = x0 + 0.001

        fig.add_trace(
            go.Scatter(
                x=[x0, x1, x1, x0, x0],
                y=[0, 0, 1, 1, 0],
                fill="toself",
                fillcolor=color,
                line=dict(width=0),
                mode="lines",
                showlegend=False,
                hoverinfo="text",
                text=f"{w.label} — {status}",
                name=w.label,
            )
        )
        fig.add_annotation(
            x=(x0 + x1) / 2,
            y=0.5,
            text=f"<b>{w.label}</b>",
            showarrow=False,
            font=dict(size=13, color="#111"),
            xanchor="center",
            yanchor="middle",
        )

    # Thicker separators where the block prefix changes, matching the
    # time-series plot's block-change line.
    prev_prefix: Optional[str] = None
    for idx, w in enumerate(windows, start=1):
        p = _block_prefix(w.label)
        if prev_prefix is not None and p != prev_prefix:
            x_start, _ = step_x_bounds(w, idx, x_mode)
            fig.add_shape(
                type="line",
                xref="x",
                yref="paper",
                x0=x_start,
                x1=x_start,
                y0=0,
                y1=1,
                line=dict(color=BLOCK_LINE_COLOR, width=BLOCK_LINE_WIDTH),
                layer="above",
            )
        prev_prefix = p

    axis_range = list(x_range) if x_range is not None else list(full_x_range(windows, x_mode))

    fig.update_layout(
        height=64,
        margin=dict(l=left_margin, r=right_margin, t=8, b=8),
        xaxis=dict(
            showticklabels=False,
            showgrid=False,
            zeroline=False,
            range=axis_range,
            fixedrange=True,
        ),
        yaxis=dict(
            showticklabels=False,
            showgrid=False,
            zeroline=False,
            range=[0, 1],
            fixedrange=True,
        ),
        plot_bgcolor="white",
        paper_bgcolor="white",
        font=dict(size=13, color="#000"),
    )
    return fig
