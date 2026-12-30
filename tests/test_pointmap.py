"""Tests for ``src/viz/data/pointmap.py`` against the real pointmap CSVs
in ``tests/conformance_tests/``.

Covers the three pointmap variants committed to this repo:

- ``foo``: standard header + ``Tolerance`` column present (outputs have
  per-point tolerances; inputs leave it blank).
- ``foo_units``: header + ``Tolerance`` column **absent entirely**. This is
  the regression case for Tim's PR #64 comment at ``pointmap.py:56`` —
  the loader used to raise ``KeyError: 'Tolerance'`` here.
- ``vav_rh``: a differently-worded header block ("Equipment Test" /
  "Applicable Version of ASHRAE Guideline 36" / "Point Mapping Revised
  Date" in the three preamble rows instead of "Description" / "Version"
  / "Date"), and Type strings like ``"Input (write)"`` / ``"Output
  (read)"`` instead of ``"analog-input"`` / ``"analog-output"``.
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


@pytest.fixture
def vav_rh_pointmap_path() -> Path:
    return (
        _CONFORMANCE_TESTS
        / "vav_rh"
        / "config"
        / "2025-08-26 - VAVRH Point Mapping File - CDL - RevisedBlock.csv"
    )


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


# --------------------------------------------------------------------------
# vav_rh — different preamble labels + different Type strings
# --------------------------------------------------------------------------


def test_vav_rh_pointmap_loads(vav_rh_pointmap_path):
    """The three preamble rows carry different labels than ``foo`` /
    ``foo_units`` — but the loader skips them positionally
    (``HEADER_ROW_INDEX = 3``), so their content is irrelevant."""
    pm = load_pointmap(vav_rh_pointmap_path)
    assert len(pm) > 0
    assert list(pm.columns) == ["long_name", "kind", "unit", "tolerance"]


def test_vav_rh_pointmap_handles_parenthesized_types(vav_rh_pointmap_path):
    """``"Input (write)"`` / ``"Output (read)"`` must map to input / output
    (substring match on lowercased string)."""
    pm = load_pointmap(vav_rh_pointmap_path)
    assert pm.loc["ZoneTemp", "kind"] == "input"
    assert pm.loc["CoolLoopOut", "kind"] == "output"


def test_vav_rh_pointmap_reads_numeric_tolerance(vav_rh_pointmap_path):
    """VAVRH outputs have numeric tolerances (0.05, 5, ...); inputs leave
    the Tolerance cell blank. Both paths should populate correctly."""
    pm = load_pointmap(vav_rh_pointmap_path)
    assert pm.loc["CoolLoopOut", "tolerance"] == pytest.approx(0.05)
    assert pm.loc["CoolMaxAir", "tolerance"] == pytest.approx(5.0)
    assert pd.isna(pm.loc["ZoneTemp", "tolerance"])
