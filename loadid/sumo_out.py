"""Write recognition results as SUO-KIF statements and as a JSON timeline."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import List

from .disaggregate import Activity, Result
from .profiles import Inventory

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]

IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


def _dt(t: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(t, tz=dt.timezone.utc).replace(tzinfo=None)


def sumo_time(t: float) -> str:
    """A SUMO time point: (SecondFn s (MinuteFn m (HourFn h (DayFn d (MonthFn M (YearFn y))))))."""
    d = _dt(round(t))
    return (f"(SecondFn {d.second} (MinuteFn {d.minute} (HourFn {d.hour} "
            f"(DayFn {d.day} (MonthFn {MONTHS[d.month - 1]} (YearFn {d.year}))))))")


def interval_name(device_id: str, t: float) -> str:
    return f"{device_id}Operation{_dt(round(t)).strftime('%Y%m%dT%H%M%S')}"


def check_identifiers(inv: Inventory) -> None:
    for name in [inv.site] + [d.id for d in inv.devices]:
        if not IDENT.match(name):
            raise ValueError(f"{name!r} is not a valid SUMO constant name "
                             "(letters, digits, '_' or '-', starting with a letter)")


def to_kif(result: Result, inv: Inventory, min_confidence: float = 0.0) -> str:
    check_identifiers(inv)
    out: List[str] = [
        ";; Device operation estimated by loadid from MATE3 load power.",
        ";; Best guesses, not observations: see estimatedDeviceOperation in EnergySystems.kif.",
        ";; Times are the MATE3's local clock.",
        "",
        f"(instance {inv.site} {inv.site_class})",
    ]
    for d in inv.devices:
        out.append(f"(instance {d.id} {d.sumo_class})")
        out.append(f"(electricalLoadOf {d.id} {inv.site})")
    out.append("")
    seen = set()
    for a in result.activities:
        if a.confidence < min_confidence:
            continue
        name = interval_name(a.device.id, a.start)
        while name in seen:
            name += "b"
        seen.add(name)
        stages = ", ".join(f"{k} {v / 60:.1f} min" for k, v in a.states.items())
        out.append(f";; {a.device.id}: {_dt(a.start):%Y-%m-%d %H:%M:%S} to {_dt(a.end):%H:%M:%S}"
                   f" ({a.duration / 60:.1f} min; {stages})")
        out.append(f"(instance {name} TimeInterval)")
        out.append(f"(equal (BeginFn {name}) {sumo_time(a.start)})")
        out.append(f"(equal (EndFn {name}) {sumo_time(a.end)})")
        out.append(f"(estimatedDeviceOperation {a.device.id} {name} {a.confidence:.2f})")
        out.append(f"(averageLoadPower {inv.site} {name} {round(a.mean_load_w)})")
        out.append("")
    return "\n".join(out)


def to_json(result: Result, inv: Inventory) -> str:
    return json.dumps({
        "site": inv.site,
        "baseline_w": list(result.baseline),
        "activities": [{
            "device": a.device.id, "sumo_class": a.device.sumo_class,
            "start": _dt(a.start).isoformat(), "end": _dt(a.end).isoformat(),
            "minutes": round(a.duration / 60, 2), "confidence": round(a.confidence, 3),
            "states_minutes": {k: round(v / 60, 2) for k, v in a.states.items()},
            "mean_total_load_w": round(a.mean_load_w),
        } for a in result.activities],
        "segments": len(result.segments),
        "rms_residual_w": round(float((result.residual_w ** 2).mean() ** 0.5), 1),
    }, indent=2)


def write(result: Result, inv: Inventory, kif: Path = None, js: Path = None,
          min_confidence: float = 0.0) -> None:
    if kif:
        Path(kif).write_text(to_kif(result, inv, min_confidence))
    if js:
        Path(js).write_text(to_json(result, inv))
