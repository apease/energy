"""Self-calibration of confidences by simulating the site's own inventory.

How often a guess is right depends mostly on the inventory: a 3 kW oven is
unmistakable, while two 100 W devices on a whole-ampere meter are not.  So
confidences are calibrated per inventory: random days of use are simulated
for the listed devices, the recognizer is run on the synthetic MATE3 data, and
for each device the share of its estimated activities that overlap a true one
by at least half is recorded (with a uniform prior).  A small logistic term in
each activity's evidence (its log-likelihood ratio against the best
alternative explanation) adjusts that rate up or down.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from . import disaggregate, mate3, segment, simulate
from .profiles import Inventory

#: Simulated uses per day and typical time windows, by profile type.
USES = {
    "ShortBlockLoadProfile": (1, 3, (6, 22)),
    "ThermostaticResistiveLoadProfile": (0, 2, (6, 21)),
    "MultiStageCycleLoadProfile": (0, 1, (8, 21)),
    "ModulatedElectronicLoadProfile": (1, 2, (8, 22)),
    "LongConstantBlockLoadProfile": (1, 2, (6, 22)),
}


def random_scenario(inv: Inventory, rng: np.random.Generator, day: str = "2026-01-15",
                    hours: int = 18, intensity: float = 1.0) -> Dict:
    """A random day of use.  ``intensity`` scales how often each device is used:
    0 leaves only the always-on and cycling loads, 2 doubles the uses on average.
    At 1 the draws are the same as before the setting existed."""
    start = dt.datetime.fromisoformat(f"{day}T06:00:00")
    events = []
    for dev in inv.devices:
        p = dev.profile
        if p.profile not in USES:
            continue
        lo_n, hi_n, (h0, h1) = USES[p.profile]
        if intensity == 1.0:
            uses = int(rng.integers(lo_n, hi_n + 1))
        else:
            uses = int(rng.poisson(max(0.0, intensity) * (lo_n + hi_n) / 2.0))
        for _ in range(uses):
            lo_s, hi_s = p.session_range()
            hi_s = min(hi_s, 4 * 3600)
            secs = float(rng.uniform(lo_s, lo_s + 0.5 * (hi_s - lo_s)))
            hour = float(rng.uniform(h0, h1))
            when = start.replace(hour=int(hour), minute=int((hour % 1) * 60))
            events.append({"device": dev.id, "at": when.strftime("%H:%M"),
                           "minutes": max(1.0, round(secs / 60, 1))})
    return {"start": start.isoformat(), "hours": hours, "unlisted_w": float(rng.uniform(5, 30)),
            "events": events}


def collect(inv: Inventory, days: int, seed: int, workdir: Path,
            settings: Optional[disaggregate.Settings] = None) -> List[Tuple[str, float, float]]:
    """(device id, evidence, correct) for every estimated activity."""
    rng = np.random.default_rng(seed)
    out: List[Tuple[str, float, float]] = []
    for i in range(days):
        scen = random_scenario(inv, rng)
        t, w, split, truth = simulate.simulate(inv, scen, seed=seed + i)
        sd = workdir / f"calib_{seed}_{i}.csv"
        dc = mate3.DCShunt.from_dict(inv.dc_shunt) if inv.dc_shunt else None
        simulate.encode_sd_csv(t, w, split, sd, fndc=dc is not None)
        ser = mate3.read_sd_csv([sd], dc=mate3.DCShunt("A") if dc else None)
        sd.unlink()
        res = disaggregate.recognize(segment.segment(ser), inv, ser.resolution_w, settings)
        for a in res.activities:
            if a.device.profile.always_on:
                continue
            iv = [(x.start, x.end) for x in truth if x.device == a.device.id]
            ov = sum(max(0.0, min(b, a.end) - max(c, a.start)) for c, b in iv) / max(a.duration, 1e-6)
            out.append((a.device.id, a.evidence, 1.0 if ov >= 0.5 else 0.0))
    return out


def fit(samples: List[Tuple[str, float, float]], devices: List[str]) -> Dict:
    rate = {}
    for d in devices:
        ys = [y for dev, _, y in samples if dev == d]
        if ys:                     # always-on devices produce no samples
            rate[d] = (sum(ys) + 1) / (len(ys) + 2)
    best = (-math.inf, 0.0)
    for wgt in np.arange(0.0, 3.01, 0.25):
        ll = 0.0
        for dev, ev, y in samples:
            p = _conf(rate[dev], ev, wgt)
            ll += y * math.log(p) + (1 - y) * math.log(1 - p)
        if ll > best[0]:
            best = (ll, float(wgt))
    n = len(samples)
    return {"device_precision": {d: round(r, 3) for d, r in rate.items()},
            "evidence_weight": best[1], "activities": n,
            "mean_log_loss": round(-best[0] / max(n, 1), 3)}


def _conf(rate: float, evidence: float, weight: float) -> float:
    rate = min(max(rate, 1e-3), 1 - 1e-3)
    logit = math.log(rate / (1 - rate)) + weight * max(-5.0, min(5.0, evidence)) / 5.0
    return min(max(1 / (1 + math.exp(-logit)), 1e-3), 1 - 1e-3)


def apply(result: disaggregate.Result, calib: Dict) -> None:
    rates, wgt = calib["device_precision"], calib["evidence_weight"]
    for a in result.activities:
        if a.device.profile.always_on:
            a.confidence = 0.99
        elif a.device.id in rates:
            a.confidence = _conf(rates[a.device.id], a.evidence, wgt)


def save(calib: Dict, path: Path) -> None:
    Path(path).write_text(json.dumps(calib, indent=2))


def load(path: Path) -> Dict:
    return json.loads(Path(path).read_text())
