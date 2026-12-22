"""Fault injection for the demo system.

The catalog (data/fault_catalog.json) lists every fault, warning and error mode
an OutBack inverter or charge controller reports in the MATE3 Data Stream, with
the code it sets, what the system does while it lasts (``effects``), and
real-world causes named with SUMO terms.  A cause may add effects of its own,
and ``damage`` that outlasts the fault (hail-cracked or stolen panels).

The engine starts faults at random, at a rate the control panel sets (faults per
simulated day, shared out by each fault's likelihood), or on request.  The demo
asks it each simulated second for the merged effects and the code bits to put
in the records.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
CATALOG_PATH = ROOT / "data" / "fault_catalog.json"

#: Likelihood choices offered in the control panel (relative weights).
LIKELIHOODS = {"off": 0.0, "low": 0.5, "normal": 1.0, "high": 3.0}


def load_catalog(path: Path = CATALOG_PATH) -> List[Dict]:
    return json.loads(Path(path).read_text())["faults"]


def inverter_family(cfg: Dict) -> str:
    """'Radian' or 'FX' (FX and FXR share their code tables)."""
    inv = (cfg["equipment"].get("inverters") or [{}])[0]
    return "Radian" if inv.get("model") == "OutBackRadianInverter" else "FX"


def _has(cfg: Dict, need: str) -> bool:
    eq = cfg["equipment"]
    return {"generator": bool(eq.get("generator") and float(eq["generator"].get("rated_w") or 0) > 0),
            "charge_controller": bool(eq.get("charge_controllers")),
            "inverter": bool(eq.get("inverters")),
            "battery_monitor": bool(eq.get("battery_monitor"))}.get(need, True)


def _needs(f: Dict) -> List[str]:
    out = list(f.get("needs", []))
    if f["group"].startswith("Charge controller"):
        out.append("charge_controller")
    elif f["group"].startswith("Inverter"):
        out.append("inverter")
    return out


class FaultEngine:
    """Starts, tracks and clears simulated faults.  Thread-safe: the demo thread
    steps it while the web server changes its settings."""

    def __init__(self, cfg: Dict, seed: int = 11, faults_per_day: float = 4.0,
                 catalog: Optional[List[Dict]] = None):
        self.catalog = catalog if catalog is not None else load_catalog()
        self.by_id = {f["id"]: f for f in self.catalog}
        self.rng = np.random.default_rng(seed)
        self.lock = threading.Lock()
        self.faults_per_day = float(faults_per_day)
        self.likelihood: Dict[str, str] = {f["id"]: "normal" for f in self.catalog}
        self.active: Dict[str, Dict] = {}
        self.damage: Dict[str, float] = {}
        self.log: List[Dict] = []
        self.set_config(cfg)

    def set_config(self, cfg: Dict) -> None:
        with self.lock:
            self.cfg = cfg
            self.family = inverter_family(cfg)

    # -- availability ---------------------------------------------------------
    def missing(self, f: Dict) -> List[str]:
        return [n for n in _needs(f) if not _has(self.cfg, n)]

    def _cause_ok(self, c: Dict) -> bool:
        return all(_has(self.cfg, n) for n in c.get("needs", []))

    # -- settings -------------------------------------------------------------
    def configure(self, faults_per_day: Optional[float] = None,
                  likelihood: Optional[Dict[str, str]] = None) -> None:
        with self.lock:
            if faults_per_day is not None:
                self.faults_per_day = max(0.0, min(48.0, float(faults_per_day)))
            for k, v in (likelihood or {}).items():
                if k in self.by_id and v in LIKELIHOODS:
                    self.likelihood[k] = v

    # -- starting and stopping ------------------------------------------------
    def inject(self, fault_id: str, t: float, cause: Optional[int] = None,
               minutes: Optional[float] = None, how: str = "on request") -> Dict:
        with self.lock:
            return self._start(fault_id, t, cause, minutes, how)

    def _start(self, fault_id: str, t: float, cause: Optional[int], minutes: Optional[float], how: str) -> Dict:
        f = self.by_id.get(fault_id)
        if f is None:
            raise ValueError(f"unknown fault {fault_id!r}")
        miss = self.missing(f)
        if miss:
            raise ValueError(f"{f['title']} needs a {', '.join(m.replace('_', ' ') for m in miss)} in the equipment list")
        ok = [i for i, c in enumerate(f["causes"]) if self._cause_ok(c)]
        if cause is None:
            cause = int(self.rng.choice(ok))
        elif cause not in ok:
            raise ValueError(f"cause {cause} of {fault_id} is not possible with this equipment")
        lo, hi = f["minutes"]
        dur = float(minutes) if minutes else float(self.rng.uniform(lo, hi))
        ev = {"fault": fault_id, "title": f["title"], "outback": f["outback"], "sumo": f["sumo"],
              "cause": cause, "cause_text": f["causes"][cause]["text"], "cause_sumo": f["causes"][cause]["sumo"],
              "start": t, "end": t + dur * 60, "how": how}
        self.active[fault_id] = ev
        self.log.insert(0, dict(ev))
        del self.log[200:]
        return ev

    def clear(self, fault_id: Optional[str] = None, t: Optional[float] = None, repair: bool = False) -> None:
        """End one fault, or all of them; ``repair`` also undoes lasting damage."""
        with self.lock:
            for k in [fault_id] if fault_id else list(self.active):
                ev = self.active.pop(k, None)
                if ev is not None:
                    self._finish(ev, t if t is not None else ev["start"], "cleared")
            if repair:
                self.damage.clear()

    def _finish(self, ev: Dict, t: float, how: str) -> None:
        cause = self.by_id[ev["fault"]]["causes"][ev["cause"]]
        for k, v in cause.get("damage", {}).items():
            self.damage[k] = min(self.damage.get(k, 1.0), v) if k == "pv_scale" else v
        for e in self.log:
            if e["fault"] == ev["fault"] and e["start"] == ev["start"]:
                e["ended"], e["ended_how"] = t, how
                break

    def step(self, t: float, dt: float = 1.0) -> None:
        """Advance the simulated clock: end expired faults and maybe start one."""
        with self.lock:
            for k, ev in list(self.active.items()):
                if t >= ev["end"]:
                    del self.active[k]
                    self._finish(ev, t, "ended")
            if self.faults_per_day <= 0:
                return
            if self.rng.random() >= self.faults_per_day * dt / 86400.0:
                return
            ids, w = [], []
            for f in self.catalog:
                weight = LIKELIHOODS[self.likelihood.get(f["id"], "normal")]
                if weight > 0 and f["id"] not in self.active and not self.missing(f):
                    ids.append(f["id"])
                    w.append(weight)
            if ids:
                p = np.array(w) / sum(w)
                self._start(str(self.rng.choice(ids, p=p)), t, None, None, "at random")

    # -- what the records show ------------------------------------------------
    def effects(self) -> Dict:
        """Merged effects of the active faults and any lasting damage."""
        with self.lock:
            out: Dict = {}
            pv = self.damage.get("pv_scale", 1.0)
            for ev in self.active.values():
                f = self.by_id[ev["fault"]]
                merged = dict(f.get("effects", {}))
                merged.update(f["causes"][ev["cause"]].get("effects", {}))
                for k, v in merged.items():
                    if k == "pv_scale":
                        pv = min(pv, v)
                    elif k == "gen":
                        out["gen"] = "block" if v == "block" or out.get("gen") == "block" else "run"
                    elif k == "buy_a_min":
                        out[k] = max(out.get(k, 0), v)
                    else:
                        out[k] = v
            out["pv_scale"] = pv
            return out

    def codes(self) -> Dict[str, int]:
        """Bits to OR into the error, warning and charge-controller fault fields,
        and an operating-mode override (or None), for this site's inverter family."""
        with self.lock:
            out = {"error": 0, "warning": 0, "cc_fault": 0, "mode": None}
            for ev in sorted(self.active.values(), key=lambda e: e["start"]):
                codes = self.by_id[ev["fault"]]["codes"]
                for c in codes.get(self.family, codes.get("all", [])):
                    if c["field"] == "mode":
                        out["mode"] = c["value"]
                    else:
                        out[c["field"]] |= c["bit"]
            return out

    def state(self, now: Optional[float]) -> Dict:
        with self.lock:
            cat = []
            for f in self.catalog:
                codes = f["codes"].get(self.family, f["codes"].get("all", []))
                cat.append({"id": f["id"], "group": f["group"], "title": f["title"], "outback": f["outback"],
                            "sumo": f["sumo"], "meaning": f["meaning"], "minutes": f["minutes"],
                            "codes": codes, "missing": self.missing(f),
                            "likelihood": self.likelihood.get(f["id"], "normal"),
                            "causes": [{"text": c["text"], "sumo": c["sumo"], "possible": self._cause_ok(c),
                                        "damage": c.get("damage")} for c in f["causes"]]})
            return {"catalog": cat, "family": self.family, "faults_per_day": self.faults_per_day,
                    "likelihoods": list(LIKELIHOODS), "now": now,
                    "active": sorted(self.active.values(), key=lambda e: e["start"]),
                    "damage": dict(self.damage), "log": self.log[:60]}
