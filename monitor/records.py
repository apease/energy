"""Full decoding of MATE3 Data Stream records for display and alerting.

loadid.mate3 decodes only what load recognition needs; this module keeps every
field of the inverter, charge controller and FLEXnet DC records, with the
code tables of data/datastream_codes.csv.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
CODES: Dict[str, Dict[int, str]] = {}
with open(ROOT / "data" / "datastream_codes.csv", newline="") as fh:
    for row in csv.DictReader(fh):
        CODES.setdefault(row["table"], {})[int(row["code"])] = row["meaning"]
# Not a Data Stream code: the MATE3's web status page sometimes leaves the
# charge controller's mode blank (sources.HTTPSource).
CODES["CC_MODE"].setdefault(15, "Not reported")


def bits(table: str, value: int) -> List[str]:
    return [m for code, m in sorted(CODES.get(table, {}).items()) if code > 0 and value & code]


def code(table: str, value: int) -> str:
    return CODES.get(table, {}).get(value, f"code {value}")


def _i(s: str) -> int:
    s = s.strip()
    return int(s) if s.lstrip("-").isdigit() else 0


def decode(fields: List[str]) -> Optional[Dict]:
    f = [x.strip() for x in fields]
    if len(f) < 3:
        return None
    dtype = _i(f[1])
    if len(f) == 15 and dtype in (2, 5):
        misc = _i(f[12])
        k = 0.5 if misc & 1 else 1.0
        vk = 2 if misc & 1 else 1
        return {"kind": "inverter", "port": _i(f[0]), "model": "FX" if dtype == 2 else "FXR",
                "legs": [{"inv_a": _i(f[2]) * k, "chg_a": _i(f[3]) * k, "buy_a": _i(f[4]) * k,
                          "sell_a": _i(f[7]) * k, "ac_in_v": _i(f[5]) * vk, "ac_out_v": _i(f[6]) * vk}],
                "mode": _i(f[8]), "mode_name": code("INV_MODE", _i(f[8])),
                "errors": bits("FX_ERROR", _i(f[9])), "ac_mode": code("AC_MODE", _i(f[10])),
                "battery_v": _i(f[11]) / 10.0, "aux_on": bool(misc & 128),
                "warnings": bits("FX_WARNING", _i(f[13])), "input": None}
    if len(f) == 23 and dtype == 6:
        misc = _i(f[20])
        vk = 2 if misc & 128 else 1
        gen = bool(misc & 64)
        legs = []
        for a, c, b, s, g, gn, o in ((2, 3, 4, 5, 6, 7, 8), (9, 10, 11, 12, 13, 14, 15)):
            legs.append({"inv_a": _i(f[a]), "chg_a": _i(f[c]), "buy_a": _i(f[b]), "sell_a": _i(f[s]),
                         "ac_in_v": (_i(f[gn]) if gen else _i(f[g])) * vk, "ac_out_v": _i(f[o])})
        return {"kind": "inverter", "port": _i(f[0]), "model": "Radian", "legs": legs,
                "mode": _i(f[16]), "mode_name": code("INV_MODE", _i(f[16])),
                "errors": bits("RADIAN_ERROR", _i(f[17])), "ac_mode": code("AC_MODE", _i(f[18])),
                "battery_v": _i(f[19]) / 10.0, "aux_on": bool(misc & 16),
                "warnings": bits("RADIAN_WARNING", _i(f[21])), "input": "generator" if gen else "grid"}
    if len(f) == 15 and dtype == 3:
        aux = _i(f[8])
        return {"kind": "charge_controller", "port": _i(f[0]),
                "output_a": _i(f[3]) + _i(f[7]) / 10.0, "pv_a": float(_i(f[4])), "pv_v": float(_i(f[5])),
                "daily_kwh": _i(f[6]) / 10.0, "aux_mode": code("CC_AUX_MODE", aux & 63),
                "aux_on": bool(aux & 64), "faults": bits("CC_FAULT", _i(f[9])),
                "mode": _i(f[10]), "mode_name": code("CC_MODE", _i(f[10])),
                "battery_v": _i(f[11]) / 10.0, "daily_ah": _i(f[12])}
    if len(f) == 13 and dtype == 4:
        status = _i(f[10])
        shunts = {}
        for name, idx, bit in (("A", 2, 8), ("B", 3, 16), ("C", 4, 32)):
            amps = _i(f[idx]) / 10.0
            shunts[name] = -amps if status & bit else amps
        enable = f[9].zfill(3)
        temp = _i(f[11])
        ext = _i(f[5])
        return {"kind": "battery_monitor", "port": _i(f[0]), "shunts": shunts,
                "enabled": {n: enable[i] == "0" for i, n in enumerate("ABC")},
                "battery_v": _i(f[7]) / 10.0, "soc": _i(f[8]),
                "temperature_c": None if temp == 99 else temp - 10,
                "charge_params_met": bool(status & 1),
                "extra": {"type": ext & 63, "negative": bool(ext & 64), "raw": _i(f[6])}}
    return None
