"""Background load recognition with loadid over the recent window of MATE3 data."""

from __future__ import annotations

import dataclasses
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from loadid import calibrate, disaggregate, mate3, profiles, segment, sumo_out

from . import config as cfgmod
from .store import Store


class Analyzer:
    def __init__(self, store: Store, cfg: Dict, window_h: float = 3.0, interval_s: float = 15.0,
                 base_dir: Path = Path(".")):
        self.store = store
        self.window_h = window_h
        self.interval_s = interval_s
        self.base_dir = base_dir
        self.lock = threading.Lock()
        self.result: Optional[Dict] = None
        self.kif = ""
        self.error: Optional[str] = None
        self.profiles = profiles.load_profiles()
        self.fit: Optional[tuple] = None
        self.fit_at = 0.0
        self.fit_notes: List[str] = []
        self.baseline: Optional[tuple] = None
        self.baseline_at = 0.0
        self.set_config(cfg)
        self._stop = threading.Event()

    def set_config(self, cfg: Dict) -> None:
        inv = profiles.inventory_from_dict(cfgmod.inventory_dict(cfg), self.profiles)
        cal = None
        if cfg.get("calibration"):
            path = Path(cfg["calibration"])
            path = path if path.is_absolute() else self.base_dir / path
            if path.exists():
                cal = calibrate.load(path)
        with self.lock:
            self.cfg, self.inv, self.cal = cfg, inv, cal
            self.baseline_at = 0.0           # the loads changed: estimate again

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="analyzer").start()

    def _loop(self) -> None:
        last_t = None
        while not self._stop.is_set():
            now = self.store.now()
            if now is not None and now != last_t:
                try:
                    self.run_once()
                    self.error = None
                except Exception as exc:                 # keep the monitor running
                    self.error = f"{type(exc).__name__}: {exc}"
                last_t = now
            self._stop.wait(self.interval_s)

    @staticmethod
    def _samples(frames) -> Dict[float, Dict]:
        samples: Dict[float, Dict] = {}
        for fr in frames:
            for raw in fr.raw.values():
                rec = mate3.decode(raw)
                if rec is not None:
                    mate3._put(samples, fr.t, rec)
        return samples

    def _refresh_fit(self, dc: mate3.DCShunt, now: float) -> None:
        """Fit the DC-to-AC line over all stored data (a whole day spans far more
        load levels than the recognition window), at most every 10 minutes."""
        if self.fit and time.time() - self.fit_at < 600:
            return
        series = mate3._combine(self._samples(self.store.frames_since(now - 26 * 3600)), dc, [])
        self.fit, self.fit_at, self.fit_notes = series.dc_fit, time.time(), series.notes

    def _refresh_baseline(self, inv: profiles.Inventory, dc: Optional[mate3.DCShunt], now: float) -> None:
        """Estimate the baseline over all stored data (up to 26 hours), at most
        every 10 minutes.  Within the 3-hour window, a load on for the whole
        window would be taken into the baseline and never seen."""
        if self.baseline_at and time.time() - self.baseline_at < 600:
            return
        self.baseline_at = time.time()
        frames = self.store.frames_since(now - 26 * 3600)
        if not frames or frames[-1].t - frames[0].t < 12 * 3600:
            self.baseline = None                # too short to hold a night
            return
        series = mate3._combine(self._samples(frames), dc, [])
        segs = segment.segment(series)
        self.baseline = disaggregate.estimate_baseline(segs, inv, series.resolution_w) if segs else None

    def run_once(self) -> None:
        with self.lock:
            cfg, inv, cal = self.cfg, self.inv, self.cal
        now = self.store.now()
        frames = self.store.frames_since(now - self.window_h * 3600)
        if len(frames) < 30:
            return
        dc = mate3.DCShunt.from_dict(inv.dc_shunt) if inv.dc_shunt else None
        if dc is not None and dc.efficiency is None:
            self._refresh_fit(dc, now)
            if self.fit:
                dc = mate3.DCShunt(dc.shunt, dc.measures, self.fit[0], self.fit[1])
        series = mate3._combine(self._samples(frames), dc, [])
        if not inv.baseline_w:
            self._refresh_baseline(inv, dc, now)
            fine = float((series.res < segment.COARSE_RES_W).mean()) if len(series) else 0.0
            if self.baseline and fine >= disaggregate.BASELINE_MIN_FINE:
                inv = dataclasses.replace(inv, baseline_w=self.baseline)
        if self.fit_notes:
            series.notes = [n for n in self.fit_notes]
        if len(series) < 30:
            return
        if series.dc_fit:
            self.store.dc_fit = series.dc_fit
        segs = segment.segment(series)
        res = disaggregate.recognize(segs, inv, series.resolution_w)
        if cal:
            calibrate.apply(res, cal)
        segs = res.segments            # brief unlisted excursions are joined into their neighbours
        last = segs[-1]
        running = []
        for d, dev in enumerate(inv.devices):
            st = res.path[-1][d]
            if st:
                act = next((a for a in reversed(res.activities) if a.device.id == dev.id), None)
                running.append({"id": dev.id, "sumo_class": dev.sumo_class, "label": dev.label,
                                "state": dev.profile.states[st - 1].name,
                                "watts": round(dev.profile.states[st - 1].mid),
                                "since": act.start if act else last.start,
                                "confidence": round(act.confidence, 2) if act else None,
                                "always_on": dev.profile.always_on})
        running.sort(key=lambda r: -r["watts"])
        # Unexplained load: recent plateaus whose power the guess does not account for.
        un_w, un_s = 0.0, 0.0
        for seg, r in zip(reversed(segs), reversed(list(res.residual_w))):
            if r < cfg["alerts"]["unexplained_w"]:
                break
            un_w = max(un_w, float(r))
            un_s += seg.duration
        acts = [{"device": a.device.id, "sumo_class": a.device.sumo_class, "start": a.start, "end": a.end,
                 "confidence": round(a.confidence, 2), "states": {k: round(v) for k, v in a.states.items()}}
                for a in res.activities]
        unlisted = [{"start": a.start, "end": a.end, "load_w": round(a.mean_load_w)} for a in res.unlisted]
        result = {"t": now, "window_h": self.window_h, "running": running, "activities": acts,
                  "unlisted": unlisted,
                  "notes": series.notes, "resolution_w": round(series.resolution_w, 1),
                  "calibrated": cal is not None, "segments": len(segs),
                  "unexplained": {"w": un_w, "minutes": un_s / 60} if un_s else None,
                  "computed_at": time.time()}
        kif = sumo_out.to_kif(res, inv)
        with self.lock:
            self.result, self.kif = result, kif

    def latest(self) -> Optional[Dict]:
        with self.lock:
            return self.result
