"""Long-term history: energy and state of charge in 5-minute buckets, kept in SQLite.

The live store keeps only the last 26 hours.  ``History`` integrates every
per-sample summary into 5-minute buckets (watt hours of solar, generator,
grid, loads, battery in and out; state of charge average, minimum and
maximum) and writes each bucket to a SQLite file when it closes, so the
monitor can show days, weeks, months and years, OPTICS RE style.  Times are
the MATE3's clock, as everywhere in the monitor.

Replaying SD-card logs (``--replay``) fills the history for their period; a
bucket written twice is replaced, not doubled.  ``backfill_demo`` writes a
simulated past for the demo, marked as such.
"""

from __future__ import annotations

import calendar
import datetime as dt
import math
import sqlite3
import threading
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

BUCKET_S = 300
ENERGY = ("solar_wh", "generator_wh", "grid_wh", "load_wh", "bat_in_wh", "bat_out_wh", "pv_wh")
SCHEMA = """
CREATE TABLE IF NOT EXISTS buckets (
  t INTEGER PRIMARY KEY,           -- start of the 5-minute bucket, MATE3 clock (s)
  solar_wh REAL, generator_wh REAL, grid_wh REAL, load_wh REAL,
  bat_in_wh REAL, bat_out_wh REAL, pv_wh REAL,
  soc_avg REAL, soc_min REAL, soc_max REAL, battery_v REAL,
  seconds REAL,                    -- seconds of data in the bucket
  simulated INTEGER DEFAULT 0
);
"""
PERIODS = ("day", "week", "month", "year")


def _utc(t: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc)


def _ts(d: dt.datetime) -> int:
    return int(d.replace(tzinfo=dt.timezone.utc).timestamp()) if d.tzinfo is None else int(d.timestamp())


def period_range(period: str, end: float) -> Dict:
    """[t0, t1), the bucket edges for energy bars, and the SOC resolution, for a
    period containing (or ending on) the day of ``end``."""
    day = _utc(end).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "day":
        t0 = _ts(day)
        return {"t0": t0, "t1": t0 + 86400, "edges": [t0 + 3600 * h for h in range(25)], "soc_s": 300,
                "label": day.strftime("%a %d %b %Y")}
    if period == "week":
        t0 = _ts(day) - 6 * 86400
        return {"t0": t0, "t1": t0 + 7 * 86400, "edges": [t0 + 86400 * d for d in range(8)], "soc_s": 3600,
                "label": f"{_utc(t0).strftime('%d %b')} – {day.strftime('%d %b %Y')}"}
    if period == "month":
        first = day.replace(day=1)
        n = calendar.monthrange(first.year, first.month)[1]
        t0 = _ts(first)
        return {"t0": t0, "t1": t0 + n * 86400, "edges": [t0 + 86400 * d for d in range(n + 1)], "soc_s": 3 * 3600,
                "label": first.strftime("%B %Y")}
    if period == "year":
        edges = [_ts(dt.datetime(day.year, m, 1)) for m in range(1, 13)] + [_ts(dt.datetime(day.year + 1, 1, 1))]
        return {"t0": edges[0], "t1": edges[-1], "edges": edges, "soc_s": 86400, "label": str(day.year)}
    raise ValueError(f"period must be one of {', '.join(PERIODS)}")


class History:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.cur: Optional[Dict] = None
        self.last: Optional[Dict] = None

    # -- recording ---------------------------------------------------------------------------
    def backfill_demo_on_first_sample(self, cfg: Dict, days: int = 400) -> None:
        """For the demo: when the first sample arrives, simulate the days before it."""
        self._demo = (cfg, days)

    def add(self, s: Dict) -> None:
        """Integrate one per-sample summary (from Store) into its bucket."""
        t = s["t"]
        demo = getattr(self, "_demo", None)
        if demo:
            self._demo = None
            threading.Thread(target=self.backfill_demo, args=(demo[0], t - t % 86400, demo[1]), daemon=True).start()
        with self.lock:
            prev, self.last = self.last, s
            if prev is None or t <= prev["t"]:
                return
            dt_s = min(t - prev["t"], 60.0)          # a gap in the data is not counted as energy
            key = int(t - t % BUCKET_S)
            if self.cur is not None and self.cur["t"] != key:
                self._write(self.cur)
                self.cur = None
            if self.cur is None:
                self.cur = {"t": key, **{k: 0.0 for k in ENERGY}, "soc_sum": 0.0, "soc_s": 0.0,
                            "soc_min": None, "soc_max": None, "v_sum": 0.0, "v_s": 0.0, "seconds": 0.0}
            c, h = self.cur, dt_s / 3600.0
            c["solar_wh"] += (prev.get("solar_w") or 0) * h
            c["generator_wh"] += (prev.get("generator_w") or 0) * h
            c["grid_wh"] += (prev.get("grid_w") or 0) * h
            c["load_wh"] += (prev.get("load_w") or 0) * h
            c["pv_wh"] += (prev.get("pv_w") or 0) * h
            b = prev.get("battery_w") or 0
            c["bat_in_wh" if b > 0 else "bat_out_wh"] += abs(b) * h
            soc = prev.get("soc")
            if soc is not None:
                c["soc_sum"] += soc * dt_s
                c["soc_s"] += dt_s
                c["soc_min"] = soc if c["soc_min"] is None else min(c["soc_min"], soc)
                c["soc_max"] = soc if c["soc_max"] is None else max(c["soc_max"], soc)
            if prev.get("battery_v"):
                c["v_sum"] += prev["battery_v"] * dt_s
                c["v_s"] += dt_s
            c["seconds"] += dt_s

    def _write(self, c: Dict) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO buckets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
            (c["t"], *[round(c[k], 3) for k in ENERGY],
             c["soc_sum"] / c["soc_s"] if c["soc_s"] else None, c["soc_min"], c["soc_max"],
             c["v_sum"] / c["v_s"] if c["v_s"] else None, c["seconds"]))
        self.db.commit()

    def flush(self) -> None:
        with self.lock:
            if self.cur is not None:
                self._write(self.cur)

    # -- reading -----------------------------------------------------------------------------
    def span(self) -> Dict:
        with self.lock:
            lo, hi, n, sim = self.db.execute(
                "SELECT MIN(t), MAX(t), COUNT(*), SUM(simulated) FROM buckets").fetchone()
        return {"first": lo, "last": hi, "buckets": n, "simulated": sim or 0}

    def query(self, period: str, end: Optional[float] = None) -> Dict:
        """Energy per bar (kWh) and state of charge over a period."""
        if end is None:
            end = self.span()["last"] or 0
        r = period_range(period, end)
        with self.lock:
            rows = self.db.execute(
                "SELECT t, solar_wh, generator_wh, grid_wh, load_wh, bat_in_wh, bat_out_wh, pv_wh, "
                "soc_avg, soc_min, soc_max, seconds, simulated FROM buckets WHERE t >= ? AND t < ? ORDER BY t",
                (r["t0"], r["t1"])).fetchall()
        edges = r["edges"]
        bars = [{"t": edges[i], "t_end": edges[i + 1], **{k.replace("_wh", "_kwh"): 0.0 for k in ENERGY},
                 "seconds": 0.0} for i in range(len(edges) - 1)]
        soc_s = r["soc_s"]
        soc: Dict[int, Dict] = {}
        sim = 0
        j = 0
        for row in rows:
            t = row[0]
            while j + 1 < len(edges) - 1 and t >= edges[j + 1]:
                j += 1
            b = bars[j]
            for k, v in zip(ENERGY, row[1:8]):
                b[k.replace("_wh", "_kwh")] += (v or 0) / 1000.0
            b["seconds"] += row[11] or 0
            sim += row[12] or 0
            if row[8] is not None:
                key = t - (t - r["t0"]) % soc_s
                p = soc.setdefault(key, {"t": key, "sum": 0.0, "n": 0, "min": 100.0, "max": 0.0})
                p["sum"] += row[8]; p["n"] += 1
                p["min"] = min(p["min"], row[9] if row[9] is not None else row[8])
                p["max"] = max(p["max"], row[10] if row[10] is not None else row[8])
        for b in bars:
            b["coverage"] = round(b.pop("seconds") / max(1.0, b["t_end"] - b["t"]), 3)
            for k in list(b):
                if k.endswith("_kwh"):
                    b[k] = round(b[k], 3)
        socs = [{"t": p["t"], "avg": round(p["sum"] / p["n"], 1), "min": p["min"], "max": p["max"]}
                for _, p in sorted(soc.items())]
        tot = {k.replace("_wh", "_kwh"): round(sum(b[k.replace("_wh", "_kwh")] for b in bars), 2) for k in ENERGY}
        tot["generation_kwh"] = round(tot["solar_kwh"] + tot["generator_kwh"] + tot["grid_kwh"], 2)
        tot["consumption_kwh"] = tot["load_kwh"]
        tot["solar_share"] = round(tot["solar_kwh"] / tot["generation_kwh"], 3) if tot["generation_kwh"] else None
        return {"period": period, "label": r["label"], "t0": r["t0"], "t1": r["t1"], "bars": bars, "soc": socs,
                "totals": tot, "simulated_buckets": sim, "span": self.span()}

    # -- demo ----------------------------------------------------------------------------------
    def backfill_demo(self, cfg: Dict, end_t: float, days: int = 400, seed: int = 11) -> int:
        """Write a simulated past (5-minute buckets, marked simulated) for the
        ``days`` before ``end_t``, unless the history already has data there."""
        start = end_t - end_t % 86400 - days * 86400
        with self.lock:
            n = self.db.execute("SELECT COUNT(*) FROM buckets WHERE t < ?", (end_t,)).fetchone()[0]
        if n:
            return 0
        from . import config as cfgmod
        rng = np.random.default_rng(seed)
        eq = cfg["equipment"]
        bat = eq["battery"]
        pv_rated = cfgmod.pv_rated_w(cfg) or 3000.0
        cap_wh = float(bat.get("capacity_ah", 200)) * float(bat.get("nominal_v", 48))
        gen_w = float((eq.get("generator") or {}).get("rated_w") or 0)
        source = "grid_wh" if any(i.get("ac_input") == "grid" for i in eq.get("inverters") or []) and not gen_w \
            else "generator_wh"
        soc, gen_on = 70.0, False
        rows = []
        cloud = 1.0
        for k in range(int((end_t - end_t % BUCKET_S - start) // BUCKET_S)):
            t = start + k * BUCKET_S
            d = _utc(t)
            h = d.hour + d.minute / 60
            if d.hour == 0 and d.minute == 0:
                cloud = float(np.clip(rng.beta(4, 1.6), 0.15, 1.0))     # each day's weather
            season = 0.72 + 0.28 * math.cos(2 * math.pi * (d.timetuple().tm_yday - 172) / 365)
            daylen = 12 + 3 * math.cos(2 * math.pi * (d.timetuple().tm_yday - 172) / 365)
            rise = 12.5 - daylen / 2
            sun = max(0.0, math.sin(math.pi * (h - rise) / daylen)) ** 1.3
            pv = 0.8 * pv_rated * sun * cloud * season * (0.85 + 0.15 * rng.random())
            load = 180 + 120 * (6 <= h < 8) + 380 * (17 <= h < 22) + 900 * (rng.random() < 0.06)
            if gen_w and soc < 30:
                gen_on = True
            if gen_on and soc > 80:
                gen_on = False
            charge = min(2400.0, gen_w - load) if gen_on else 0.0
            if soc > 98:
                pv = min(pv, load / 0.93 + 40)
            batt = pv * 0.97 + charge * 0.9 - (0 if gen_on else load / 0.93 + 30)
            wh = batt * BUCKET_S / 3600
            soc0 = soc
            soc = float(np.clip(soc + wh / cap_wh * 100, 0, 100))
            row = {"solar_wh": pv * 0.97 / 12, "generator_wh": 0.0, "grid_wh": 0.0, "load_wh": load / 12,
                   "bat_in_wh": max(0.0, wh), "bat_out_wh": max(0.0, -wh), "pv_wh": pv / 12}
            row[source] = (load + charge) / 12 if gen_on else 0.0
            v = float(bat.get("cells_in_series", 16)) * (3.0 + 0.3 * soc / 100)
            rows.append((t, *[round(row[e], 2) for e in ENERGY], round((soc0 + soc) / 2, 1), min(soc0, soc),
                         max(soc0, soc), round(v, 2), float(BUCKET_S), 1))
        with self.lock:
            self.db.executemany("INSERT OR IGNORE INTO buckets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.db.commit()
        return len(rows)
