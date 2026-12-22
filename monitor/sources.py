"""Data sources that feed the store: live UDP, replay of logs, and a demo system."""

from __future__ import annotations

import csv
import datetime as dt
import math
import re
import socket
import threading
import time
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

import numpy as np

from loadid import calibrate, profiles, simulate
from loadid.mate3 import RECORD_RE

from . import config as cfgmod
from .store import Store


def _ts(d: dt.datetime) -> float:
    return d.replace(tzinfo=dt.timezone.utc).timestamp()


class Source:
    name = "source"

    def __init__(self, store: Store):
        self.store = store
        self.status = "starting"
        self.done = False

    def start(self) -> None:
        threading.Thread(target=self._run_safe, daemon=True, name=self.name).start()

    def _run_safe(self) -> None:
        try:
            self.run()
        except Exception as exc:
            self.status = f"stopped: {type(exc).__name__}: {exc}"
        self.done = True

    def run(self) -> None:
        raise NotImplementedError


class UDPSource(Source):
    """The MATE3 Data Stream (LOCK > Settings > MATE3 > Data Stream)."""

    def __init__(self, store: Store, port: int = 57027, bind: str = "0.0.0.0",
                 capture: Optional[Path] = None):
        super().__init__(store)
        self.port, self.bind, self.capture = port, bind, capture
        self.name = f"UDP {bind}:{port}"

    def run(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((self.bind, self.port))
        self.status = f"listening on UDP port {self.port}"
        fh = open(self.capture, "a") if self.capture else None
        while True:
            data, _ = sock.recvfrom(4096)
            now = dt.datetime.now()
            payload = data.decode("ascii", errors="replace")
            if fh:
                fh.write(f"{now.isoformat(timespec='milliseconds')}\t{payload.strip()}\n")
                fh.flush()
            t = math.floor(_ts(now))
            for rec in RECORD_RE.findall(payload):
                self.store.add(t, rec.split(","))
            self.status = f"receiving on UDP port {self.port}"


def read_rows(paths: List[Path]) -> Iterator[Tuple[float, List[str]]]:
    """(time, fields) from SD-card CSV logs or Data Stream captures, in file order."""
    for path in paths:
        with open(path, newline="") as fh:
            first = fh.readline()
            fh.seek(0)
            if "\t" in first:
                for line in fh:
                    if "\t" not in line:
                        continue
                    stamp, payload = line.rstrip("\n").split("\t", 1)
                    t = math.floor(_ts(dt.datetime.fromisoformat(stamp.strip()).replace(tzinfo=None)))
                    for rec in RECORD_RE.findall(payload):
                        yield t, rec.split(",")
            else:
                for row in csv.reader(fh):
                    if len(row) < 4 or not re.match(r"\d{1,2}/\d{1,2}/\d{2,4}$", row[0].strip()):
                        continue
                    date_s, time_s = row[0].strip(), row[1].strip()
                    fields = [x for x in row[2:]]
                    while fields and fields[-1].strip() == "":
                        fields.pop()
                    fmt = "%m/%d/%y %H:%M:%S" if len(date_s.split("/")[-1]) == 2 else "%m/%d/%Y %H:%M:%S"
                    yield _ts(dt.datetime.strptime(f"{date_s} {time_s}", fmt)), fields


class ReplaySource(Source):
    """Replays SD-card logs or captures, ``speed`` times faster than real time."""

    def __init__(self, store: Store, paths: List[Path], speed: float = 30.0):
        super().__init__(store)
        self.paths, self.speed = paths, speed
        self.name = f"replay of {len(paths)} file(s) at {speed:g}x"

    def run(self) -> None:
        self.status = "replaying"
        t_prev = None
        for t, fields in read_rows(self.paths):
            if t_prev is not None and t > t_prev and self.speed > 0:
                time.sleep(min(2.0, (t - t_prev) / self.speed))
            t_prev = t
            self.store.add(t, fields)
        self.status = "replay finished"


# -- demo ---------------------------------------------------------------------

def _ck(f: List[str]) -> List[str]:
    return f + [f"{sum(int(c) for x in f for c in x if c.isdigit()):03d}"]


class DemoSource(Source):
    """A simulated OutBack system built from the site configuration.

    Household loads come from loadid's simulator (a random day of use for the
    configured devices).  A solar array follows a clear-sky curve with passing
    clouds; the battery integrates charge and discharge; an automatic generator
    start runs the generator while the state of charge is low.  At 13:30 the
    charge controller overshoots the battery's voltage limit for a few minutes
    and at 16:00 the inverter reports a failed temperature sensor, so the alert
    panel has something to show.  The first ``prefill_h`` hours are loaded at
    once so that the charts and the load recognizer have history to work on.
    """

    def __init__(self, store: Store, cfg: Dict, speed: float = 30.0, seed: int = 5,
                 start: str = "06:00", hours: float = 18.0, soc0: float = 42.0, prefill_h: float = 4.0):
        super().__init__(store)
        self.cfg, self.speed, self.seed = cfg, speed, seed
        self.prefill_s = prefill_h * 3600
        self.start_s, self.hours, self.soc0 = start, hours, soc0
        self.name = f"demo at {speed:g}x"

    def _loads(self) -> Tuple[float, np.ndarray]:
        profs = profiles.load_profiles()
        inv = profiles.inventory_from_dict(cfgmod.inventory_dict(self.cfg), profs)
        rng = np.random.default_rng(self.seed)
        day = dt.date.today().isoformat()
        scen = calibrate.random_scenario(inv, rng, day=day, hours=int(self.hours))
        hh, mm = (int(x) for x in self.start_s.split(":"))
        scen["start"] = f"{day}T{hh:02d}:{mm:02d}:00"
        t, w, _, _ = simulate.simulate(inv, scen, seed=self.seed)
        return float(t[0]), w

    def run(self) -> None:
        self.status = "building the demo day"
        t0, load = self._loads()
        eq = self.cfg["equipment"]
        bat = eq["battery"]
        cells, cap_ah = bat["cells_in_series"], float(bat.get("capacity_ah", 200))
        lithium = bat["chemistry"].startswith("Lithium")
        pv_rated = cfgmod.pv_rated_w(self.cfg) or 3000.0
        inv = (eq.get("inverters") or [{}])[0]
        inv_port = inv.get("port") or 1                    # a device described with no port goes on the usual one
        inv_type = "2" if inv.get("model") == "OutBackFXInverter" else "5"   # FX/VFX records, or FXR
        cc_port = (eq.get("charge_controllers") or [{}])[0].get("port") or 3
        mon = eq.get("battery_monitor")
        roles = (mon or {}).get("shunts") or {}
        gen_rated = float((eq.get("generator") or {}).get("rated_w", 0) or 0)
        rng = np.random.default_rng(self.seed + 1)
        soc, gen_on, daily_kwh, daily_ah = self.soc0, False, 0.0, 0.0
        cloud = 1.0
        self.status = "running"
        for i, w_ac in enumerate(load):
            t = t0 + i
            hour = (t % 86400) / 3600.0
            # Solar.
            sun = max(0.0, math.sin(math.pi * (hour - 6.5) / 11.5)) ** 1.3
            cloud = min(1.0, max(0.25, cloud + rng.normal(0, 0.01) + (1.0 - cloud) * 0.002))
            pv_w = 0.82 * pv_rated * sun * cloud
            if soc > 97:
                pv_w = min(pv_w, w_ac / 0.93 + 40)                # float: just carry the load
            # Battery chemistry curve (open circuit) plus I*R.
            if lithium:
                v_cell = 3.0 + 0.3 * (soc / 100) + 0.05 * (1 / (1 + math.exp(-(soc - 95) / 1.5)))
            else:
                v_cell = 1.95 + 0.18 * (soc / 100)
            # Generator (automatic generator start).
            if gen_rated and soc < 35:
                gen_on = True
            if gen_on and soc > 80:
                gen_on = False
            charger_w = min(gen_rated - w_ac, 2400.0) if gen_on else 0.0
            dc_inv = 0.0 if gen_on else w_ac / 0.93 + 30.0
            vb_guess = v_cell * cells
            batt_a = (pv_w * 0.97 + charger_w * 0.9 - dc_inv) / vb_guess
            vb = vb_guess + batt_a * 0.004 * cells / 16
            if 13.5 <= hour < 13.58:
                vb = cells * bat["max_cell_v"] + 0.8               # demo: over-voltage overshoot
            soc = min(100.0, max(0.0, soc + batt_a / cap_ah / 3600 * 100))
            cc_a = pv_w * 0.97 / vb
            daily_kwh += pv_w * 0.97 / 3.6e6
            daily_ah += max(cc_a, 0) / 3600
            mode_cc = 0 if pv_w < 5 else (1 if soc > 97 else 3 if soc > 90 else 2)
            v_ac = 120 + int(rng.integers(-1, 2))
            if gen_on:
                buy = int(round((w_ac + charger_w) / v_ac))
                chg = int(round(charger_w / v_ac))
                f = ["%02d" % inv_port, inv_type, "00", f"{min(chg, 99):02d}", f"{min(buy, 99):02d}", "120",
                     f"{v_ac:03d}", "00", "03", "000", "02"]
            else:
                f = ["%02d" % inv_port, inv_type, f"{min(99, int(round(w_ac / v_ac))):02d}", "00", "00", "000",
                     f"{v_ac:03d}", "00", "02", "000", "00"]
            warn = 32 if 16.0 <= hour < 16.05 else 0
            f += [f"{int(round(vb * 10)) % 1000:03d}", "000", f"{warn:03d}"]
            self.store.add(t, _ck(f))
            ccf = ["%02d" % cc_port, "3", "00", f"{min(99, int(cc_a)):02d}",
                   f"{min(99, int(pv_w / 140)) if pv_w > 5 else 0:02d}", f"{140 if pv_w > 5 else 20:03d}",
                   f"{min(999, int(daily_kwh * 10)):03d}", str(int((cc_a % 1) * 10)), "00", "000",
                   f"{mode_cc:02d}", f"{int(round(vb * 10)) % 1000:03d}", f"{min(2000, int(daily_ah)):04d}", "000"]
            self.store.add(t, _ck(ccf))
            if mon:
                shunt = {"A": 0.0, "B": 0.0, "C": 0.0}
                for name, role in roles.items():
                    if role == "inverter":
                        shunt[name] = (charger_w * 0.9 - dc_inv) / vb
                    elif role == "charge_controller":
                        shunt[name] = cc_a
                    elif role == "battery":
                        shunt[name] = batt_a
                status = sum(bit for n, bit in (("A", 8), ("B", 16), ("C", 32)) if shunt[n] < 0)
                enable = "".join("0" if roles.get(n, "none") != "none" else "1" for n in "ABC")
                mf = ["%02d" % (mon.get("port") or 2), "4"] + [f"{min(9999, int(round(abs(shunt[n]) * 10))):04d}" for n in "ABC"]
                mf += ["07", f"{int(min(soc, 100)):05d}", f"{int(round(vb * 10)) % 1000:03d}",
                       f"{int(round(soc)):03d}", enable, f"{status:02d}", "35"]
                self.store.add(t, _ck(mf))
            if self.speed > 0 and i >= self.prefill_s:
                time.sleep(1.0 / self.speed)
        self.status = "demo day finished"
