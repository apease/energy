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
from . import faults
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


# Text the MATE3's Dev_status.cgi uses, mapped to the Data Stream's codes
# (data/datastream_codes.csv).  The web page words some modes differently from
# the code tables, so both spellings are listed.
_INV_MODE = {"inverter off": 0, "off": 0, "search": 1, "inverter on": 2, "inverting": 2, "charge": 3,
             "charging": 3, "bulk": 3, "absorb": 3, "silent": 4, "float": 5, "equalize": 6, "eq": 6,
             "charger off": 7, "support": 8, "sell enabled": 9, "selling": 9, "pass-through": 10,
             "pass thru": 10, "passthru": 10, "inverter error": 90, "error": 90, "ags error": 91,
             "comm error": 92}
_AC_MODE = {"no ac": 0, "ac drop": 1, "drop": 1, "ac use": 2, "use": 2}
_CC_MODE = {"silent": 0, "float": 1, "bulk": 2, "absorb": 3, "equalize": 4, "eq": 4}
#: Not a Data Stream code: the web page left the charge mode blank (records.py names it).
CC_MODE_NOT_REPORTED = 15


def _bits(names, table: str) -> int:
    from .records import CODES
    want = {str(n).strip().lower() for n in names or [] if str(n).strip().lower() not in ("none", "")}
    return sum(code for code, meaning in CODES.get(table, {}).items() if meaning.lower() in want)


def _num(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def dev_status_records(js: Dict) -> List[List[str]]:
    """Data Stream records (with checksums) rebuilt from one Dev_status.cgi reply,
    so they go through the same decoding as the UDP stream (data dictionary 3.6)."""
    out = []
    for p in (js.get("devstatus") or {}).get("ports") or []:
        dev = str(p.get("Dev", "")).upper()
        port = int(_num(p.get("Port")))
        g = lambda key: p.get(key, p.get(key + "_L1", p.get(key + "_L2")))   # FXR keys carry _L1/_L2
        if dev in ("FX", "FXR"):
            vin = max(_num(g("VAC_in")), _num(g("VAC1_in")), _num(g("VAC2_in")))
            f = [f"{port:02d}", "2" if dev == "FX" else "5",
                 f"{min(99, round(_num(g('Inv_I')))):02d}", f"{min(99, round(_num(g('Chg_I')))):02d}",
                 f"{min(99, round(_num(g('Buy_I')))):02d}", f"{min(999, round(vin)):03d}",
                 f"{min(999, round(_num(g('VAC_out')))):03d}", f"{min(99, round(_num(g('Sell_I')))):02d}",
                 f"{_INV_MODE.get(str(p.get('INV_mode', '')).strip().lower(), 0):02d}",
                 f"{_bits(p.get('Error'), 'FX_ERROR'):03d}",
                 f"{_AC_MODE.get(str(p.get('AC_mode', '')).strip().lower(), 0):02d}",
                 f"{round(_num(p.get('Batt_V')) * 10) % 1000:03d}", "000",
                 f"{_bits(p.get('Warn'), 'FX_WARNING'):03d}"]
        elif dev == "CC":
            out_i = _num(p.get("Out_I"))
            f = [f"{port:02d}", "3", "00", f"{min(99, int(out_i)):02d}", f"{min(99, round(_num(p.get('In_I')))):02d}",
                 f"{min(999, round(_num(p.get('In_V')))):03d}", f"{min(999, round(_num(p.get('Out_kWh')) * 10)):03d}",
                 str(int(round((out_i % 1) * 10)) % 10), "00", f"{_bits(p.get('Error'), 'CC_FAULT'):03d}",
                 f"{_CC_MODE.get(str(p.get('CC_mode', '')).strip().lower(), CC_MODE_NOT_REPORTED):02d}",
                 f"{round(_num(p.get('Batt_V')) * 10) % 1000:03d}", f"{min(9999, round(_num(p.get('Out_AH')))):04d}",
                 "000"]
        elif dev == "FNDC":
            amps = {c: _num(p.get(f"Shunt_{c}_I")) for c in "ABC"}
            enabled = set(p.get("Enabled") or [])
            status = (1 if p.get("CHG_parms_met") else 0) | sum(
                bit for c, bit in (("A", 8), ("B", 16), ("C", 32)) if amps[c] < 0)
            temp = re.match(r"\s*(-?\d+)", str(p.get("Batt_temp", "")))
            f = [f"{port:02d}", "4"] + [f"{min(9999, round(abs(amps[c]) * 10)):04d}" for c in "ABC"] + \
                ["00", "00000", f"{round(_num(p.get('Batt_V')) * 10) % 1000:03d}",
                 f"{min(100, round(_num(p.get('SOC')))):03d}",
                 "".join("0" if c in enabled else "1" for c in "ABC"), f"{status:02d}",
                 f"{int(temp.group(1)) + 10:02d}" if temp else "99"]
        else:
            continue          # Radian and others: not mapped yet
        out.append(_ck(f))
    return out


class HTTPSource(Source):
    """Polls the MATE3's web status page (Dev_status.cgi), which needs no setting
    on the MATE3, and feeds the readings in as Data Stream records."""

    def __init__(self, store: Store, host: str, interval: float = 2.0, capture: Optional[Path] = None):
        super().__init__(store)
        self.host = host if "://" in host else f"http://{host}"
        self.url = self.host.rstrip("/") + "/Dev_status.cgi?&Port=0"
        self.interval, self.capture = interval, capture
        self.name = f"MATE3 web status at {self.host.split('://', 1)[1]}"

    def run(self) -> None:
        import json
        import urllib.request
        fh = open(self.capture, "a") if self.capture else None
        self.status = "connecting"
        fails = 0
        while True:
            t_poll = time.time()
            try:
                with urllib.request.urlopen(self.url, timeout=10) as r:
                    js = json.loads(r.read().decode("utf-8", errors="replace"))
                recs = dev_status_records(js)
                now = dt.datetime.now()
                t = math.floor(_ts(now))
                for f in recs:
                    self.store.add(t, f)
                if fh and recs:
                    fh.write(f"{now.isoformat(timespec='milliseconds')}\t" +
                             "".join(f"<{','.join(f)}>" for f in recs) + "\n")
                    fh.flush()
                gw = (js.get("devstatus") or {}).get("Gateway_Type", "MATE3")
                self.status = f"polling {gw} every {self.interval:g} s ({len(recs)} devices)"
                fails = 0
            except Exception as exc:                       # keep polling through outages
                fails += 1
                self.status = f"cannot reach {self.url} ({exc.__class__.__name__}; {fails} tries)"
            time.sleep(max(0.2, self.interval - (time.time() - t_poll)) if fails == 0 else min(30, 2 * fails))


def _capture_line(line: str) -> Optional[Tuple[float, List[List[str]]]]:
    """(time, records) from one line of a Data Stream capture, or None."""
    if "\t" not in line:
        return None
    stamp, payload = line.rstrip("\n").split("\t", 1)
    try:
        t = math.floor(_ts(dt.datetime.fromisoformat(stamp.strip()).replace(tzinfo=None)))
    except ValueError:
        return None
    return t, [rec.split(",") for rec in RECORD_RE.findall(payload)]


def read_capture_since(path: Path, since: float, chunk: int = 1 << 20) -> Iterator[Tuple[float, List[str]]]:
    """(time, fields) from a capture file, from time ``since`` on.  Reads back
    from the end only as far as it must, so a long-running capture stays quick."""
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        pos = fh.tell()
        while pos > 0:
            pos = max(0, pos - chunk)
            fh.seek(pos)
            if pos:
                fh.readline()                      # skip the partial line
            first = _capture_line(fh.readline().decode("ascii", errors="replace"))
            if first and first[0] < since:
                break
        fh.seek(pos)
        if pos:
            fh.readline()
        for raw in fh:
            row = _capture_line(raw.decode("ascii", errors="replace"))
            if row and row[0] >= since:
                for rec in row[1]:
                    yield row[0], rec


def seed_from_capture(store: Store, path: Path, since: float) -> int:
    """Load the capture's samples from ``since`` on into ``store``, so a restart
    keeps the recent window the load recognizer and charts work over.  Returns
    the number of records loaded.  Call it before attaching listeners such as
    the history, which already holds those samples."""
    n = 0
    if path and Path(path).exists():
        for t, fields in read_capture_since(Path(path), since):
            store.add(t, fields)
            n += 1
        store.last_wall = 0.0                      # not live data: staleness counts from the next real sample
    return n


def read_rows(paths: List[Path]) -> Iterator[Tuple[float, List[str]]]:
    """(time, fields) from SD-card CSV logs or Data Stream captures, in file order."""
    for path in paths:
        with open(path, newline="") as fh:
            first = fh.readline()
            fh.seek(0)
            if "\t" in first:
                for line in fh:
                    row = _capture_line(line)
                    if row:
                        for rec in row[1]:
                            yield row[0], rec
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

    Household loads come from loadid's simulator: a random day of use for the
    configured devices, as busy as the ``usage`` setting says, without the
    devices switched off in the control panel.  A solar array follows a
    clear-sky curve with passing clouds; the battery integrates charge and
    discharge; an automatic generator start runs the generator while the state
    of charge is low.  Faults come from a :class:`~monitor.faults.FaultEngine`,
    at random or on request, and change both the code fields and what the
    system does (an inverter with a shorted output stops supplying the loads).
    The first ``prefill_h`` hours are loaded at once so that the charts and the
    load recognizer have history to work on.
    """

    def __init__(self, store: Store, cfg: Dict, speed: float = 30.0, seed: int = 5,
                 start: str = "06:00", hours: float = 18.0, soc0: float = 42.0, prefill_h: float = 4.0,
                 faults_per_day: float = 4.0):
        super().__init__(store)
        self.cfg, self.speed, self.seed = cfg, speed, seed
        self.prefill_s = prefill_h * 3600
        self.start_s, self.hours, self.soc0 = start, hours, soc0
        self.name = f"demo at {speed:g}x"
        self.engine = faults.FaultEngine(cfg, seed=seed + 7, faults_per_day=faults_per_day)
        self.usage = 1.0
        self.disabled: set = set()
        self.t: Optional[float] = None
        self._redraws = 0
        self._rebuild = False
        self._lock = threading.Lock()

    # -- control panel ------------------------------------------------------
    def set_loads(self, usage: Optional[float] = None, disabled: Optional[List[str]] = None,
                  reshuffle: bool = False) -> None:
        """Change how busy the household is, or which devices it uses, from now
        to the end of the day.  ``reshuffle`` draws a different day of use."""
        with self._lock:
            if usage is not None:
                self.usage = max(0.0, min(3.0, float(usage)))
            if disabled is not None:
                known = {d["id"] for d in self.cfg["loads"]}
                self.disabled = {d for d in disabled if d in known}
            self._redraws += 1 if (reshuffle or usage is not None or disabled is not None) else 0
            self._rebuild = True

    def inject(self, fault_id: str, cause: Optional[int] = None) -> Dict:
        if self.t is None:
            raise ValueError("the demo has not started yet")
        return self.engine.inject(fault_id, self.t, cause)

    def control_state(self) -> Dict:
        profs = profiles.load_profiles()
        devices = []
        for d in self.cfg["loads"]:
            p = profs.get(d.get("sumo_class"))
            devices.append({"id": d["id"], "sumo_class": d.get("sumo_class"), "label": d.get("label"),
                            "enabled": d["id"] not in self.disabled,
                            "always_on": bool(p and p.profile in simulate.ALL_DAY)})
        return {"usage": self.usage, "devices": devices, "speed": self.speed, "status": self.status,
                "faults": self.engine.state(self.t)}

    # -- simulation ---------------------------------------------------------
    def _loads(self) -> Tuple[float, np.ndarray]:
        profs = profiles.load_profiles()
        inv = profiles.inventory_from_dict(cfgmod.inventory_dict(self.cfg), profs)
        with self._lock:
            usage, disabled, k = self.usage, set(self.disabled), self._redraws
            self._rebuild = False
        inv.devices = [d for d in inv.devices if d.id not in disabled]
        seed = self.seed + 1000 * k
        rng = np.random.default_rng(seed)
        day = dt.date.today().isoformat()
        scen = calibrate.random_scenario(inv, rng, day=day, hours=self.hours, intensity=usage)
        hh, mm = (int(x) for x in self.start_s.split(":"))
        scen["start"] = f"{day}T{hh:02d}:{mm:02d}:00"
        t, w, _, _ = simulate.simulate(inv, scen, seed=seed)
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
        radian = inv.get("model") == "OutBackRadianInverter"
        inv_type = "2" if inv.get("model") == "OutBackFXInverter" else "5"   # FX/VFX records, or FXR
        cc_port = (eq.get("charge_controllers") or [{}])[0].get("port") or 3
        mon = eq.get("battery_monitor")
        roles = (mon or {}).get("shunts") or {}
        gen_rated = float((eq.get("generator") or {}).get("rated_w", 0) or 0)
        rng = np.random.default_rng(self.seed + 1)
        soc, ags_on, daily_kwh, daily_ah = self.soc0, False, 0.0, 0.0
        cloud = 1.0
        self.status = "running"
        for i in range(len(load)):
            if self._rebuild:
                load = np.concatenate([load[:i], self._loads()[1][i:]])
            t = t0 + i
            self.t = t
            self.engine.step(t)
            eff, codes = self.engine.effects(), self.engine.codes()
            hour = (t % 86400) / 3600.0
            inv_off = bool(eff.get("inverter_off"))
            w_ac = 0.0 if inv_off else float(load[i])
            # Solar.
            sun = max(0.0, math.sin(math.pi * (hour - 6.5) / 11.5)) ** 1.3
            cloud = min(1.0, max(0.25, cloud + rng.normal(0, 0.01) + (1.0 - cloud) * 0.002))
            pv_w = 0.82 * pv_rated * sun * cloud * eff["pv_scale"]
            if eff.get("cc_off"):
                pv_w = 0.0
            if soc > 97:
                pv_w = min(pv_w, w_ac / 0.93 + 40)                # float: just carry the load
            # Battery chemistry curve (open circuit) plus I*R.
            if lithium:
                v_cell = 3.0 + 0.3 * (soc / 100) + 0.05 * (1 / (1 + math.exp(-(soc - 95) / 1.5)))
            else:
                v_cell = 1.95 + 0.18 * (soc / 100)
            # Generator (automatic generator start), unless a fault runs or stops it.
            if gen_rated and soc < 35:
                ags_on = True
            if ags_on and soc > 80:
                ags_on = False
            gen_on = bool(gen_rated) and {"run": True, "block": False}.get(eff.get("gen"), ags_on)
            ac_used = gen_on and not inv_off and not eff.get("ac_drop")
            charger_w = min(gen_rated - w_ac, 2400.0) if ac_used else 0.0
            dc_inv = 0.0 if (ac_used or inv_off) else w_ac / 0.93 + 30.0
            vb_guess = v_cell * cells
            batt_a = (pv_w * 0.97 + charger_w * 0.9 - dc_inv) / vb_guess
            vb = vb_guess + batt_a * 0.004 * cells / 16
            if eff.get("vb") == "high":
                vb = cells * bat["max_cell_v"] + 0.8
            elif eff.get("vb") == "low":
                vb = cells * bat["min_cell_v"] - 0.8
            soc = min(100.0, max(0.0, soc + batt_a / cap_ah / 3600 * 100))
            cc_a = pv_w * 0.97 / vb
            daily_kwh += pv_w * 0.97 / 3.6e6
            daily_ah += max(cc_a, 0) / 3600
            mode_cc = 0 if pv_w < 5 else (1 if soc > 97 else 3 if soc > 90 else 2)
            v_ac = 120 + int(rng.integers(-1, 2))
            v_in = int(eff.get("ac_in_v", v_ac)) if gen_on else 0
            v_out = 0 if inv_off else int(eff.get("ac_out_v", v_ac))
            if inv_off:
                inv_a = chg_a = buy_a = 0
                mode = 0
            elif ac_used:
                inv_a, chg_a = 0, int(round(charger_w / v_ac))
                buy_a = max(int(round((w_ac + charger_w) / v_ac)), int(eff.get("buy_a_min", 0)))
                mode = 3
            else:
                inv_a, chg_a, buy_a = int(round(w_ac / v_ac)), 0, 0
                mode = 2
            if codes["mode"] is not None:
                mode = codes["mode"]
            ac_mode = 2 if ac_used else (1 if gen_on else 0)
            if radian:
                legs = []
                for share in (0.5, 0.5):
                    legs += [f"{min(99, int(round(inv_a * share))):02d}", f"{min(99, int(round(chg_a * share))):02d}",
                             f"{min(99, int(round(buy_a * share))):02d}", "00", "000",
                             f"{min(999, v_in):03d}", f"{v_out:03d}"]
                f = ["%02d" % inv_port, "6"] + legs + [
                    f"{mode:02d}", f"{codes['error']:03d}", f"{ac_mode:02d}",
                    f"{int(round(vb * 10)) % 1000:03d}", f"{64 if gen_on else 0:03d}", f"{codes['warning']:03d}"]
            else:
                f = ["%02d" % inv_port, inv_type, f"{min(99, inv_a):02d}", f"{min(99, chg_a):02d}",
                     f"{min(99, buy_a):02d}", f"{min(999, v_in):03d}", f"{v_out:03d}", "00", f"{mode:02d}",
                     f"{codes['error']:03d}", f"{ac_mode:02d}", f"{int(round(vb * 10)) % 1000:03d}", "000",
                     f"{codes['warning']:03d}"]
            recs = [_ck(f)]
            pv_v = int(eff.get("pv_v", 140 if pv_w > 5 or eff.get("cc_off") and sun > 0 else 20))
            ccf = ["%02d" % cc_port, "3", "00", f"{min(99, int(cc_a)):02d}",
                   f"{min(99, int(pv_w / 140)) if pv_w > 5 else 0:02d}", f"{min(255, pv_v):03d}",
                   f"{min(999, int(daily_kwh * 10)):03d}", str(int((cc_a % 1) * 10)), "00",
                   f"{codes['cc_fault']:03d}", f"{mode_cc:02d}", f"{int(round(vb * 10)) % 1000:03d}",
                   f"{min(2000, int(daily_ah)):04d}", "000"]
            if eq.get("charge_controllers"):
                recs.append(_ck(ccf))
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
                temp_field = min(70, int(eff.get("batt_temp_c", 25)) + 10)
                mf = ["%02d" % (mon.get("port") or 2), "4"] + [f"{min(9999, int(round(abs(shunt[n]) * 10))):04d}" for n in "ABC"]
                mf += ["07", f"{int(min(soc, 100)):05d}", f"{int(round(vb * 10)) % 1000:03d}",
                       f"{int(round(soc)):03d}", enable, f"{status:02d}", f"{temp_field:02d}"]
                recs.append(_ck(mf))
            stream = eff.get("stream")
            for r in recs:
                if stream == "stop":
                    break
                if stream == "corrupt" and rng.random() < 0.5:
                    r = r[:-1] + [f"{(int(r[-1]) + 1) % 1000:03d}"]
                self.store.add(t, r)
            if self.speed > 0 and i >= self.prefill_s:
                time.sleep(1.0 / self.speed)
        self.status = "demo day finished"
