"""Read OutBack MATE3 data and turn it into a series of AC load power.

Three inputs are supported:

* SD-card data logs (Excel mode): CSV rows of ``Date, Time, <record fields>``.
* Data Stream captures: lines of ``<ISO-8601 timestamp> TAB <record>...``, as
  written by :func:`listen` from the MATE3's UDP data stream.
* Plain power CSV: ``timestamp, watts`` rows, for data from another meter.

Load power is computed from the inverter records only.  For each FX/FXR
inverter, and for each leg of a Radian, the current delivered to the loads is
inverter current + buy current - charger current (see MATE3_Data_Dictionary.md
section 3), and the power is that current times the AC output voltage.  Powers
are summed over all inverters and legs that report at the same time.

The MATE3 reports these currents in whole amperes, so the load power has a
resolution of about one ampere times the output voltage per inverter leg
(120 W on a 120 V leg).  Loads smaller than that are seen only when they push
the total across a rounding boundary.
"""

from __future__ import annotations

import csv
import datetime as dt
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

import numpy as np

RECORD_RE = re.compile(r"<([^<>]*)>")


@dataclass
class InverterSample:
    """The load drawn through one inverter (all its legs) at one time."""

    port: int
    device_type: int
    load_w: float
    legs: int
    output_v: float


@dataclass
class PowerSeries:
    """Total AC load power over time."""

    t: np.ndarray                      # POSIX seconds (local MATE3 clock, naive)
    w: np.ndarray                      # watts
    resolution_w: float                # power of one ampere step, summed over legs
    notes: List[str] = field(default_factory=list)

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
        inv, chg, buy = (_int(fields[i]) for i in (2, 3, 4))
        vout = _int(fields[6])
        misc = _int(fields[12])
        if misc & 1:                                     # 230 Vac unit
            inv, chg, buy = inv / 2, chg / 2, buy / 2
            vout *= 2
        amps = max(0.0, inv + buy - chg)
        return InverterSample(port, dtype, amps * vout, 1, vout)
    if len(fields) == 23 and dtype == 6:                 # Radian, two legs
        total, vsum = 0.0, 0.0
        for inv_i, chg_i, buy_i, vout_i in ((2, 3, 4, 8), (9, 10, 11, 15)):
            amps = max(0.0, _int(fields[inv_i]) + _int(fields[buy_i]) - _int(fields[chg_i]))
            vout = _int(fields[vout_i])
            total += amps * vout
            vsum += vout
        return InverterSample(port, dtype, total, 2, vsum / 2)
    return None


def _combine(samples: Dict[float, List[InverterSample]], notes: List[str]) -> PowerSeries:
    ts = sorted(samples)
    w = np.array([sum(s.load_w for s in samples[t]) for t in ts], dtype=float)
    res = 0.0
    if ts:
        last = samples[ts[-1]]
        res = sum(s.output_v * s.legs for s in last) or 120.0
    return PowerSeries(np.array(ts, dtype=float), w, res, notes)


def _ts(d: dt.datetime) -> float:
    return d.replace(tzinfo=dt.timezone.utc).timestamp()


def read_sd_csv(paths: Iterable[Path]) -> PowerSeries:
    """Read MATE3 SD-card logs in Excel mode (Date M/DD/YY, Time HH:MM:SS first)."""
    samples: Dict[float, List[InverterSample]] = {}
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
                s = decode_inverter(fields)
                if s is not None:
                    samples.setdefault(t, []).append(s)
    notes = [f"{bad} records failed their checksum and were dropped"] if bad else []
    return _combine(samples, notes)


def read_capture(paths: Iterable[Path], bucket_s: float = 1.0) -> PowerSeries:
    """Read Data Stream captures written by :func:`listen`.

    Records from different inverters arrive in separate packets a few
    milliseconds apart; they are grouped into ``bucket_s`` second buckets.
    """
    samples: Dict[float, Dict[int, InverterSample]] = {}
    bad = 0
    for path in paths:
        for line in open(path):
            if "\t" not in line:
                continue
            stamp, payload = line.rstrip("\n").split("\t", 1)
            t = _ts(dt.datetime.fromisoformat(stamp.strip()).replace(tzinfo=None))
            t = np.floor(t / bucket_s) * bucket_s
            for rec in RECORD_RE.findall(payload):
                fields = rec.split(",")
                if not checksum_ok(fields):
                    bad += 1
                    continue
                s = decode_inverter(fields)
                if s is not None:
                    samples.setdefault(t, {})[s.port] = s
    notes = [f"{bad} records failed their checksum and were dropped"] if bad else []
    return _combine({t: list(v.values()) for t, v in samples.items()}, notes)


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
    return PowerSeries(np.array(ts)[order], np.array(ws)[order], resolution_w)


def read_any(paths: List[Path], fmt: str = "auto") -> PowerSeries:
    if fmt == "auto":
        first = open(paths[0]).readline()
        if "\t" in first and "<" in first:
            fmt = "capture"
        elif re.match(r"\s*\d{1,2}/\d{1,2}/\d{2,4},", first):
            fmt = "sd"
        else:
            fmt = "power"
    return {"sd": read_sd_csv, "capture": read_capture, "power": read_power_csv}[fmt](paths)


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
