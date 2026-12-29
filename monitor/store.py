"""Live state: recent MATE3 records, per-second power summaries and the latest device status."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Tuple

from loadid import mate3 as lmate3

from . import config as cfgmod
from .records import decode


@dataclass
class Frame:
    """All records that share one timestamp (one MATE3 sample)."""

    t: float
    raw: Dict[Tuple[str, int], List[str]] = field(default_factory=dict)
    dec: Dict[Tuple[str, int], Dict] = field(default_factory=dict)


def summarize(fr: Frame, cfg: Dict, dc_fit: Optional[Tuple[float, float]]) -> Dict:
    """Power flows and battery state for one frame."""
    invs = [d for d in fr.dec.values() if d["kind"] == "inverter"]
    ccs = [d for d in fr.dec.values() if d["kind"] == "charge_controller"]
    mons = [d for d in fr.dec.values() if d["kind"] == "battery_monitor"]
    eq = cfg["equipment"]
    vb = (mons[0]["battery_v"] if mons else ccs[0]["battery_v"] if ccs
          else invs[0]["battery_v"] if invs else None)
    # The highest battery reading of any device: a battery disconnecting under
    # charge shows as a brief spike that one device may catch and another miss.
    readings = [d["battery_v"] for d in mons + ccs + invs if d.get("battery_v")]
    out = {"t": fr.t, "battery_v": vb, "battery_v_max": max(readings) if readings else None,
           "soc": mons[0]["soc"] if mons else None,
           "battery_temp_c": mons[0]["temperature_c"] if mons else None}

    # Solar: what the controllers deliver to the battery, and what the array gives them.
    out["solar_w"] = sum(c["output_a"] * c["battery_v"] for c in ccs) if ccs else None
    out["pv_w"] = sum(c["pv_a"] * c["pv_v"] for c in ccs) if ccs else None

    # AC input (generator or grid), charger, sell, and AC-side load.
    ac_in = chg = sell = load_ac = 0.0
    inverting_only = True
    source = None
    by_port = {i.get("port"): i for i in eq.get("inverters") or []}
    for d in invs:
        for leg in d["legs"]:
            ac_in += leg["buy_a"] * leg["ac_in_v"]
            chg += leg["chg_a"] * leg["ac_in_v"]
            sell += leg["sell_a"] * leg["ac_in_v"]
            load_ac += max(0.0, leg["inv_a"] + leg["buy_a"] - leg["chg_a"]) * leg["ac_out_v"]
            inverting_only = inverting_only and leg["buy_a"] == 0 and leg["chg_a"] == 0 and leg["sell_a"] == 0
        # A description with no HUB port for its one inverter still says where its AC comes from.
        described = by_port.get(d["port"]) or (eq["inverters"][0] if len(eq.get("inverters") or []) == 1 else {})
        source = d["input"] or described.get("ac_input", "grid")
    out.update({"ac_input_w": ac_in if invs else None, "ac_source": source,
                "charger_w": chg if invs else None, "sell_w": sell if invs else None})

    # Load: fine DC-derived value when an inverter shunt is configured and fitted.
    load, res = (load_ac, sum(l["ac_out_v"] for d in invs for l in d["legs"]) or 120.0) if invs else (None, None)
    sh = cfgmod.inverter_shunt(cfg)
    if sh and mons and inverting_only and dc_fit:
        name, measures = sh
        amps = -mons[0]["shunts"].get(name, 0.0)
        if measures == "battery":
            amps += sum(c["output_a"] for c in ccs)
        load = max(0.0, dc_fit[0] * amps * mons[0]["battery_v"] + dc_fit[1])
        res = dc_fit[0] * 0.1 * mons[0]["battery_v"]
    out["load_w"], out["load_res_w"] = load, res

    # Battery power, positive when charging.
    if mons and vb:
        roles = (eq.get("battery_monitor") or {}).get("shunts") or {}
        amps = sum(a for n, a in mons[0]["shunts"].items()
                   if mons[0]["enabled"].get(n, True) and roles.get(n, "none") != "none")
        out["battery_w"] = amps * vb
        out["battery_a"] = amps
    elif vb is not None and load is not None:
        out["battery_w"] = (out["solar_w"] or 0.0) + 0.9 * chg - (load / 0.92 + 25.0 if load else 0.0)
        out["battery_a"] = out["battery_w"] / vb if vb else None
    else:
        out["battery_w"] = out["battery_a"] = None
    out["generator_w"] = ac_in if source == "generator" else 0.0
    out["grid_w"] = ac_in if source == "grid" else 0.0
    return out


ETA_WINDOW_S = 300          # battery current is averaged over this long for the time estimate
ETA_IDLE_A = 0.5            # below this net current the battery counts as holding steady
ETA_MAX_H = 7 * 24          # longer than this is reported as "more than a week"


def battery_eta(snap: Dict, recent_a: List[float], cfg: Dict) -> Optional[Dict]:
    """How long until the battery is full (charging) or reaches the low-battery
    warning (discharging), at the net battery current of the last few minutes.

    The net current already counts every input (solar, charger) against every
    output (loads, inverter losses), so the estimate is the charge still to
    move divided by that current.  It assumes the present rate holds: near
    full a charger tapers in absorb, so time to full is a lower bound.

    Returns None without a state of charge or a battery capacity.  Otherwise a
    dict with ``state`` ("charging", "discharging", "steady", "full" or
    "below"), the ``target_soc`` aimed at and what it is (``target``),
    ``hours`` to reach it (None when not moving towards it, or beyond
    ETA_MAX_H, which sets ``beyond``), the averaged current ``amps`` and the
    number of samples behind it.
    """
    soc, cap = snap.get("soc"), (cfg["equipment"].get("battery") or {}).get("capacity_ah")
    amps_now = snap.get("battery_a")
    if soc is None or not cap or amps_now is None:
        return None
    samples = recent_a + [amps_now]
    amps = sum(samples) / len(samples)
    al = cfg["alerts"]
    warn, crit = al["soc_warning"], al["soc_critical"]
    out = {"amps": amps, "samples": len(samples), "window_s": ETA_WINDOW_S,
           "hours": None, "beyond": False}
    if amps >= ETA_IDLE_A:
        if soc >= 100:
            return out | {"state": "full", "target_soc": 100, "target": "full", "hours": 0.0}
        out |= {"state": "charging", "target_soc": 100, "target": "full"}
        need = (100 - soc) / 100 * cap
    elif amps <= -ETA_IDLE_A:
        # Past the warning already: count down to the critical alert instead.
        target, name = (warn, "warning") if soc > warn else (crit, "critical") if soc > crit else (None, None)
        if target is None:
            return out | {"state": "below", "target_soc": crit, "target": "critical", "hours": 0.0}
        out |= {"state": "discharging", "target_soc": target, "target": name}
        need = (soc - target) / 100 * cap
    else:
        return out | {"state": "steady", "target_soc": None, "target": None}
    hours = need / abs(amps)
    if hours > ETA_MAX_H:
        return out | {"beyond": True}
    return out | {"hours": hours}


class Store:
    """Thread-safe buffer of recent frames, summaries and device status."""

    def __init__(self, cfg: Dict, keep_s: float = 26 * 3600):
        self.cfg = cfg
        self.keep_s = keep_s
        self.lock = threading.RLock()
        self.frames: Deque[Frame] = deque()
        self.summaries: Deque[Dict] = deque()
        self.current: Optional[Frame] = None
        self.latest: Dict[Tuple[str, int], Dict] = {}      # last decoded record per device
        self.latest_t: Dict[Tuple[str, int], float] = {}
        self.dc_fit: Optional[Tuple[float, float]] = None
        self.bad_checksums = 0
        self.records = 0
        self.last_wall = 0.0
        self.source_name = ""
        self.listeners = []          # called with each per-sample summary (e.g. History.add)
        self.record_listeners = []   # called with (time, decoded record) for each record (e.g. CodeLog.observe)

    def add(self, t: float, fields: List[str]) -> None:
        if not lmate3.checksum_ok(fields):
            with self.lock:
                self.bad_checksums += 1
            return
        d = decode(fields)
        if d is None:
            return
        key = (d["kind"], d["port"])
        with self.lock:
            self.records += 1
            self.last_wall = time.time()
            if self.current is None or t > self.current.t:
                if self.current is not None:
                    self._finish(self.current)
                self.current = Frame(t)
            self.current.raw[key] = fields
            self.current.dec[key] = d
            self.latest[key] = d
            self.latest_t[key] = t
        for listener in self.record_listeners:
            listener(t, d)

    def _finish(self, fr: Frame) -> None:
        self.frames.append(fr)
        summary = summarize(fr, self.cfg, self.dc_fit)
        self.summaries.append(summary)
        for listener in self.listeners:
            listener(summary)
        cutoff = fr.t - self.keep_s
        while self.frames and self.frames[0].t < cutoff:
            self.frames.popleft()
            self.summaries.popleft()

    def now(self) -> Optional[float]:
        with self.lock:
            return self.current.t if self.current else None

    def snapshot(self) -> Optional[Dict]:
        with self.lock:
            if self.current is None:
                return None
            snap = summarize(self.current, self.cfg, self.dc_fit)
            recent = [r["battery_a"] for r in self.summaries
                      if r["t"] >= snap["t"] - ETA_WINDOW_S and r.get("battery_a") is not None]
            return snap | {"battery_eta": battery_eta(snap, recent, self.cfg), "devices": {
                f"{k[0]}:{k[1]}": v for k, v in self.latest.items()}}

    def history(self, minutes: float, points: int = 480) -> List[Dict]:
        with self.lock:
            if not self.summaries:
                return []
            end = self.summaries[-1]["t"]
            rows = [s for s in self.summaries if s["t"] >= end - minutes * 60]
        if len(rows) <= points:
            return rows
        step = (rows[-1]["t"] - rows[0]["t"]) / points
        out, bucket, b0 = [], [], rows[0]["t"]
        keys = ("load_w", "solar_w", "generator_w", "grid_w", "battery_w", "soc", "battery_v", "pv_w")
        for r in rows:
            if r["t"] >= b0 + step and bucket:
                out.append(_mean(bucket, keys))
                bucket, b0 = [], r["t"]
            bucket.append(r)
        if bucket:
            out.append(_mean(bucket, keys))
        return out

    def recent(self, seconds: float) -> List[Dict]:
        """The per-sample summaries of the last ``seconds`` of data."""
        with self.lock:
            if not self.summaries:
                return []
            end = self.summaries[-1]["t"]
            return [r for r in self.summaries if r["t"] >= end - seconds]

    def frames_since(self, t0: float) -> List[Frame]:
        with self.lock:
            return [f for f in self.frames if f.t >= t0]

    def set_config(self, cfg: Dict) -> None:
        with self.lock:
            self.cfg = cfg


def _mean(rows: List[Dict], keys) -> Dict:
    out = {"t": rows[len(rows) // 2]["t"]}
    for k in keys:
        vals = [r[k] for r in rows if r.get(k) is not None]
        out[k] = sum(vals) / len(vals) if vals else None
    return out
