"""Read a SUO-KIF description of a site into the monitor's equipment configuration.

A site description uses the terms of kif/EnergySystems.kif section 11 (see
examples/site.kif)::

    (instance FXR1 OutBackFXRInverter)
    (hubPort FXR1 1)
    (ratedContinuousPower FXR1 (MeasureFn 3000 Watt))
    (acInputSource FXR1 Gen1)

``read_site`` parses the text and returns a :class:`SiteDescription`: the
equipment and loads in the same form as the JSON configuration, the
statement each value came from (so a conflict with the data stream can quote
it), and problems found in the statements themselves.  Statements the monitor
has no use for (documentation, other SUMO facts) are kept and listed, not
rejected.  No reasoner is needed; ``python -m monitor.sitekif FILE`` prints
what a file says.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

from loadid import profiles as lprofiles

from . import config as cfgmod

Term = Union[str, list]

TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[()]|[^\s()"]+')

# Classes by the role a device plays in the monitor.  Subclasses of these in
# EnergySystems.kif are listed so a description may use the general or the
# product class.
INVERTER_CLASSES = {"OutBackFXRInverter": "OutBackFXRInverter", "OutBackFXInverter": "OutBackFXInverter",
                    "OutBackRadianInverter": "OutBackRadianInverter", "InverterCharger": None,
                    "PowerInverter": None}
CONTROLLER_CLASSES = {"OutBackFLEXmax": "OutBackFLEXmax", "OutBackMX60": "OutBackMX60", "MPPTChargeController": None,
                      "SolarChargeController": None}
MONITOR_CLASSES = {"OutBackFLEXnetDC", "BatteryMonitor"}
ARRAY_CLASSES = {"PhotovoltaicArray", "SolarPanel"}
BATTERY_CLASSES = set(cfgmod.CELL_LIMITS) | {"Battery", "RechargeableBattery", "EqualizableBattery",
                                             "SmartBatteryPack"}
GENERATOR_CLASSES = {"EngineGenerator", "Generator"}
GRID_CLASSES = {"ElectricalGrid"}
SITE_CLASSES = {"SolarBatteryPowerSystem", "PhysicalSystem"}
CONTROLLER_SYSTEM_CLASSES = {"OutBackMATE3", "PowerSystemController"}
BMS_CLASSES = {"BatteryManagementSystem", "CentralizedBatteryManagementSystem",
               "DistributedBatteryManagementSystem", "ModularBatteryManagementSystem", "ProtectionCircuitModule"}

POWER_UNITS = {"Watt": 1.0, "KiloWatt": 1000.0, "Kilowatt": 1000.0}
#: The relations the monitor reads, with their arities.
USED = {"instance": 2, "hubPort": 2, "ratedContinuousPower": 2, "nominalVoltage": 2,
        "ratedChargeCapacity": 2, "cellsInSeries": 2, "panelCount": 2, "panelRatedPower": 2,
        "suppliesPowerTo": 2, "acInputSource": 2, "monitoredBattery": 2, "shuntChannelMeasures": 3,
        "electricalLoadOf": 2, "systemPart": 2, "maximumArrayVoltage": 2, "stackedWith": 2,
        "statePowerRange": 4, "stateDurationRange": 4, "peakPowerRange": 3, "loadProfile": 2, "termFormat": 3, "maximumCellVoltage": 2, "minimumCellVoltage": 2,
        "chargingTemperatureRange": 3, "managedBattery": 2, "chargeCurrentLimit": 2, "dischargeCurrentLimit": 2,
        "chargeStageTargetVoltage": 3, "lowBatteryCutOutVoltage": 2, "lowBatteryCutInVoltage": 2,
        "highBatteryCutOutVoltage": 2, "highBatteryCutInVoltage": 2, "rebulkVoltage": 2}
STAGE_NAMES = {"BulkChargeStage": "bulk", "AbsorbChargeStage": "absorb", "FloatChargeStage": "float",
               "EqualizeChargeStage": "equalize"}
#: Recommended charge voltages per cell (low, high), as in EnergySystems.kif section 8
#: (recommendedChargeStageVoltagePerCell).
RECOMMENDED_V_PER_CELL = {
    "LithiumIronPhosphateBattery": {"absorb": (3.55, 3.60), "float": (3.30, 3.35)},
    "LeadAcidWetBattery": {"absorb": (2.40, 2.45), "float": (2.25, 2.30), "equalize": (2.58, 2.67)},
    "AbsorbentGlassMatBattery": {"float": (2.25, 2.30)},
    "GelBattery": {"float": (2.175, 2.175)},
}
IGNORED_HEADS = {"documentation", "comment", "format", "relatedInternalConcept"}


@dataclass
class Statement:
    line: int
    text: str
    form: list

    def cite(self) -> Dict:
        return {"line": self.line, "text": self.text}


@dataclass
class SiteDescription:
    site: Optional[str] = None
    equipment: Dict = field(default_factory=dict)
    loads: List[Dict] = field(default_factory=list)
    labels: Dict[str, str] = field(default_factory=dict)
    #: device id -> class named in its instance statement
    classes: Dict[str, str] = field(default_factory=dict)
    #: (device id, attribute) -> the statement the value came from
    sources: Dict[Tuple[str, str], Dict] = field(default_factory=dict)
    issues: List[Dict] = field(default_factory=list)
    unused: List[Dict] = field(default_factory=list)
    statements: int = 0

    def cite(self, device: str, attr: str) -> List[Dict]:
        s = self.sources.get((device, attr))
        return [s] if s else []

    def as_dict(self) -> Dict:
        return {"site": self.site, "equipment": self.equipment, "loads": self.loads, "labels": self.labels,
                "classes": self.classes, "issues": self.issues, "unused": self.unused,
                "statements": self.statements,
                "sources": [{"device": d, "attr": a, **s} for (d, a), s in self.sources.items()]}


# -- parsing --------------------------------------------------------------------------------

def parse(text: str) -> Tuple[List[Statement], List[Dict]]:
    """Top-level forms with their line numbers, and syntax problems."""
    out, problems = [], []
    stack: List[list] = []
    start = (0, 0)
    i, line, n = 0, 1, len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1; i += 1; continue
        if c in " \t\r":
            i += 1; continue
        if c == ";":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "(":
            if not stack:
                start = (i, line)
            stack.append([])
            i += 1; continue
        if c == ")":
            if not stack:
                problems.append(_issue("error", "Unmatched closing parenthesis", f"line {line}", line))
                i += 1; continue
            form = stack.pop()
            if stack:
                stack[-1].append(form)
            else:
                out.append(Statement(start[1], re.sub(r"\s+", " ", text[start[0]:i + 1]), form))
            i += 1; continue
        m = TOKEN.match(text, i)
        tok = m.group(0)
        line += tok.count("\n")
        if stack:
            stack[-1].append(tok)
        else:
            problems.append(_issue("error", "Text outside a statement", f"{tok!r} on line {line}", line))
        i = m.end()
    if stack:
        problems.append(_issue("error", "Unclosed statement",
                               f"the statement starting on line {start[1]} has no closing parenthesis",
                               start[1]))
    return out, problems


def _issue(severity: str, title: str, detail: str, line: Optional[int] = None,
           statements: Optional[List[Dict]] = None) -> Dict:
    return {"severity": severity, "title": title, "detail": detail,
            "statements": statements or ([] if line is None else [{"line": line}])}


def _num(t: Term) -> Optional[float]:
    if isinstance(t, str):
        try:
            return float(t)
        except ValueError:
            return None
    return None


def _measure(t: Term, units: Dict[str, float]) -> Optional[float]:
    """(MeasureFn N Unit) in the given units, or a bare number."""
    if isinstance(t, list) and len(t) == 3 and t[0] == "MeasureFn" and isinstance(t[2], str):
        v = _num(t[1])
        if v is not None and t[2] in units:
            return v * units[t[2]]
        return None
    return _num(t)


def _string(t: Term) -> Optional[str]:
    if isinstance(t, str) and len(t) >= 2 and t[0] == '"' and t[-1] == '"':
        return t[1:-1]
    return None


# -- interpretation ----------------------------------------------------------------------------

def read_site(text: str, load_classes: Optional[set] = None) -> SiteDescription:
    """Interpret a site description.  load_classes: the SUMO classes loadid has
    power profiles for (default: all of data/appliance_load_profiles.json)."""
    if load_classes is None:
        load_classes = set(lprofiles.load_profiles())
    sd = SiteDescription()
    stmts, problems = parse(text)
    sd.issues += problems
    sd.statements = len(stmts)
    facts: Dict[str, List[Statement]] = {}
    for st in stmts:
        f = st.form
        if not f or not isinstance(f[0], str):
            sd.issues.append(_issue("error", "Statement without a relation", st.text, st.line))
            continue
        head = f[0]
        if head in USED:
            if len(f) - 1 != USED[head]:
                sd.issues.append(_issue("error", f"{head} takes {USED[head]} arguments",
                                        f"{st.text} has {len(f) - 1}", st.line))
                continue
            facts.setdefault(head, []).append(st)
        elif head in IGNORED_HEADS:
            continue
        elif head in ("=>", "<=>", "forall", "exists", "and", "or", "not"):
            sd.unused.append({"line": st.line, "text": st.text, "why": "a rule; the monitor reads ground facts only"})
        else:
            sd.unused.append({"line": st.line, "text": st.text, "why": f"the monitor does not use {head}"})

    # Classes of the things named.
    cls: Dict[str, Tuple[str, Statement]] = {}
    for st in facts.get("instance", []):
        thing, c = st.form[1], st.form[2]
        if not isinstance(thing, str) or not isinstance(c, str):
            sd.issues.append(_issue("error", "instance needs a name and a class", st.text, st.line))
            continue
        if thing in cls and cls[thing][0] != c:
            # Several classes are fine in SUMO; the monitor uses the most specific one it knows.
            prev = cls[thing][0]
            if _rank(c, load_classes) <= _rank(prev, load_classes):
                continue
        cls[thing] = (c, st)
    sd.classes = {k: v[0] for k, v in cls.items()}

    def role(name: str) -> Optional[str]:
        c = cls.get(name, (None,))[0]
        if c is None:
            return None
        if c in INVERTER_CLASSES:
            return "inverter"
        if c in CONTROLLER_CLASSES:
            return "charge_controller"
        if c in MONITOR_CLASSES:
            return "battery_monitor"
        if c in ARRAY_CLASSES:
            return "pv_array"
        if c in BATTERY_CLASSES:
            return "battery"
        if c in GENERATOR_CLASSES:
            return "generator"
        if c in GRID_CLASSES:
            return "grid"
        if c in SITE_CLASSES:
            return "site"
        if c in CONTROLLER_SYSTEM_CLASSES:
            return "system_controller"
        if c in BMS_CLASSES:
            return "bms"
        if c in load_classes:
            return "load"
        return "other"

    def src(device: str, attr: str, st: Statement) -> None:
        sd.sources[(device, attr)] = st.cite()

    def single(rel: str) -> Dict[str, Tuple[Term, Statement]]:
        """Values of a single-valued binary relation; a second, different value is an error."""
        out: Dict[str, Tuple[Term, Statement]] = {}
        for st in facts.get(rel, []):
            a, v = st.form[1], st.form[2]
            if not isinstance(a, str):
                sd.issues.append(_issue("error", f"{rel} needs a named device", st.text, st.line))
                continue
            if a in out and out[a][0] != v:
                sd.issues.append(_issue("error", f"Two values for {rel} of {a}",
                                        f"{out[a][1].text} and {st.text}", None,
                                        [out[a][1].cite(), st.cite()]))
                continue
            out[a] = (v, st)
        return out

    for st in facts.get("termFormat", []):
        name, label = st.form[2], _string(st.form[3])
        if isinstance(name, str) and label:
            sd.labels[name] = label

    sites = [k for k in cls if role(k) == "site"]
    if len(sites) > 1:
        sd.issues.append(_issue("warning", "More than one system described",
                                f"{', '.join(sites)}; the monitor shows {sites[0]}", None,
                                [cls[s][1].cite() for s in sites]))
    sd.site = sites[0] if sites else None
    if not sites:
        sd.issues.append(_issue("info", "No system named",
                                "Add (instance MySystem SolarBatteryPowerSystem) to name the site."))

    ports = single("hubPort")
    power = single("ratedContinuousPower")
    nominal = single("nominalVoltage")
    capacity = single("ratedChargeCapacity")
    cells = single("cellsInSeries")
    npanels = single("panelCount")
    panel_w = single("panelRatedPower")
    max_pv = single("maximumArrayVoltage")
    max_cell = single("maximumCellVoltage")
    min_cell = single("minimumCellVoltage")
    supplies: Dict[str, List[Tuple[str, Statement]]] = {}
    for st in facts.get("suppliesPowerTo", []):
        a, b = st.form[1], st.form[2]
        if isinstance(a, str) and isinstance(b, str):
            supplies.setdefault(a, []).append((b, st))

    def port_of(d: str) -> Optional[int]:
        if d not in ports:
            return None
        v, st = ports[d]
        p = _num(v)
        if p is None or p != int(p):
            sd.issues.append(_issue("error", "HUB port must be a whole number", st.text, st.line))
            return None
        if not 1 <= p <= 10:
            sd.issues.append(_issue("error", "HUB port out of range",
                                    f"{st.text}: an OutBack HUB10.3 has ports 1 to 10", st.line))
        src(d, "port", st)
        return int(p)

    def watts(table, d: str, attr: str) -> Optional[float]:
        if d not in table:
            return None
        v, st = table[d]
        w = _measure(v, POWER_UNITS)
        if w is None:
            sd.issues.append(_issue("error", "Power must be (MeasureFn N Watt)", st.text, st.line))
            return None
        src(d, attr, st)
        return w

    def volts(table, d: str, attr: str) -> Optional[float]:
        if d not in table:
            return None
        v, st = table[d]
        x = _measure(v, {"Volt": 1.0})
        if x is None:
            sd.issues.append(_issue("error", "Voltage must be (MeasureFn N Volt)", st.text, st.line))
            return None
        src(d, attr, st)
        return x

    def count(table, d: str, attr: str) -> Optional[int]:
        if d not in table:
            return None
        v, st = table[d]
        x = _num(v)
        if x is None or x < 1 or x != int(x):
            sd.issues.append(_issue("error", f"{attr.replace('_', ' ')} must be a positive whole number",
                                    st.text, st.line))
            return None
        src(d, attr, st)
        return int(x)

    def note_class(d: str) -> None:
        sd.sources[(d, "class")] = cls[d][1].cite()

    eq: Dict = {"pv_arrays": [], "charge_controllers": [], "inverters": [], "battery": None,
                "generator": None, "battery_monitor": None}
    names = list(cls)
    # Charge controllers.
    for d in [n for n in names if role(n) == "charge_controller"]:
        note_class(d)
        c = {"id": d, "model": CONTROLLER_CLASSES.get(cls[d][0]) or "OutBackFLEXmax", "port": port_of(d)}
        v = volts(max_pv, d, "max_pv_v")
        if v is not None:
            c["max_pv_v"] = v
        eq["charge_controllers"].append(c)
    cc_ids = {c["id"] for c in eq["charge_controllers"]}
    # Arrays.
    for d in [n for n in names if role(n) == "pv_array"]:
        note_class(d)
        a = {"id": d, "panels": count(npanels, d, "panels") or 0, "panel_w": watts(panel_w, d, "panel_w") or 0}
        rated = watts(power, d, "rated_w")
        if rated and not (a["panels"] and a["panel_w"]):
            a["panels"], a["panel_w"] = 1, rated
        elif rated and abs(rated - a["panels"] * a["panel_w"]) > 1:
            sd.issues.append(_issue("error", f"The rating of {d} does not add up",
                                    f"{a['panels']} panels of {a['panel_w']:.0f} W make "
                                    f"{a['panels'] * a['panel_w']:.0f} W, not {rated:.0f} W",
                                    None, sd.cite(d, "rated_w") + sd.cite(d, "panels")))
        to = [b for b, _ in supplies.get(d, [])]
        ccs = [b for b in to if b in cc_ids]
        if ccs:
            a["controller"] = ccs[0]
            src(d, "controller", next(st for b, st in supplies[d] if b == ccs[0]))
        elif to:
            sd.issues.append(_issue("error", f"{d} supplies power to something that is not a charge controller",
                                    ", ".join(to), None, [st.cite() for _, st in supplies[d]]))
        else:
            sd.issues.append(_issue("warning", f"No charge controller for {d}",
                                    f"Add (suppliesPowerTo {d} CONTROLLER).", cls[d][1].line))
        if not (a["panels"] and a["panel_w"]):
            sd.issues.append(_issue("warning", f"No rating for {d}",
                                    f"Add (panelCount {d} N) and (panelRatedPower {d} (MeasureFn W Watt)) "
                                    "so solar output can be checked against it.", cls[d][1].line))
        eq["pv_arrays"].append(a)
    # Inverters and their AC sources.
    for d in [n for n in names if role(n) == "inverter"]:
        note_class(d)
        model = INVERTER_CLASSES.get(cls[d][0]) or "OutBackFXRInverter"
        if INVERTER_CLASSES.get(cls[d][0]) is None:
            sd.issues.append(_issue("info", f"Model of {d} not given",
                                    f"{cls[d][0]} is general; the monitor assumes an FXR. Use "
                                    "OutBackFXRInverter, OutBackFXInverter or OutBackRadianInverter.",
                                    cls[d][1].line))
        inv = {"id": d, "model": model, "port": port_of(d)}
        w = watts(power, d, "rated_w")
        if w:
            inv["rated_w"] = w
        eq["inverters"].append(inv)
    sources_of = {}
    for st in facts.get("acInputSource", []):
        inv, s = st.form[1], st.form[2]
        if isinstance(inv, str) and isinstance(s, str):
            sources_of.setdefault(inv, []).append((s, st))
    for inv in eq["inverters"]:
        for s, st in sources_of.get(inv["id"], []):
            r = role(s)
            if r in ("generator", "grid"):
                inv["ac_input"] = r
                inv["ac_source_id"] = s
                src(inv["id"], "ac_input", st)
            else:
                sd.issues.append(_issue("error", f"Unknown AC source for {inv['id']}",
                                        f"{s} is not described as an EngineGenerator or the ElectricalGrid",
                                        st.line))
        if "ac_input" not in inv:
            inv["ac_input"] = "none"
    for st in facts.get("acInputSource", []):
        if st.form[1] not in {i["id"] for i in eq["inverters"]}:
            sd.issues.append(_issue("error", "acInputSource of something that is not an inverter", st.text, st.line))
    # Battery bank.
    banks = [n for n in names if role(n) == "battery"]
    if len(banks) > 1:
        sd.issues.append(_issue("warning", "More than one battery bank",
                                f"{', '.join(banks)}; the monitor follows {banks[0]}", None,
                                [cls[b][1].cite() for b in banks]))
    if banks:
        b = banks[0]
        note_class(b)
        chem = cls[b][0] if cls[b][0] in cfgmod.CELL_LIMITS else None
        if chem is None:
            sd.issues.append(_issue("warning", f"Chemistry of {b} not given",
                                    f"{cls[b][0]} is general; voltage limits assume LiFePO4. Use "
                                    "LithiumIronPhosphateBattery, LeadAcidWetBattery, AbsorbentGlassMatBattery, "
                                    "GelBattery or LithiumIonBattery.", cls[b][1].line))
            chem = "LithiumIronPhosphateBattery"
        bat = {"id": b, "chemistry": chem}
        v = volts(nominal, b, "nominal_v")
        if v:
            bat["nominal_v"] = v
            if v not in (12, 24, 36, 48):
                sd.issues.append(_issue("warning", f"Unusual nominal voltage for {b}",
                                        f"{v:g} V; OutBack systems are 12, 24 or 48 V", None, sd.cite(b, "nominal_v")))
        else:
            sd.issues.append(_issue("warning", f"No nominal voltage for {b}",
                                    f"Add (nominalVoltage {b} (MeasureFn 48 Volt)).", cls[b][1].line))
        if b in capacity:
            ah = _measure(capacity[b][0], {"AmpereHour": 1.0})
            if ah is None:
                sd.issues.append(_issue("error", "Capacity must be (MeasureFn N AmpereHour)",
                                        capacity[b][1].text, capacity[b][1].line))
            else:
                bat["capacity_ah"] = ah
                src(b, "capacity_ah", capacity[b][1])
        n = count(cells, b, "cells_in_series")
        if n:
            bat["cells_in_series"] = n
            if v:
                per = cfgmod.NOMINAL_CELL_V.get(chem, 2.0)
                if abs(n * per - v) > 0.15 * v:
                    sd.issues.append(_issue("error", f"Cells and voltage of {b} disagree",
                                            f"{n} cells of {per:g} V make {n * per:g} V, not a {v:g} V bank",
                                            None, sd.cite(b, "cells_in_series") + sd.cite(b, "nominal_v")))
        for table, key in ((max_cell, "max_cell_v"), (min_cell, "min_cell_v")):
            x = volts(table, b, key)
            if x:
                bat[key] = x
        for st in facts.get("chargingTemperatureRange", []):
            if st.form[1] == b:
                lo, hi = _num(st.form[2]), _num(st.form[3])
                if lo is None or hi is None or lo > hi:
                    sd.issues.append(_issue("error", "chargingTemperatureRange needs two numbers, low first",
                                            st.text, st.line))
                else:
                    bat["charge_temp_c"] = [lo, hi]
                    src(b, "charge_temp_c", st)
        # Current limits of the battery management system that manages this bank.
        bms = [st.form[1] for st in facts.get("managedBattery", []) if st.form[2] == b]
        for rel, key in (("chargeCurrentLimit", "max_charge_a"), ("dischargeCurrentLimit", "max_discharge_a")):
            for st in facts.get(rel, []):
                if st.form[1] in bms:
                    a = _measure(st.form[2], {"Ampere": 1.0})
                    if a is None or a <= 0:
                        sd.issues.append(_issue("error", f"{rel} needs a positive number of amperes", st.text, st.line))
                    else:
                        bat[key] = a
                        src(b, key, st)
        eq["battery"] = bat
        for cc in eq["charge_controllers"]:
            if not any(t == b for t, _ in supplies.get(cc["id"], [])):
                sd.issues.append(_issue("info", f"{cc['id']} not wired to {b}",
                                        f"Add (suppliesPowerTo {cc['id']} {b}).", None, sd.cite(cc["id"], "class")))
    else:
        sd.issues.append(_issue("warning", "No battery bank described",
                                "Add (instance Bank1 LithiumIronPhosphateBattery) or another chemistry."))
    # Generator.
    gens = [n for n in names if role(n) == "generator"]
    if gens:
        g = gens[0]
        note_class(g)
        eq["generator"] = {"id": g, "rated_w": watts(power, g, "rated_w") or 0}
    # Battery monitor and shunts.
    mons = [n for n in names if role(n) == "battery_monitor"]
    if mons:
        m = mons[0]
        note_class(m)
        shunts = {"A": "none", "B": "none", "C": "none"}
        for st in facts.get("shuntChannelMeasures", []):
            if st.form[1] != m:
                continue
            ch, dev = _string(st.form[2]), st.form[3]
            if ch not in ("A", "B", "C"):
                sd.issues.append(_issue("error", "Shunt channel must be \"A\", \"B\" or \"C\"", st.text, st.line))
                continue
            r = role(dev) if isinstance(dev, str) else None
            shunts[ch] = {"inverter": "inverter", "charge_controller": "charge_controller",
                          "battery": "battery"}.get(r, "dc_load")
            src(m, f"shunt_{ch}", st)
            if r is None:
                sd.issues.append(_issue("info", f"Shunt {ch} measures {dev}, which is not described",
                                        "It is treated as a DC load.", st.line))
        eq["battery_monitor"] = {"id": m, "port": port_of(m), "shunts": shunts}
    # Loads.
    load_of = {st.form[1]: st for st in facts.get("electricalLoadOf", []) if isinstance(st.form[1], str)}
    ranges: Dict[str, Dict[str, list]] = {}
    for st in facts.get("statePowerRange", []):
        d, s_name, lo, hi = st.form[1], _string(st.form[2]), _num(st.form[3]), _num(st.form[4])
        if not isinstance(d, str) or s_name is None or lo is None or hi is None:
            sd.issues.append(_issue("error", "statePowerRange needs a device, a \"state\" and two numbers",
                                    st.text, st.line))
            continue
        if lo > hi:
            sd.issues.append(_issue("error", "Power range upside down", st.text, st.line))
            continue
        ranges.setdefault(d, {})[s_name] = [lo, hi]
        src(d, f"state:{s_name}", st)
    durations: Dict[str, Dict[str, list]] = {}
    for st in facts.get("stateDurationRange", []):
        d, s_name, lo, hi = st.form[1], _string(st.form[2]), _num(st.form[3]), _num(st.form[4])
        if not isinstance(d, str) or s_name is None or lo is None or hi is None:
            sd.issues.append(_issue("error", "stateDurationRange needs a device, a \"state\" and two numbers "
                                    "of minutes", st.text, st.line))
            continue
        if lo > hi or lo < 0:
            sd.issues.append(_issue("error", "Duration range upside down or negative", st.text, st.line))
            continue
        durations.setdefault(d, {})[s_name] = [lo * 60.0, hi * 60.0]
        src(d, f"duration:{s_name}", st)
    peaks: Dict[str, list] = {}
    for st in facts.get("peakPowerRange", []):
        d, lo, hi = st.form[1], _num(st.form[2]), _num(st.form[3])
        if not isinstance(d, str) or lo is None or hi is None:
            sd.issues.append(_issue("error", "peakPowerRange needs a device and two numbers", st.text, st.line))
            continue
        if lo > hi:
            sd.issues.append(_issue("error", "Peak power range upside down", st.text, st.line))
            continue
        peaks[d] = [lo, hi]
        src(d, "peak", st)
    # A device stated to have an always-on baseline profile is treated as on
    # all the time, whatever its class's typical profile.
    always_on = {st.form[1] for st in facts.get("loadProfile", [])
                 if isinstance(st.form[1], str) and st.form[2] == "AlwaysOnBaselineLoadProfile"}
    for d in always_on:
        src(d, "always_on", next(st for st in facts["loadProfile"] if st.form[1] == d))
    profiles = lprofiles.load_profiles()
    for d in names:
        r = role(d)
        if r == "load" or (d in load_of and r == "other"):
            stated = r == "other" and d in ranges
            if r == "other" and not stated:
                sd.issues.append(_issue("warning", f"No power profile for {cls[d][0]}",
                                        f"{d} is listed as a load, but loadid knows no profile for {cls[d][0]}; "
                                        "give its power with statePowerRange (for example "
                                        f"(statePowerRange {d} \"on\" 20 45)) so it can be recognized.",
                                        None, [load_of[d].cite()]))
                continue
            if stated:
                sd.issues.append(_issue("info", f"{d} is known from its own statements",
                                        f"loadid has no profile for {cls[d][0]}, so {d} is recognized from its "
                                        "statePowerRange alone.", None, [load_of[d].cite()]))
            note_class(d)
            dev = {"id": d, "sumo_class": cls[d][0]}
            if d in sd.labels:
                dev["label"] = sd.labels[d]
            if d in ranges and stated:
                dev["states"] = dict(ranges[d])
            elif d in ranges:
                known = {s.name for s in profiles[cls[d][0]].states}
                bad = [s for s in ranges[d] if s not in known]
                for s in bad:
                    sd.issues.append(_issue("error", f"{cls[d][0]} has no state \"{s}\"",
                                            f"Its states are: {', '.join(sorted(known))}", None, sd.cite(d, f"state:{s}")))
                dev["states"] = {s: v for s, v in ranges[d].items() if s not in bad}
            if d in durations:
                known = set(ranges.get(d, {})) if stated else {s.name for s in profiles[cls[d][0]].states}
                for s in [s for s in durations[d] if s not in known]:
                    sd.issues.append(_issue("error", f"{cls[d][0]} has no state \"{s}\"",
                                            f"Its states are: {', '.join(sorted(known))}", None,
                                            sd.cite(d, f"duration:{s}")))
                dev["durations_s"] = {s: v for s, v in durations[d].items() if s in known}
            if d in peaks:
                dev["peak_w"] = peaks[d]
            if d in always_on:
                dev["always_on"] = True
            sd.loads.append(dev)
    for d, st in load_of.items():
        if d not in cls:
            sd.issues.append(_issue("error", f"{d} has no class", f"Add (instance {d} CLASS).", st.line))
    # Every device should have a port when it talks to the MATE3.
    for group in ("charge_controllers", "inverters"):
        for item in eq[group]:
            if item["port"] is None:
                sd.issues.append(_issue("info", f"No HUB port for {item['id']}",
                                        f"Until (hubPort {item['id']} N) is added, the monitor matches it to the "
                                        "only device of its kind that reports, and the System tab says which port "
                                        "that is.", None, sd.cite(item["id"], "class")))
    if eq["battery_monitor"] and eq["battery_monitor"]["port"] is None:
        m = eq["battery_monitor"]["id"]
        sd.issues.append(_issue("info", f"No HUB port for {m}",
                                f"Until (hubPort {m} N) is added, the monitor matches it to the only battery "
                                "monitor that reports.", None, sd.cite(m, "class")))
    # One device per port.
    seen: Dict[int, str] = {}
    for d, (v, st) in ports.items():
        p = _num(v)
        if p is None:
            continue
        if int(p) in seen:
            sd.issues.append(_issue("error", f"Two devices on HUB port {int(p)}",
                                    f"{seen[int(p)]} and {d}", None, sd.cite(seen[int(p)], "port") + [st.cite()]))
        seen[int(p)] = d
    for d in names:
        if role(d) == "other" and d not in load_of:
            sd.unused.append({"line": cls[d][1].line, "text": cls[d][1].text,
                              "why": f"{cls[d][0]} is not a device the monitor shows"})
    _charge_settings(sd, facts, eq, src)
    sd.equipment = eq
    return sd


def _charge_settings(sd: "SiteDescription", facts: Dict, eq: Dict, src) -> None:
    """Chargers' stage voltages and inverters' battery cut-outs, checked against
    the battery: its chemistry's recommended voltages per cell (section 8) and
    the cell limits given for it."""
    chargers = {i["id"]: i for i in (eq["inverters"] + eq["charge_controllers"])}
    for st in facts.get("chargeStageTargetVoltage", []):
        dev, stage, val = st.form[1], st.form[2], st.form[3]
        v = _measure(val, {"Volt": 1.0})
        if dev not in chargers:
            sd.issues.append(_issue("error", "chargeStageTargetVoltage of something that is not a charger",
                                    st.text, st.line))
            continue
        if stage not in STAGE_NAMES or v is None:
            sd.issues.append(_issue("error", "chargeStageTargetVoltage needs a charge stage and (MeasureFn N Volt)",
                                    st.text, st.line))
            continue
        chargers[dev].setdefault("targets", {})[STAGE_NAMES[stage]] = v
        src(dev, f"target:{STAGE_NAMES[stage]}", st)
    invs = {i["id"]: i for i in eq["inverters"]}
    for st in facts.get("rebulkVoltage", []):
        dev, v = st.form[1], _measure(st.form[2], {"Volt": 1.0})
        if dev not in chargers or v is None:
            sd.issues.append(_issue("error", "rebulkVoltage needs a charger and (MeasureFn N Volt)", st.text, st.line))
            continue
        chargers[dev]["rebulk_v"] = v
        src(dev, "rebulk_v", st)
        fl = (chargers[dev].get("targets") or {}).get("float")
        if fl is not None and v >= fl:
            sd.issues.append(_issue("error", f"{dev}'s rebulk voltage is not below its float voltage",
                                    f"rebulk {v:g} V, float {fl:g} V: a battery held at float would rebulk "
                                    "at once.", None, sd.cite(dev, "rebulk_v") + sd.cite(dev, "target:float")))
    for rel, key in (("lowBatteryCutOutVoltage", "low_cutout_v"), ("lowBatteryCutInVoltage", "low_cutin_v"),
                     ("highBatteryCutOutVoltage", "high_cutout_v"), ("highBatteryCutInVoltage", "high_cutin_v")):
        for st in facts.get(rel, []):
            dev, v = st.form[1], _measure(st.form[2], {"Volt": 1.0})
            if dev not in invs or v is None:
                sd.issues.append(_issue("error", f"{rel} needs an inverter and (MeasureFn N Volt)", st.text, st.line))
                continue
            invs[dev][key] = v
            src(dev, key, st)
    bat = eq.get("battery") or {}
    n, chem = bat.get("cells_in_series"), bat.get("chemistry")
    if not n:
        return
    rec = RECOMMENDED_V_PER_CELL.get(chem, {})
    # The cell limits given for the battery, else the chemistry's defaults (config.CELL_LIMITS).
    defaults = cfgmod.CELL_LIMITS.get(chem, (None, None, None))
    vmax = bat.get("max_cell_v") or defaults[1]
    vmin = bat.get("min_cell_v") or defaults[0]
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", chem or "battery").replace(" Battery", "")
    for dev, item in chargers.items():
        for stage, v in (item.get("targets") or {}).items():
            per = v / n
            cite = sd.cite(dev, f"target:{stage}") + sd.cite(bat["id"], "cells_in_series")
            if vmax and stage != "equalize" and per > vmax + 0.005:
                sd.issues.append(_issue("error", f"{dev}'s {stage} voltage is above the battery's limit",
                                        f"{v:g} V is {per:.3f} V per cell over {n} cells, above the {vmax:g} V per "
                                        f"cell maximum given for {bat['id']}.", None,
                                        cite + sd.cite(bat["id"], "max_cell_v")))
                continue
            if stage == "equalize" and chem not in cfgmod.EQUALIZABLE:
                sd.issues.append(_issue("info", f"{dev} has an equalize setting",
                                        f"{v:g} V; a {name} battery must never be equalized (only an "
                                        "EqualizableBattery is), so this setting should never be used.", None, cite))
                continue
            lo_hi = rec.get(stage)
            if not lo_hi:
                continue
            lo, hi = lo_hi
            # Makers often float lithium a little above the generic range, so float is given more room.
            above = 0.15 if stage == "float" else 0.05
            if per < lo - 0.02:
                sd.issues.append(_issue("warning", f"{dev}'s {stage} voltage is low for {name}",
                                        f"{v:g} V is {per:.3f} V per cell over {n} cells; {name} is {stage}ed at "
                                        f"{lo:g}–{hi:g} V per cell ({lo * n:.1f}–{hi * n:.1f} V)."
                                        + (" Charging from this charger may never fill the battery."
                                           if stage == "absorb" else ""), None, cite))
            elif per > hi + above:
                sd.issues.append(_issue("warning", f"{dev}'s {stage} voltage is high for {name}",
                                        f"{v:g} V is {per:.3f} V per cell over {n} cells; {name} is {stage}ed at "
                                        f"{lo:g}–{hi:g} V per cell ({lo * n:.1f}–{hi * n:.1f} V).", None, cite))
    for dev, inv in invs.items():
        lo_out, lo_in, hi_out = inv.get("low_cutout_v"), inv.get("low_cutin_v"), inv.get("high_cutout_v")
        hi_in = inv.get("high_cutin_v")
        if hi_out and hi_in and hi_in > hi_out:
            sd.issues.append(_issue("error", f"{dev}'s high-battery cut-in is above its cut-out",
                                    f"cut-out {hi_out:g} V, cut-in {hi_in:g} V: the cut-in must be at or below the "
                                    "cut-out.", None, sd.cite(dev, "high_cutout_v") + sd.cite(dev, "high_cutin_v")))
        if lo_out and lo_in and lo_in <= lo_out:
            sd.issues.append(_issue("error", f"{dev}'s low-battery cut-in is not above its cut-out",
                                    f"cut-out {lo_out:g} V, cut-in {lo_in:g} V", None,
                                    sd.cite(dev, "low_cutout_v") + sd.cite(dev, "low_cutin_v")))
        if lo_out and vmin and lo_out < vmin * n:
            sd.issues.append(_issue("warning", f"{dev} cuts out below the battery's minimum",
                                    f"{dev} keeps inverting down to {lo_out:g} V, below the {vmin * n:.1f} V "
                                    f"({vmin:g} V per cell) given for {bat['id']}: its BMS would disconnect first.",
                                    None, sd.cite(dev, "low_cutout_v") + sd.cite(bat["id"], "min_cell_v")))
        if hi_out and vmax and hi_out > vmax * n:
            sd.issues.append(_issue("warning", f"{dev} cuts out above the battery's maximum",
                                    f"{dev} allows up to {hi_out:g} V, above the {vmax * n:.1f} V ({vmax:g} V per "
                                    f"cell) given for {bat['id']}.", None,
                                    sd.cite(dev, "high_cutout_v") + sd.cite(bat["id"], "max_cell_v")))


def _rank(c: str, load_classes: set) -> int:
    """How specific a class is for the monitor's purposes (higher wins)."""
    for table, hi in ((INVERTER_CLASSES, 2), (CONTROLLER_CLASSES, 2)):
        if c in table:
            return hi if table[c] else 1
    if c in cfgmod.CELL_LIMITS or c in ("OutBackFLEXnetDC", "EngineGenerator"):
        return 2
    if c in load_classes:
        return 2
    if c in BATTERY_CLASSES | MONITOR_CLASSES | ARRAY_CLASSES | GENERATOR_CLASSES | GRID_CLASSES | SITE_CLASSES:
        return 1
    return 0


def apply(cfg_json: Dict, sd: SiteDescription) -> Tuple[Dict, List[Dict]]:
    """The configuration with the description's equipment and loads in place of
    the JSON file's, and the places where the two disagree."""
    out = dict(cfg_json)
    notes: List[Dict] = []
    old = cfg_json.get("equipment") or {}
    eq = {k: v for k, v in sd.equipment.items()}
    if eq.get("battery") is None:
        eq["battery"] = old.get("battery") or cfgmod.DEFAULT["equipment"]["battery"]
    for inv in eq["inverters"]:
        if inv.get("ac_input") == "none":
            inv["ac_input"] = "generator" if eq.get("generator") else "grid"
            inv["ac_input_declared"] = False
        else:
            inv["ac_input_declared"] = True
    # Disagreements with the JSON equipment list, when it has one.
    def by_id(lst):
        return {x.get("id"): x for x in lst or []}
    for group in ("pv_arrays", "charge_controllers", "inverters"):
        o = by_id(old.get(group))
        for item in eq[group]:
            j = o.get(item["id"])
            if not j:
                continue
            for k, v in item.items():
                if k in j and j[k] not in (None, "") and v not in (None, "") and j[k] != v:
                    notes.append(_issue("info", f"{item['id']}: the description and the JSON list differ",
                                        f"{k} is {v!r} in the description and {j[k]!r} in the JSON file; "
                                        "the monitor uses the description", None, sd.cite(item["id"], k)))
    out["equipment"] = eq
    if sd.loads:
        jl = by_id(cfg_json.get("loads"))
        loads = []
        for d in sd.loads:
            j = jl.get(d["id"], {})
            merged = dict(j, **d)
            if "states" not in d and j.get("states"):
                merged["states"] = j["states"]
            loads.append(merged)
        out["loads"] = loads
    if sd.site:
        out["site"] = sd.site
    return out, notes


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Show what the monitor reads from a site description.")
    ap.add_argument("kif", type=Path)
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    a = ap.parse_args(argv)
    sd = read_site(a.kif.read_text())
    if a.json:
        print(json.dumps(sd.as_dict(), indent=2))
        return 0
    print(f"{sd.statements} statements; site {sd.site}")
    print(json.dumps({"equipment": sd.equipment, "loads": len(sd.loads)}, indent=2))
    for i in sd.issues:
        lines = ", ".join(str(s.get("line")) for s in i["statements"] if s.get("line"))
        print(f"{i['severity']:7} {i['title']}: {i['detail']}" + (f" (line {lines})" if lines else ""))
    for u in sd.unused:
        print(f"unused  line {u['line']}: {u['why']}")
    return 1 if any(i["severity"] == "error" for i in sd.issues) else 0


if __name__ == "__main__":
    sys.exit(main())
