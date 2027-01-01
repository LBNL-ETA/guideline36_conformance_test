"""Tests for ``src/viz/data/pointmap.py`` against the real pointmap CSVs
in ``tests/conformance_tests/``.

Covers the two pointmap variants committed to this repo:

- ``foo``: standard header + ``Tolerance`` column present (outputs have
  per-point tolerances; inputs leave it blank).
- ``foo_units``: header + ``Tolerance`` column **absent entirely**. This is
  the regression case for the PR #64 comment at ``pointmap.py:56`` —
  the loader used to raise ``KeyError: 'Tolerance'`` here.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from viz.data.pointmap import load_pointmap


_CONFORMANCE_TESTS = Path(__file__).parent / "conformance_tests"


@pytest.fixture
def foo_pointmap_path() -> Path:
    return _CONFORMANCE_TESTS / "foo" / "config" / "pointmap-foo.csv"


@pytest.fixture
def foo_units_pointmap_path() -> Path:
    return _CONFORMANCE_TESTS / "foo_units" / "config" / "pointmap-foo-units.csv"


# --------------------------------------------------------------------------
# foo — Tolerance column present
# --------------------------------------------------------------------------


def test_foo_pointmap_loads(foo_pointmap_path):
    pm = load_pointmap(foo_pointmap_path)
    assert len(pm) > 0
    assert list(pm.columns) == ["long_name", "kind", "unit", "tolerance"]
    assert pm.index.name == "short_name"


def test_foo_pointmap_classifies_inputs_and_outputs(foo_pointmap_path):
    """``analog-input`` → input, ``analog-output`` → output (via
    substring match on the lowercased Type column)."""
    pm = load_pointmap(foo_pointmap_path)
    assert pm.loc["ts_u1", "kind"] == "input"
    assert pm.loc["ts_y1", "kind"] == "output"


def test_foo_pointmap_reads_tolerance_column(foo_pointmap_path):
    """Outputs carry a numeric Tolerance (``0`` in this CSV), inputs leave
    the field blank — both cases must come through intact. (A mixed-dtype
    column promotes blank cells to NaN, so we use ``pd.isna`` rather than
    ``is None`` for the missing-value check.)"""
    pm = load_pointmap(foo_pointmap_path)
    assert pm.loc["ts_y1", "tolerance"] == 0.0
    assert pd.isna(pm.loc["ts_u1", "tolerance"])


# --------------------------------------------------------------------------
# foo_units — regression for Tim's PR #64 Tolerance-column crash
# --------------------------------------------------------------------------


def test_foo_units_pointmap_loads_without_tolerance_column(foo_units_pointmap_path):
    """Regression test for Tim's PR #64 comment at ``pointmap.py:56``:
    ``load_pointmap`` used to raise ``KeyError: 'Tolerance'`` when the CSV
    omitted that column. It must now load cleanly, with ``tolerance`` set
    to ``None`` for every row."""
    pm = load_pointmap(foo_units_pointmap_path)
    assert len(pm) > 0
    assert pm["tolerance"].isna().all()


def test_foo_units_pointmap_preserves_other_columns(foo_units_pointmap_path):
    """Missing-Tolerance fallback must not disturb the other derived
    columns: long_name, kind, unit should all parse normally."""
    pm = load_pointmap(foo_units_pointmap_path)
    assert pm.loc["ts_u1", "unit"] == "F"
    assert pm.loc["ts_u1", "long_name"] == "Temperature"
    assert pm.loc["ts_u1", "kind"] == "input"
    assert pm.loc["ts_y1", "kind"] == "output"
