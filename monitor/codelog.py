"""The history of error and warning codes, kept in SQLite.

Every record the MATE3 sends carries its device's codes: inverter errors and
warnings, the inverter error modes (Inverter Error, AGS Error, Comm Error) and
charge controller faults.  ``CodeLog`` turns them into events, one per code
per device, from the first record that has it to the first record of that
device without it, and writes each event to the ``code_events`` table of the
history file.  A code that comes back within ``MERGE_S`` seconds of clearing
continues the same event, so a code that flickers for a minute is one event
with a count, not dozens.

The monitor reloads the last 26 hours of the capture when it starts
(``sources.seed_from_capture``), so the replay meets events already written:
an event is keyed by device, code and start time, and writing it again
replaces it.  Events still open when the monitor stopped are taken up again.
Times are the MATE3's clock, as everywhere in the monitor.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from . import records

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "data" / "fault_catalog.json"

#: A code that returns within this many seconds of clearing is the same event.
MERGE_S = 60.0
#: Inverter operating modes that are errors (data/datastream_codes.csv, INV_MODE).
ERROR_MODES = (90, 91, 92)

SCHEMA = """
CREATE TABLE IF NOT EXISTS code_events (
    device TEXT NOT NULL,      -- kind:port, e.g. inverter:1
    kind TEXT NOT NULL,        -- error, warning, mode or fault
    code TEXT NOT NULL,        -- OutBack's name for it, e.g. Over Temp
    start REAL NOT NULL,
    last REAL NOT NULL,        -- the last record that had it
    end REAL,                  -- the first record without it; NULL while it lasts
    count INTEGER NOT NULL,    -- times it appeared (returns within MERGE_S included)
    PRIMARY KEY (device, kind, code, start)
);
"""


def _catalog() -> Dict[Tuple[str, str, str, int], Dict]:
    """(family, field, "bit" or "value", number) -> catalog entry."""
    out: Dict[Tuple[str, str, str, int], Dict] = {}
    for f in json.loads(CATALOG.read_text())["faults"]:
        for family, codes in f["codes"].items():
            for c in codes:
                how = "bit" if "bit" in c else "value"
                out[(family, c["field"], how, int(c[how]))] = f
    return out


CATALOG_BY_CODE = _catalog()
#: Event kind -> (catalog field, code table for FX-class, for Radian).
TABLES = {"error": ("error", "FX_ERROR", "RADIAN_ERROR"), "warning": ("warning", "FX_WARNING", "RADIAN_WARNING"),
          "mode": ("mode", "INV_MODE", "INV_MODE"), "fault": ("cc_fault", "CC_FAULT", "CC_FAULT")}


def codes_of(d: Dict) -> List[Tuple[str, str]]:
    """The (kind, code) pairs a decoded record (``records.decode``) reports."""
    if d["kind"] == "inverter":
        out = [("error", e) for e in d["errors"]] + [("warning", w) for w in d["warnings"]]
        if d["mode"] in ERROR_MODES:
            out.append(("mode", d["mode_name"]))
        return out
    if d["kind"] == "charge_controller":
        return [("fault", f) for f in d["faults"]]
    return []


def describe(kind: str, code: str, model: Optional[str] = None) -> Dict:
    """The catalog's title, meaning and SUMO attribute for a code, found by its
    bit or value (the same bit means different things on FX-class inverters
    and on the Radian, e.g. bit 16 of the errors)."""
    field, fx_table, radian_table = TABLES[kind]
    family = "Radian" if model == "Radian" else "FX"
    table = records.CODES.get(radian_table if family == "Radian" else fx_table, {})
    number = next((n for n, name in table.items() if name == code), None)
    if number is None:
        return {}
    how = "value" if kind == "mode" else "bit"
    f = CATALOG_BY_CODE.get((family, field, how, number)) or CATALOG_BY_CODE.get(("all", field, how, number))
    if not f:
        return {}
    return {"title": f["title"], "meaning": f["meaning"], "sumo": f.get("sumo"), "catalog_id": f["id"]}


class CodeLog:
    def __init__(self, path: Optional[Path]):
        self.lock = threading.Lock()
        self.db = None
        if path is not None:
            self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
            self.db.executescript(SCHEMA)
        # device -> code key -> event; and events closed less than MERGE_S ago.
        self.open: Dict[str, Dict[Tuple[str, str], Dict]] = {}
        self.recent: Dict[str, Dict[Tuple[str, str], Dict]] = {}
        self.mem: Dict[Tuple[str, str, str, float], Dict] = {}     # every event, without a file
        self.models: Dict[str, str] = {}                              # device -> model, for the catalog
        if self.db is not None:
            for row in self.db.execute("SELECT device, kind, code, start, last, end, count FROM code_events "
                                       "WHERE end IS NULL"):
                ev = dict(zip(("device", "kind", "code", "start", "last", "end", "count"), row))
                self.open.setdefault(ev["device"], {})[(ev["kind"], ev["code"])] = ev

    def observe(self, t: float, d: Dict) -> None:
        """Take one decoded record at time ``t``."""
        if d["kind"] not in ("inverter", "charge_controller"):
            return
        dev = f"{d['kind']}:{d['port']}"
        if d.get("model"):
            self.models[dev] = d["model"]
        now = set(codes_of(d))
        with self.lock:
            opened = self.open.setdefault(dev, {})
            recent = self.recent.setdefault(dev, {})
            for key in now:
                ev = opened.get(key)
                if ev is not None and t >= ev["last"]:
                    ev["last"] = t
                    continue
                if ev is not None:
                    continue                                # an older record replayed
                back = recent.pop(key, None)
                if back is not None and t - back["end"] <= MERGE_S:
                    back.update(end=None, last=t, count=back["count"] + 1)
                    opened[key] = back
                else:
                    opened[key] = {"device": dev, "kind": key[0], "code": key[1], "start": t, "last": t,
                                   "end": None, "count": 1}
                self._write(opened[key])
            for key in [k for k in opened if k not in now]:
                ev = opened.pop(key)
                if t < ev["last"]:
                    opened[key] = ev
                    continue
                ev["end"] = t
                recent[key] = ev
                self._write(ev)
            for key in [k for k, ev in recent.items() if t - ev["end"] > MERGE_S]:
                del recent[key]

    def _write(self, ev: Dict) -> None:
        self.mem[(ev["device"], ev["kind"], ev["code"], ev["start"])] = dict(ev)
        if self.db is None:
            return
        self.db.execute("INSERT OR REPLACE INTO code_events (device, kind, code, start, last, end, count) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (ev["device"], ev["kind"], ev["code"], ev["start"], ev["last"], ev["end"], ev["count"]))
        self.db.commit()

    def _rows(self, since: float) -> Iterator[Dict]:
        if self.db is None:
            yield from (dict(e) for e in self.mem.values() if (e["end"] or e["last"]) >= since)
            return
        cur = self.db.execute("SELECT device, kind, code, start, last, end, count FROM code_events "
                              "WHERE COALESCE(end, last) >= ? ORDER BY start DESC", (since,))
        for row in cur:
            yield dict(zip(("device", "kind", "code", "start", "last", "end", "count"), row))

    def query(self, since: float, limit: int = 1000) -> List[Dict]:
        """Events that lasted into ``since`` or later, newest first, with each
        code's meaning from the fault catalog."""
        with self.lock:
            rows = sorted(self._rows(since), key=lambda e: -e["start"])[:limit]
        for e in rows:
            e.update(describe(e["kind"], e["code"], self.models.get(e["device"])))
        return rows
