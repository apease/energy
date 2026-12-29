"""Alert rules: device faults and warnings, battery limits, and data anomalies."""

from __future__ import annotations

import time
from typing import Dict, List, Optional

from . import config as cfgmod

SEVERITY_ORDER = {"critical": 0, "serious": 1, "warning": 2, "info": 3}


def _a(key: str, severity: str, title: str, detail: str) -> Dict:
    return {"id": key, "severity": severity, "title": title, "detail": detail}


#: How far back the charge-cutoff check looks.
CUTOFF_WINDOW_S = 900
#: A drop from at least this much charge current (or 5% of the battery's
#: capacity in amperes, if larger) to under CUTOFF_TO_A within CUTOFF_GAP_S is
#: a cutoff; a charger ending a charge tapers over minutes instead.
CUTOFF_FROM_A = 10.0
CUTOFF_TO_A = 2.0
#: The longest time a cutoff's drop may take.
CUTOFF_GAP_S = 10.0
#: A battery reading this far above the battery's own maximum cannot come from
#: a connected battery: the battery has let go and the charger is driving the
#: DC bus by itself.
SPIKE_MARGIN_V = 1.0


def charge_cutoffs(rows: List[Dict], cfg: Dict) -> Optional[Dict]:
    """Sudden ends of charging while the AC source stays connected, and voltage
    spikes, in the per-sample summaries ``rows``.

    A battery's BMS that disconnects under charge (a cell or one battery of a
    series string at its limit) stops the charge current at once, and the
    charger, still pushing, drives the DC bus far above the battery's voltage
    for a moment.  When the battery reconnects the charger ramps back up, so
    the cycle repeats every minute or so for as long as the AC source runs.
    A generator stopping also ends the charge at once, but then the AC input
    goes with it; that is not counted.  Returns None when nothing was seen.
    """
    bat = cfg["equipment"]["battery"]
    v_max = bat["cells_in_series"] * bat["max_cell_v"]
    from_a = max(CUTOFF_FROM_A, 0.05 * float(bat.get("capacity_ah") or 0))
    cuts, spikes, peak = [], [], 0.0
    charging: List[Dict] = []        # samples of the last CUTOFF_GAP_S with the charger on
    for r in rows:
        vm = r.get("battery_v_max")
        if vm and vm > v_max + SPIKE_MARGIN_V:
            spikes.append(r["t"])
            peak = max(peak, vm)
        charging = [p for p in charging if r["t"] - p["t"] <= CUTOFF_GAP_S]
        a = r.get("battery_a")
        if (a is not None and a < CUTOFF_TO_A and (r.get("ac_input_w") or 0) > 50
                and any(p["battery_a"] >= from_a for p in charging)):
            cuts.append(r["t"])
            charging = []
        if a is not None and (r.get("charger_w") or 0) > 0:
            charging.append(r)
    if not cuts and not spikes:
        return None
    return {"cutoffs": cuts, "spikes": spikes, "peak_v": peak, "limit_v": v_max,
            "last": max(cuts + spikes)}


def _cutoff_alert(c: Dict) -> Dict:
    n, k = len(c["cutoffs"]), len(c["spikes"])
    parts = []
    if n:
        parts.append(f"charging stopped abruptly {n} time{'s' if n > 1 else ''} while the AC source "
                     "stayed connected")
    if k:
        parts.append(f"the battery reading spiked to {c['peak_v']:.1f} V, above the battery's "
                     f"{c['limit_v']:.1f} V maximum")
    detail = ("In the last 15 minutes " + " and ".join(parts) + ". This is what a battery's BMS "
              "disconnecting under charge looks like: in a series string, one battery or cell at its limit "
              "before the others. Stop the generator or grid charging; then check each battery's voltage "
              "for an imbalance, and whether the inverter charger's absorb voltage is set too high.")
    severity = "serious" if n + k >= 2 else "warning"
    return _a("bmscutoff", severity, "Battery disconnecting while charging", detail)


def evaluate(snap: Optional[Dict], cfg: Dict, store_info: Dict, analysis: Optional[Dict],
             recent: Optional[List[Dict]] = None) -> List[Dict]:
    out: List[Dict] = []
    al = cfg["alerts"]
    if snap is None:
        return [_a("nodata", "critical", "No data", "Nothing has been received from the MATE3 yet.")]
    if store_info["seconds_since_data"] > al["stale_s"]:
        out.append(_a("stale", "critical", "Data stopped",
                      f"No MATE3 records for {store_info['seconds_since_data']:.0f} s."))
    if store_info["records"] > 100 and store_info["bad_checksums"] / store_info["records"] > 0.01:
        out.append(_a("checksum", "warning", "Corrupted records",
                      f"{store_info['bad_checksums']} records failed their checksum."))

    eq = cfg["equipment"]
    bat = eq["battery"]
    chem = bat["chemistry"]
    devices = snap.get("devices", {})
    equalizing = False
    for key, d in devices.items():
        name = _name(cfg, d)
        if d["kind"] == "inverter":
            for e in d["errors"]:
                out.append(_a(f"{key}:err:{e}", "critical", f"{name}: {e}", "Inverter error reported by the MATE3."))
            for w in d["warnings"]:
                out.append(_a(f"{key}:warn:{w}", "warning", f"{name}: {w}", "Inverter warning reported by the MATE3."))
            if d["mode"] in (90, 91, 92):
                out.append(_a(f"{key}:mode", "critical", f"{name}: {d['mode_name']}", "Inverter operating mode."))
            equalizing = equalizing or d["mode"] == 6
        elif d["kind"] == "charge_controller":
            for e in d["faults"]:
                out.append(_a(f"{key}:fault:{e}", "critical", f"{name}: {e}", "Charge controller fault."))
            equalizing = equalizing or d["mode"] == 4

    vb, cells = snap.get("battery_v"), bat["cells_in_series"]
    if vb:
        hi_cell = bat["max_cell_v_equalize"] if (equalizing and chem in cfgmod.EQUALIZABLE) else bat["max_cell_v"]
        lo, hi = cells * bat["min_cell_v"], cells * hi_cell
        if vb > hi:
            out.append(_a("overvoltage", "critical", "Battery over-voltage",
                          f"{vb:.1f} V is above the {hi:.1f} V limit ({hi_cell:.2f} V per cell x {cells})."))
        elif vb > 0.99 * hi:
            out.append(_a("nearovervoltage", "warning", "Battery voltage near its maximum",
                          f"{vb:.1f} V; limit {hi:.1f} V."))
        if vb < lo:
            out.append(_a("undervoltage", "critical", "Battery under-voltage",
                          f"{vb:.1f} V is below the {lo:.1f} V limit ({bat['min_cell_v']:.2f} V per cell x {cells})."))
        elif vb < 1.03 * lo:
            out.append(_a("nearundervoltage", "warning", "Battery voltage near its minimum",
                          f"{vb:.1f} V; limit {lo:.1f} V."))
    if equalizing and chem not in cfgmod.EQUALIZABLE:
        out.append(_a("equalize", "critical", "Equalizing a battery that must not be equalized",
                      f"A {chem} is never equalized (EnergySystems.kif: only an EqualizableBattery is). "
                      "Check the charge profile."))
    soc = snap.get("soc")
    if soc is not None:
        if soc < al["soc_critical"]:
            out.append(_a("soc", "critical", "Battery nearly empty", f"State of charge {soc}%."))
        elif soc < al["soc_warning"]:
            out.append(_a("soc", "warning", "Battery low", f"State of charge {soc}%."))
    temp, amps = snap.get("battery_temp_c"), snap.get("battery_a") or 0.0
    if temp is not None:
        if chem.startswith("Lithium") or bat.get("charge_temp_c"):
            lo_t, hi_t = bat.get("charge_temp_c") or cfgmod.LITHIUM_CHARGE_TEMP_C
            if amps > 0.5 and temp < lo_t:
                out.append(_a("coldcharge", "critical", "Charging a cold lithium battery",
                              f"{temp} °C while charging at {amps:.1f} A; typical minimum {lo_t:.0f} °C."))
            elif amps > 0.5 and temp > hi_t:
                out.append(_a("hotcharge", "serious", "Charging a hot lithium battery",
                              f"{temp} °C while charging; typical maximum {hi_t:.0f} °C."))
        if temp > 50:
            out.append(_a("hot", "warning", "Battery hot", f"{temp} °C."))

    for key, sign, what in (("max_charge_a", 1, "charge"), ("max_discharge_a", -1, "discharge")):
        lim = bat.get(key)
        if lim and amps * sign > lim:
            out.append(_a(f"bms{what}", "serious", f"Battery {what} current above the BMS limit",
                          f"{abs(amps):.0f} A against the {lim:.0f} A {what} limit of the battery's BMS, which may "
                          "disconnect the battery."))
        elif lim and amps * sign > 0.9 * lim:
            out.append(_a(f"bms{what}", "warning", f"Battery {what} current near the BMS limit",
                          f"{abs(amps):.0f} A; limit {lim:.0f} A."))

    # The inverters' own battery cut-outs (from the site description).
    for inv in eq.get("inverters") or []:
        lo, hi = inv.get("low_cutout_v"), inv.get("high_cutout_v")
        if vb and lo:
            if vb <= lo:
                out.append(_a(f"{inv['id']}:lowcut", "serious", f"{inv['id']} at its low-battery cut-out",
                              f"The battery is at {vb:.1f} V; {inv['id']} stops inverting at {lo:g} V "
                              f"(and restarts at {inv.get('low_cutin_v', lo):g} V)."))
            elif vb < lo + 1.0:
                out.append(_a(f"{inv['id']}:lowcut", "warning", f"Battery near {inv['id']}'s low-battery cut-out",
                              f"{vb:.1f} V; {inv['id']} stops inverting at {lo:g} V."))
        if vb and hi and vb > hi - 0.5:
            hin = inv.get("high_cutin_v")
            restart = f" and restarts once the battery falls to {hin:g} V" if hin else ""
            out.append(_a(f"{inv['id']}:highcut", "serious" if vb >= hi else "warning",
                          f"Battery {'at' if vb >= hi else 'near'} {inv['id']}'s high-battery cut-out",
                          f"{vb:.1f} V; {inv['id']} stops inverting at {hi:g} V{restart}."))

    cut = charge_cutoffs(recent or [], cfg)
    if cut:
        out.append(_cutoff_alert(cut))

    rated_inv = sum(float(i.get("rated_w") or 0) for i in eq.get("inverters") or [])
    load = snap.get("load_w")
    if rated_inv and load and load > rated_inv:
        out.append(_a("overload", "warning", "Load above inverter rating",
                      f"{load:.0f} W against {rated_inv:.0f} W rated."))
    pv_rated = cfgmod.pv_rated_w(cfg)
    if pv_rated and (snap.get("pv_w") or 0) > 1.1 * pv_rated:
        out.append(_a("pvhigh", "warning", "Solar input above the array's rating",
                      f"{snap['pv_w']:.0f} W from a {pv_rated:.0f} W array: check the equipment list."))
    if snap.get("ac_source") == "generator" and (snap.get("ac_input_w") or 0) > 50:
        out.append(_a("genrun", "info", "Generator running", f"{snap['ac_input_w']:.0f} W from the generator."))

    if analysis:
        for note in analysis.get("notes", []):
            if "implausible" in note:
                out.append(_a("dcfit", "warning", "Battery monitor shunt looks misconfigured", note))
        un = analysis.get("unexplained")
        if un and un["minutes"] >= al["unexplained_min"] and un["w"] >= al["unexplained_w"]:
            out.append(_a("unexplained", "info", "Unrecognized load",
                          f"About {un['w']:.0f} W for {un['minutes']:.0f} min is not explained by the "
                          "listed devices. Is something missing from the equipment list?"))
    out.sort(key=lambda a: SEVERITY_ORDER[a["severity"]])
    return out


def _name(cfg: Dict, d: Dict) -> str:
    eq = cfg["equipment"]
    group = {"inverter": "inverters", "charge_controller": "charge_controllers"}.get(d["kind"])
    for item in eq.get(group, []) or []:
        if item.get("port") == d["port"]:
            return item["id"]
    return f"{d['kind'].replace('_', ' ')} on port {d['port']}"


class AlertLog:
    """Tracks when each alert started and cleared (data-clock times)."""

    def __init__(self, keep: int = 200):
        self.active: Dict[str, Dict] = {}
        self.history: List[Dict] = []
        self.keep = keep

    def update(self, alerts: List[Dict], t: Optional[float]) -> List[Dict]:
        t = t if t is not None else time.time()
        seen = set()
        for a in alerts:
            seen.add(a["id"])
            if a["id"] in self.active:
                self.active[a["id"]].update(a)
            else:
                self.active[a["id"]] = dict(a, since=t)
        for key in list(self.active):
            if key not in seen:
                done = self.active.pop(key)
                done["cleared"] = t
                self.history.insert(0, done)
        del self.history[self.keep:]
        return sorted(self.active.values(), key=lambda a: (SEVERITY_ORDER[a["severity"]], -a["since"]))
