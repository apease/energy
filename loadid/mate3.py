"""Read OutBack MATE3 data and turn it into a series of AC load power.

Three inputs are supported:

* SD-card data logs (Excel mode): CSV rows of ``Date, Time, <record fields>``.
* Data Stream captures: lines of ``<ISO-8601 timestamp> TAB <record>...``, as
  written by :func:`listen` from the MATE3's UDP data stream.
* Plain power CSV: ``timestamp, watts`` rows, for data from another meter.

AC side.  For each FX/FXR inverter, and for each leg of a Radian, the current
delivered to the loads is inverter current + buy current - charger current
(MATE3_Data_Dictionary.md section 3), times the AC output voltage, summed over
inverters and legs.  The MATE3 reports these currents in whole amperes, so
this measure has a resolution of about 120 W per 120 V leg.

DC side (optional, :class:`DCShunt`).  A FLEXnet DC reports its shunt currents
in tenths of an ampere, about 5 W at 48 V.  When one shunt measures the
inverter's battery cable, the inverter's DC draw is -current x battery voltage;
when it measures the whole battery instead, the charge controllers' output
current is added back.  While the inverters are only inverting (no buy,
charger or sell current), the AC load is a linear function of that DC draw,
AC = efficiency x DC + offset, the offset being minus the inverters' own idle
consumption scaled by efficiency.  Both are fitted by least squares against the
coarse AC-side measure, over all the inverting-only samples, so the fit needs
no nameplate data.  The fine DC-derived load replaces the coarse AC one on
those samples; while AC passes through from the grid or a generator the DC
side does not see the loads, and the AC-side value is kept.
"""

from __future__ import annotations

import csv
import datetime as dt
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Tuple, Union

import numpy as np

RECORD_RE = re.compile(r"<([^<>]*)>")

#: Used when there are too few inverting-only samples to fit the DC-to-AC line.
DEFAULT_EFFICIENCY = 0.92
DEFAULT_OFFSET_W = -25.0
MIN_FIT_SAMPLES = 120


@dataclass
class InverterSample:
    """The load drawn through one inverter (all its legs) at one time."""

    port: int
    device_type: int
    load_w: float
    legs: int
    output_v: float
    inverting_only: bool = True      # no buy, charger or sell current


@dataclass
class FNDCSample:
    port: int
    shunts: Dict[str, float]         # amps, positive = into the battery
    battery_v: float
    enabled: Dict[str, bool]


@dataclass
class CCSample:
    port: int
    output_a: float                  # DC current from the controller to the battery
    battery_v: float


Record = Union[InverterSample, FNDCSample, CCSample]


@dataclass
class DCShunt:
    """Which FLEXnet DC shunt to use, and what it measures.

    ``measures`` is ``"inverter"`` when the shunt is on the inverter's battery
    cable, or ``"battery"`` when it carries all the battery's current (the
    charge controllers' output is then added back).  ``efficiency`` and
    ``offset_w`` fix the DC-to-AC line instead of fitting it.
    """

    shunt: str = "A"
    measures: str = "inverter"
    efficiency: Optional[float] = None
    offset_w: Optional[float] = None

    @classmethod
    def parse(cls, spec: str) -> "DCShunt":
        """``"A"``, ``"inverter:B"`` or ``"battery:A"``."""
        measures, _, shunt = spec.rpartition(":")
        out = cls(shunt.strip().upper(), measures.strip() or "inverter")
        out.validate()
        return out

    @classmethod
    def from_dict(cls, d: Dict) -> "DCShunt":
        out = cls(str(d.get("shunt", "A")).upper(), d.get("measures", "inverter"),
                  d.get("efficiency"), d.get("offset_w"))
        out.validate()
        return out

    def validate(self) -> None:
        if self.shunt not in ("A", "B", "C"):
            raise ValueError(f"shunt must be A, B or C, not {self.shunt!r}")
        if self.measures not in ("inverter", "battery"):
            raise ValueError(f"measures must be 'inverter' or 'battery', not {self.measures!r}")


@dataclass
class PowerSeries:
    """Total AC load power over time."""

    t: np.ndarray                      # POSIX seconds (local MATE3 clock, naive)
    w: np.ndarray                      # watts
    res: np.ndarray                    # resolution of each sample, watts
    notes: List[str] = field(default_factory=list)
    dc_fit: Optional[Tuple[float, float]] = None   # (efficiency, offset W) when DC data was used
    #: The AC-side load when ``w`` holds DC-derived values.  It is coarse but
    #: catches start-up surges the shunt's reading can miss.
    ac_w: Optional[np.ndarray] = None

    def __post_init__(self) -> None:
        if np.isscalar(self.res):
            self.res = np.full(len(self.t), float(self.res))

    @property
    def resolution_w(self) -> float:
        """Typical resolution (median over samples)."""
        return float(np.median(self.res)) if len(self.res) else 120.0

    def __len__(self) -> int:
        return len(self.t)


def checksum_ok(fields: List[str]) -> bool:
    """The last field is the sum of every decimal digit in the fields before it."""
    try:
        expected = int(fields[-1])
    except (ValueError, IndexError):
        return False
    total = sum(int(c) for f in fields[:-1] for c in f if c.isdigit())
    return total == expected


def _int(s: str) -> int:
    return int(s.strip() or 0)


def decode_inverter(fields: List[str]) -> Optional[InverterSample]:
    """Decode one Data Stream record; return None if it is not an inverter.

    The layout is chosen by field count, not by device type, because some FXR
    firmware sends 23-field records (MATE3_Data_Dictionary.md section 3.1).
    """
    fields = [f.strip() for f in fields]
    if len(fields) < 2:
        return None
    try:
        port, dtype = _int(fields[0]), _int(fields[1])
    except ValueError:
        return None
    if len(fields) == 15 and dtype in (2, 5):            # FX / FXR
        inv, chg, buy, sell = (_int(fields[i]) for i in (2, 3, 4, 7))
        vout = _int(fields[6])
        misc = _int(fields[12])
        if misc & 1:                                     # 230 Vac unit
            inv, chg, buy, sell = inv / 2, chg / 2, buy / 2, sell / 2
            vout *= 2
        amps = max(0.0, inv + buy - chg)
        return InverterSample(port, dtype, amps * vout, 1, vout, chg == 0 and buy == 0 and sell == 0)
    if len(fields) == 23 and dtype == 6:                 # Radian, two legs
        total, vsum, only = 0.0, 0.0, True
        for inv_i, chg_i, buy_i, sell_i, vout_i in ((2, 3, 4, 5, 8), (9, 10, 11, 12, 15)):
            chg, buy, sell = _int(fields[chg_i]), _int(fields[buy_i]), _int(fields[sell_i])
            amps = max(0.0, _int(fields[inv_i]) + buy - chg)
            vout = _int(fields[vout_i])
            total += amps * vout
            vsum += vout
            only = only and chg == 0 and buy == 0 and sell == 0
        return InverterSample(port, dtype, total, 2, vsum / 2, only)
    return None


def decode_fndc(fields: List[str]) -> Optional[FNDCSample]:
    """Decode a FLEXnet DC record (13 fields, type 4)."""
    fields = [f.strip() for f in fields]
    if len(fields) != 13 or _int(fields[1]) != 4:
        return None
    status = _int(fields[10])
    shunts = {}
    for name, idx, bit in (("A", 2, 8), ("B", 3, 16), ("C", 4, 32)):
        amps = _int(fields[idx]) / 10.0
        shunts[name] = -amps if status & bit else amps
    enable = fields[9].zfill(3)
    enabled = {n: enable[i] == "0" for i, n in enumerate("ABC")}
    return FNDCSample(_int(fields[0]), shunts, _int(fields[7]) / 10.0, enabled)


def decode_cc(fields: List[str]) -> Optional[CCSample]:
    """Decode a charge controller record (15 fields, type 3)."""
    fields = [f.strip() for f in fields]
    if len(fields) != 15 or _int(fields[1]) != 3:
        return None
    amps = _int(fields[3]) + _int(fields[7]) / 10.0
    return CCSample(_int(fields[0]), amps, _int(fields[11]) / 10.0)


def decode(fields: List[str]) -> Optional[Record]:
    return decode_inverter(fields) or decode_fndc(fields) or decode_cc(fields)


def _ts(d: dt.datetime) -> float:
    return d.replace(tzinfo=dt.timezone.utc).timestamp()


def _combine(samples: Dict[float, Dict[Tuple[str, int], Record]], dc: Optional[DCShunt],
             notes: List[str]) -> PowerSeries:
    ts, ac, ac_res, dc_w, dc_res, inv_only = [], [], [], [], [], []
    for t in sorted(samples):
        recs = list(samples[t].values())
        invs = [r for r in recs if isinstance(r, InverterSample)]
        if not invs:
            continue
        ts.append(t)
        ac.append(sum(r.load_w for r in invs))
        ac_res.append(sum(r.output_v * r.legs for r in invs) or 120.0)
        inv_only.append(all(r.inverting_only for r in invs))
        d_w, d_res = np.nan, np.nan
        if dc is not None:
            fndc = [r for r in recs if isinstance(r, FNDCSample)]
            if fndc and fndc[0].enabled.get(dc.shunt, True) and fndc[0].battery_v > 0:
                f = fndc[0]
                amps = -f.shunts[dc.shunt]                 # out of the battery, into the inverter
                if dc.measures == "battery":
                    amps += sum(r.output_a for r in recs if isinstance(r, CCSample))
                d_w, d_res = amps * f.battery_v, 0.1 * f.battery_v
        dc_w.append(d_w)
        dc_res.append(d_res)
    t_a, ac_a, res_a = np.array(ts, float), np.array(ac, float), np.array(ac_res, float)
    if dc is None or not np.isfinite(dc_w).any():
        if dc is not None:
            notes.append("no FLEXnet DC records with the chosen shunt: using AC-side currents only")
        return PowerSeries(t_a, ac_a, res_a, notes)

    dcw, dcr, only = np.array(dc_w), np.array(dc_res), np.array(inv_only)
    usable = np.isfinite(dcw) & only
    if dc.efficiency is not None:
        eff, off = dc.efficiency, dc.offset_w if dc.offset_w is not None else DEFAULT_OFFSET_W
        how = "given"
    elif usable.sum() >= MIN_FIT_SAMPLES and np.ptp(dcw[usable]) > 200:
        eff, off = np.polyfit(dcw[usable], ac_a[usable], 1)
        how = f"fitted on {int(usable.sum())} inverting-only samples"
        if not 0.75 <= eff <= 1.02:
            notes.append(f"fitted DC-to-AC efficiency {eff:.3f} is implausible; using defaults "
                         "(is the shunt on the inverter cable, and is its sign right?)")
            eff, off, how = DEFAULT_EFFICIENCY, DEFAULT_OFFSET_W, "default"
    else:
        eff, off, how = DEFAULT_EFFICIENCY, DEFAULT_OFFSET_W, "default (too little varied data to fit)"
    w = ac_a.copy()
    res = res_a.copy()
    w[usable] = np.clip(eff * dcw[usable] + off, 0.0, None)
    res[usable] = np.maximum(eff * dcr[usable], 1.0)
    notes.append(f"DC shunt {dc.shunt} ({dc.measures}): AC load = {eff:.3f} x DC + {off:.0f} W, {how}; "
                 f"fine DC values on {100 * usable.mean():.0f}% of samples")
    return PowerSeries(t_a, w, res, notes, (float(eff), float(off)), ac_a)


def _put(samples: Dict, t: float, rec: Record) -> None:
    samples.setdefault(t, {})[(type(rec).__name__, rec.port)] = rec


def read_sd_csv(paths: Iterable[Path], dc: Optional[DCShunt] = None) -> PowerSeries:
    """Read MATE3 SD-card logs in Excel mode (Date M/DD/YY, Time HH:MM:SS first)."""
    samples: Dict[float, Dict] = {}
    bad = 0
    for path in paths:
        with open(path, newline="") as fh:
            for row in csv.reader(fh):
                if len(row) < 4 or not re.match(r"\d{1,2}/\d{1,2}/\d{2,4}$", row[0].strip()):
                    continue
                date_s, time_s, fields = row[0].strip(), row[1].strip(), row[2:]
                while fields and fields[-1].strip() == "":
                    fields = fields[:-1]
                if not checksum_ok(fields):
                    bad += 1
                    continue
                fmt = "%m/%d/%y %H:%M:%S" if len(date_s.split("/")[-1]) == 2 else "%m/%d/%Y %H:%M:%S"
                t = _ts(dt.datetime.strptime(f"{date_s} {time_s}", fmt))
                rec = decode(fields)
                if rec is not None:
                    _put(samples, t, rec)
    notes = [f"{bad} records failed their checksum and were dropped"] if bad else []
    return _combine(samples, dc, notes)


def read_capture(paths: Iterable[Path], bucket_s: float = 1.0,
                 dc: Optional[DCShunt] = None) -> PowerSeries:
    """Read Data Stream captures written by :func:`listen`.

    Records from different devices arrive in separate packets a few
    milliseconds apart; they are grouped into ``bucket_s`` second buckets.
    """
    samples: Dict[float, Dict] = {}
    bad = 0
    for path in paths:
        for line in open(path):
            if "\t" not in line:
                continue
            stamp, payload = line.rstrip("\n").split("\t", 1)
            t = _ts(dt.datetime.fromisoformat(stamp.strip()).replace(tzinfo=None))
            t = float(np.floor(t / bucket_s) * bucket_s)
            for raw in RECORD_RE.findall(payload):
                fields = raw.split(",")
                if not checksum_ok(fields):
                    bad += 1
                    continue
                rec = decode(fields)
                if rec is not None:
                    _put(samples, t, rec)
    notes = [f"{bad} records failed their checksum and were dropped"] if bad else []
    return _combine(samples, dc, notes)


def read_power_csv(paths: Iterable[Path], resolution_w: float = 10.0) -> PowerSeries:
    """Read ``timestamp,watts`` rows (ISO-8601 or POSIX seconds)."""
    ts: List[float] = []
    ws: List[float] = []
    for path in paths:
        with open(path, newline="") as fh:
            for row in csv.reader(fh):
                if len(row) < 2:
                    continue
                try:
                    w = float(row[1])
                except ValueError:
                    continue                              # header
                stamp = row[0].strip()
                try:
                    t = float(stamp)
                except ValueError:
                    t = _ts(dt.datetime.fromisoformat(stamp).replace(tzinfo=None))
                ts.append(t)
                ws.append(w)
    order = np.argsort(ts)
    return PowerSeries(np.array(ts)[order], np.array(ws)[order], np.full(len(ts), resolution_w))


def read_any(paths: List[Path], fmt: str = "auto", dc: Optional[DCShunt] = None) -> PowerSeries:
    if fmt == "auto":
        first = open(paths[0]).readline()
        if "\t" in first and "<" in first:
            fmt = "capture"
        elif re.match(r"\s*\d{1,2}/\d{1,2}/\d{2,4},", first):
            fmt = "sd"
        else:
            fmt = "power"
    if fmt == "sd":
        return read_sd_csv(paths, dc)
    if fmt == "capture":
        return read_capture(paths, dc=dc)
    return read_power_csv(paths)


def listen(port: int, out: Path, bind: str = "0.0.0.0") -> Iterator[Tuple[str, str]]:
    """Receive the MATE3 Data Stream on UDP ``port`` and append it to ``out``.

    Set the port and the destination address on the MATE3 under LOCK ->
    Settings -> MATE3 -> Data Stream.  Each packet is written as one line with
    the local receive time, which the Data Stream itself does not carry.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((bind, port))
    with open(out, "a") as fh:
        while True:
            data, _ = sock.recvfrom(4096)
            stamp = dt.datetime.now().isoformat(timespec="milliseconds")
            payload = data.decode("ascii", errors="replace").strip()
            fh.write(f"{stamp}\t{payload}\n")
            fh.flush()
            yield stamp, payload
