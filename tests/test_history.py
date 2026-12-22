"""Tests for the long-term energy and state-of-charge history."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from monitor.history import History, period_range  # noqa: E402

DAY = 1797811200          # 2026-12-21 00:00 on the MATE3's clock


def _feed(h, t0, seconds, solar=1000.0, load=400.0, soc=80.0, step=1.0):
    t = t0
    while t <= t0 + seconds:
        h.add({"t": t, "solar_w": solar, "load_w": load, "battery_w": solar - load, "generator_w": 0.0,
               "grid_w": 0.0, "pv_w": solar, "soc": soc, "battery_v": 52.0})
        t += step
    h.flush()


def test_energy_is_integrated_into_buckets(tmp_path):
    h = History(tmp_path / "h.sqlite")
    _feed(h, DAY + 10 * 3600, 3600)                         # one hour at 1 kW solar, 400 W load
    d = h.query("day", DAY + 12 * 3600)
    assert d["totals"]["solar_kwh"] == pytest.approx(1.0, abs=0.01)
    assert d["totals"]["load_kwh"] == pytest.approx(0.4, abs=0.01)
    assert d["totals"]["bat_in_kwh"] == pytest.approx(0.6, abs=0.01)
    ten = d["bars"][10]
    assert ten["solar_kwh"] == pytest.approx(1.0, abs=0.01) and ten["coverage"] == pytest.approx(1.0, abs=0.01)
    assert d["bars"][9]["solar_kwh"] == 0 and len(d["bars"]) == 24
    assert d["soc"] and all(p["avg"] == 80.0 for p in d["soc"])


def test_gaps_are_not_counted_and_replays_do_not_double(tmp_path):
    h = History(tmp_path / "h.sqlite")
    _feed(h, DAY + 3600, 600)
    h.add({"t": DAY + 7200, "solar_w": 5000.0, "load_w": 0, "battery_w": 0, "soc": 50})  # after a 1 h gap
    first = h.query("day", DAY)["totals"]["solar_kwh"]
    h2 = History(tmp_path / "h.sqlite")                     # the same data again, e.g. a second --replay
    _feed(h2, DAY + 3600, 600)
    assert h2.query("day", DAY)["totals"]["solar_kwh"] == pytest.approx(first)
    assert first < 0.2                                      # the gap counted at most 60 s


def test_periods_cover_the_calendar():
    assert len(period_range("day", DAY + 5)["edges"]) == 25
    w = period_range("week", DAY + 5)
    assert w["t1"] == DAY + 86400 and len(w["edges"]) == 8
    m = period_range("month", DAY)
    assert m["label"] == "December 2026" and len(m["edges"]) == 32
    y = period_range("year", DAY)
    assert y["label"] == "2026" and len(y["edges"]) == 13


def test_demo_backfill_is_marked_simulated(tmp_path):
    h = History(tmp_path / "h.sqlite")
    cfg = {"equipment": {"battery": {"capacity_ah": 200, "nominal_v": 48, "cells_in_series": 16},
                         "pv_arrays": [{"panels": 8, "panel_w": 300}], "inverters": [{"ac_input": "generator"}],
                         "generator": {"rated_w": 7500}}}
    n = h.backfill_demo(cfg, DAY, days=10)
    assert n == 10 * 288
    d = h.query("week", DAY - 1)
    assert d["simulated_buckets"] == 7 * 288 and d["totals"]["solar_kwh"] > 0
    assert h.backfill_demo(cfg, DAY, days=10) == 0          # never over existing history
