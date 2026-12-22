"""Synthetic household load, encoded as MATE3 SD-card records, for testing.

A scenario lists usage events (device, start time, minutes).  Devices with a
cyclic or always-on profile run all day without being listed.  Each device's
power trace follows its profile type; the traces are summed and encoded as FXR
(one 120 V leg) or Radian (two 120 V legs) Data Stream records with whole-amp
currents, exactly as the MATE3 would log them.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from .profiles import Device, Inventory

ALL_DAY = {"CyclicMotorLoadProfile", "AlwaysOnBaselineLoadProfile"}
SPLIT_PHASE_W = 1800.0          # devices this powerful are taken to be 240 V


@dataclass
class TruthInterval:
    device: str
    start: float
    end: float


def _rng_power(rng: np.random.Generator, lo: float, hi: float) -> float:
    return float(rng.uniform(lo + 0.25 * (hi - lo), hi - 0.25 * (hi - lo))) if hi > lo else lo


def _device_trace(dev: Device, t0: float, n: int, step: float, events: List[Tuple[float, float]],
                  rng: np.random.Generator) -> Tuple[np.ndarray, List[TruthInterval]]:
    p = dev.profile
    w = np.full(n, float(np.mean(p.standby)))
    truth: List[TruthInterval] = []
    rated = [_rng_power(rng, s.lo, s.hi) for s in p.states]

    def put(a: float, b: float, watts: float) -> None:
        i, j = int((a - t0) / step), int((b - t0) / step)
        i, j = max(i, 0), min(j, n)
        if j > i:
            w[i:j] = watts

    def surge(a: float, watts: float) -> None:
        i = int((a - t0) / step)
        if 0 <= i < n and p.surge_ratio > 1.0:
            w[i] = watts * p.surge_ratio

    end_t = t0 + n * step
    if p.profile == "AlwaysOnBaselineLoadProfile":
        w[:] = rated[0]
        truth.append(TruthInterval(dev.id, t0, end_t))
        return w, truth

    if p.profile == "CyclicMotorLoadProfile":
        s = p.states[0]
        t = t0 + rng.uniform(0, s.max_s)
        defrost_done = len(p.states) < 2
        while t < end_t:
            on = rng.uniform(s.min_s, s.min_s + 0.4 * (s.max_s - s.min_s))
            put(t, t + on, rated[0])
            surge(t, rated[0])
            truth.append(TruthInterval(dev.id, t, min(t + on, end_t)))
            t += on
            if not defrost_done and t > t0 + 0.5 * n * step:
                ds = p.states[1]
                d = rng.uniform(ds.min_s, ds.max_s)
                put(t + 60, t + 60 + d, rated[1])
                truth.append(TruthInterval(dev.id, t + 60, min(t + 60 + d, end_t)))
                t += 60 + d
                defrost_done = True
            gap = {"WellPump": rng.uniform(1200, 5400), "SumpPump": rng.uniform(1800, 7200)}.get(
                p.sumo_class, on * rng.uniform(1.2, 2.5))
            t += gap
        return w, truth

    for start, minutes in events:
        a, b = start, start + minutes * 60
        truth.append(TruthInterval(dev.id, a, min(b, end_t)))
        if p.profile in ("ShortBlockLoadProfile", "LongConstantBlockLoadProfile"):
            put(a, b, rated[0])
            surge(a, rated[0])
        elif p.profile == "ModulatedElectronicLoadProfile":
            i, j = max(int((a - t0) / step), 0), min(int((b - t0) / step), n)
            if j > i:
                walk = np.cumsum(rng.normal(0, 0.02, j - i))
                ripple = np.clip(1 + 0.15 * np.sin(np.arange(j - i) / 40.0) + walk - walk.mean(), 0.6, 1.4)
                w[i:j] = rated[0] * ripple
        elif p.profile == "ThermostaticResistiveLoadProfile":
            el = p.states[0]
            if len(p.states) == 1:
                put(a, b, rated[0])
            elif p.states[1].name == "keep_warm":          # coffee maker
                brew = min(b, a + rng.uniform(el.min_s, el.max_s))
                put(a, brew, rated[0])
                put(brew, b, rated[1])
            else:                                         # block, then pulses
                t = a + min((b - a) * 0.3, el.max_s * 0.5)
                put(a, t, rated[0])
                while t < b:
                    off = rng.uniform(30, 90)
                    put(t, min(t + off, b), rated[1])
                    t += off
                    on = rng.uniform(30, 90)
                    put(t, min(t + on, b), rated[0])
                    t += on
        elif p.profile == "MultiStageCycleLoadProfile":
            order = list(range(len(p.states)))
            if p.sumo_class == "Dishwasher":
                order = [0, 1, 0, 1]
            elif p.sumo_class == "ClothesWashingMachine":
                order = [0, 1, 0, 1, 3]
            elif p.sumo_class == "ClothesDryer":
                order = [0, 1, 0, 1, 0, 1]
            weights = np.array([p.states[k].min_s + p.states[k].max_s for k in order], dtype=float)
            durs = weights / weights.sum() * (b - a)
            t = a
            for k, d in zip(order, durs):
                put(t, t + d, rated[k])
                t += d
    return w, truth


def load_scenario(path: Path) -> Dict:
    return json.loads(Path(path).read_text())


def simulate(inv: Inventory, scenario: Dict, seed: int = 1, step: float = 1.0
             ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, List[TruthInterval]]:
    """Return sample times, total watts, the 240 V share of each sample, and the truth."""
    rng = np.random.default_rng(seed)
    start = dt.datetime.fromisoformat(scenario["start"])
    t0 = start.replace(tzinfo=dt.timezone.utc).timestamp()
    n = int(scenario["hours"] * 3600 / step)
    t = t0 + np.arange(n) * step
    events: Dict[str, List[Tuple[float, float]]] = {}
    for e in scenario.get("events", []):
        hh, mm = (int(x) for x in e["at"].split(":"))
        when = start.replace(hour=hh, minute=mm).replace(tzinfo=dt.timezone.utc).timestamp()
        events.setdefault(e["device"], []).append((when, float(e["minutes"])))
    total = np.zeros(n)
    split = np.zeros(n)
    truth: List[TruthInterval] = []
    for dev in inv.devices:
        if dev.profile.profile not in ALL_DAY and dev.id not in events:
            continue
        w, tr = _device_trace(dev, t0, n, step, events.get(dev.id, []), rng)
        total += w
        if max(s.hi for s in dev.profile.states) >= SPLIT_PHASE_W:
            split += w
        truth += tr
    total += scenario.get("unlisted_w", 15.0) + rng.normal(0, 2.0, n)
    return t, np.clip(total, 0, None), split, truth


def _checksum(fields: List[str]) -> str:
    return f"{sum(int(c) for f in fields for c in f if c.isdigit()):03d}"


#: The simulated inverter's DC draw: AC load / efficiency + idle consumption.
SIM_EFFICIENCY = 0.93
SIM_IDLE_W = 30.0


def _fndc_fields(dc_w: float, vbatt: float) -> List[str]:
    """A FLEXnet DC record with shunt A on the inverter cable (discharging)."""
    amps = -dc_w / vbatt
    status = 8 if amps < 0 else 0
    f = ["02", "4", f"{min(9999, int(round(abs(amps) * 10))):04d}", "0000", "0000", "00", "00000",
         f"{int(round(vbatt * 10)):03d}", "085", "011", f"{status:02d}", "35"]
    return f + [_checksum(f)]


def encode_sd_csv(t: np.ndarray, w: np.ndarray, split: np.ndarray, out: Path,
                  inverter: str = "fxr", seed: int = 2, fndc: bool = False) -> None:
    """Write MATE3 Excel-mode SD-card rows with whole-amp currents.

    With ``fndc``, each sample also gets a FLEXnet DC record whose shunt A
    measures the inverter's battery cable in tenths of an ampere.
    """
    rng = np.random.default_rng(seed)
    with open(out, "w", newline="") as fh:
        wr = csv.writer(fh)
        for ti, wi, si in zip(t, w, split):
            d = dt.datetime.fromtimestamp(ti, tz=dt.timezone.utc)
            date_s, time_s = f"{d.month}/{d.day:02d}/{d.year % 100:02d}", d.strftime("%H:%M:%S")
            if inverter == "fxr":
                v = 120 + int(rng.integers(-1, 2))
                amps = min(99, int(round(wi / v)))
                f = ["00", "5", f"{amps:02d}", "00", "00", "000", f"{v:03d}", "00", "02",
                     "000", "00", "512", "000", "000"]
                wr.writerow([date_s, time_s] + f + [_checksum(f)])
                if fndc:
                    vb = 51.2 + float(rng.normal(0, 0.05)) - 0.00005 * wi
                    dcw = wi / SIM_EFFICIENCY + SIM_IDLE_W + float(rng.normal(0, 2.0))
                    wr.writerow([date_s, time_s] + _fndc_fields(dcw, vb))
            else:
                v1, v2 = 120 + int(rng.integers(-1, 2)), 120 + int(rng.integers(-1, 2))
                l1 = (wi - si) * 0.6 + si / 2                 # 120 V loads lean to L1
                l2 = (wi - si) * 0.4 + si / 2
                a1, a2 = min(99, int(round(l1 / v1))), min(99, int(round(l2 / v2)))
                f = ["01", "6", f"{a1:02d}", "00", "00", "00", "000", "000", f"{v1:03d}",
                     f"{a2:02d}", "00", "00", "00", "000", "000", f"{v2:03d}", "02", "000",
                     "00", "512", "000", "000"]
                wr.writerow([date_s, time_s] + f + [_checksum(f)])
                if fndc:
                    vb = 51.2 + float(rng.normal(0, 0.05)) - 0.00005 * wi
                    dcw = wi / SIM_EFFICIENCY + SIM_IDLE_W + float(rng.normal(0, 2.0))
                    wr.writerow([date_s, time_s] + _fndc_fields(dcw, vb))


def evaluate(activities, truth: List[TruthInterval], devices: List[str]) -> Dict[str, Dict[str, float]]:
    """Time-overlap precision, recall and F1 of estimated against true operation, per device."""
    def total(iv):
        return sum(b - a for a, b in iv)

    def overlap(x, y):
        s = 0.0
        for a, b in x:
            for c, d in y:
                s += max(0.0, min(b, d) - max(a, c))
        return s

    out = {}
    for dev in devices:
        est = [(a.start, a.end) for a in activities if a.device.id == dev]
        tru = [(x.start, x.end) for x in truth if x.device == dev]
        tp = overlap(est, tru)
        p = tp / total(est) if est else (1.0 if not tru else 0.0)
        r = tp / total(tru) if tru else (1.0 if not est else 0.0)
        f1 = 2 * p * r / (p + r) if p + r else 0.0
        out[dev] = {"precision": round(p, 3), "recall": round(r, 3), "f1": round(f1, 3),
                    "true_min": round(total(tru) / 60, 1), "est_min": round(total(est) / 60, 1)}
    return out
