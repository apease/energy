"""Site configuration: the equipment of an OutBack system and the loads it powers.

One JSON file describes the site (see examples/site.json)::

    {"site": "HomeSystem",
     "equipment": {
       "pv_arrays":   [{"id": "RoofArray", "panels": 12, "panel_w": 400, "controller": "FM80"}],
       "charge_controllers": [{"id": "FM80", "model": "OutBackFLEXmax", "port": 3}],
       "inverters":   [{"id": "FXR1", "model": "OutBackFXRInverter", "port": 1,
                        "rated_w": 3000, "ac_input": "generator"}],
       "battery":     {"id": "Bank1", "chemistry": "LithiumIronPhosphateBattery",
                       "nominal_v": 48, "capacity_ah": 400, "cells_in_series": 16},
       "generator":   {"id": "Gen1", "rated_w": 7000},
       "battery_monitor": {"id": "FNDC", "port": 2,
                           "shunts": {"A": "inverter", "B": "charge_controller", "C": "none"}}},
     "loads": [ ...loadid inventory devices... ],
     "alerts": {"soc_warning": 30, "soc_critical": 15}}

``loads`` uses the loadid inventory format (id, sumo_class, optional states).
Battery voltage limits default by chemistry and may be overridden with
``max_cell_v`` / ``min_cell_v`` in ``battery``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

#: Per-cell voltage alarm limits by chemistry, (low, high, high while equalizing).
#: LiFePO4's 3.65 V ceiling is the BMS limit cited in kif/EnergySystems.kif
#: section 9; the others are common practice and should be checked against the
#: battery's datasheet (the UI lets the user override them).
CELL_LIMITS: Dict[str, Tuple[float, float, float]] = {
    "LeadAcidWetBattery": (1.75, 2.50, 2.70),
    "AbsorbentGlassMatBattery": (1.75, 2.45, 2.45),
    "GelBattery": (1.75, 2.40, 2.40),
    "ValveRegulatedLeadAcidBattery": (1.75, 2.45, 2.45),
    "LeadAcidBattery": (1.75, 2.50, 2.70),
    "LithiumIronPhosphateBattery": (2.50, 3.65, 3.65),
    "LithiumIonBattery": (3.00, 4.20, 4.20),
}
NOMINAL_CELL_V = {"LithiumIronPhosphateBattery": 3.2, "LithiumIonBattery": 3.7}
EQUALIZABLE = {"LeadAcidWetBattery", "LeadAcidBattery"}
#: Typical LiFePO4 charging range; check the datasheet.
LITHIUM_CHARGE_TEMP_C = (0.0, 45.0)

CHEMISTRIES = list(CELL_LIMITS)
INVERTER_MODELS = ["OutBackFXRInverter", "OutBackFXInverter", "OutBackRadianInverter"]
CONTROLLER_MODELS = ["OutBackFLEXmax", "OutBackMX60"]
SHUNT_ROLES = ["inverter", "charge_controller", "battery", "dc_load", "none"]

DEFAULT = {
    "site": "HomeSystem",
    "equipment": {
        "pv_arrays": [], "charge_controllers": [], "inverters": [],
        "battery": {"id": "BatteryBank", "chemistry": "LithiumIronPhosphateBattery",
                    "nominal_v": 48, "capacity_ah": 200},
        "generator": None, "battery_monitor": None,
    },
    "loads": [],
    "alerts": {"soc_warning": 30, "soc_critical": 15, "stale_s": 15,
               "unexplained_w": 300, "unexplained_min": 5},
    "calibration": None,
}


class ConfigError(ValueError):
    pass


def _merge(base: Dict, over: Dict) -> Dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def normalize(cfg: Dict) -> Dict:
    cfg = _merge(DEFAULT, cfg)
    eq = cfg["equipment"]
    bat = eq.get("battery") or {}
    chem = bat.get("chemistry", "LithiumIronPhosphateBattery")
    if chem not in CELL_LIMITS:
        raise ConfigError(f"unknown battery chemistry {chem!r}; choose one of {', '.join(CHEMISTRIES)}")
    if not bat.get("cells_in_series"):
        cell = NOMINAL_CELL_V.get(chem, 2.0)
        bat["cells_in_series"] = int(round(float(bat.get("nominal_v", 48)) / cell))
    lo, hi, eq_hi = CELL_LIMITS[chem]
    bat.setdefault("min_cell_v", lo)
    bat.setdefault("max_cell_v", hi)
    bat.setdefault("max_cell_v_equalize", eq_hi)
    eq["battery"] = bat
    ids = set()
    for group in ("pv_arrays", "charge_controllers", "inverters"):
        for item in eq.get(group) or []:
            if not item.get("id"):
                raise ConfigError(f"every entry in {group} needs an id")
            ids.add(item["id"])
    for inv in eq.get("inverters") or []:
        if inv.get("model", "OutBackFXRInverter") not in INVERTER_MODELS:
            raise ConfigError(f"unknown inverter model {inv.get('model')!r}")
        inv.setdefault("ac_input", "grid")
    mon = eq.get("battery_monitor")
    if mon:
        for name, role in (mon.get("shunts") or {}).items():
            if name not in "ABC" or role not in SHUNT_ROLES:
                raise ConfigError(f"shunt {name}: role must be one of {', '.join(SHUNT_ROLES)}")
    return cfg


def load(path: Path) -> Dict:
    return normalize(json.loads(Path(path).read_text()))


def save(cfg: Dict, path: Path) -> None:
    Path(path).write_text(json.dumps(cfg, indent=2) + "\n")


def inverter_shunt(cfg: Dict) -> Optional[Tuple[str, str]]:
    """(shunt, 'inverter' or 'battery') for loadid's DC load input, if any."""
    mon = cfg["equipment"].get("battery_monitor")
    if not mon:
        return None
    shunts = mon.get("shunts") or {}
    for name, role in shunts.items():
        if role == "inverter":
            return name, "inverter"
    for name, role in shunts.items():
        if role == "battery":
            return name, "battery"
    return None


def inventory_dict(cfg: Dict) -> Dict:
    """The loads as a loadid inventory, plus the DC shunt setting."""
    inv = {"site": cfg["site"], "site_class": "SolarBatteryPowerSystem", "devices": cfg["loads"]}
    sh = inverter_shunt(cfg)
    if sh:
        inv["dc_shunt"] = {"shunt": sh[0], "measures": sh[1]}
    return inv


def pv_rated_w(cfg: Dict) -> float:
    return sum(float(a.get("panels", 0)) * float(a.get("panel_w", 0))
               for a in cfg["equipment"].get("pv_arrays") or [])
