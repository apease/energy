"""Check a site description against what the MATE3 data stream reports.

Each check compares a statement about the site (from the SUO-KIF description,
or the JSON equipment list when there is none) with something the stream
shows directly.  A disagreement is a *conflict*: it names the statements
involved (with their line numbers), what was observed, and what to look at.
The checks follow the axioms of kif/EnergySystems.kif section 11 (what the
MATE3 reports on a HUB port is what is plugged into it; a battery reads
within 0.7 to 1.4 times its nominal voltage; a charge controller's shunt
current is never drawn from the battery), plus rating checks.

``observed_kif`` states the observations as SUO-KIF (reportsOnHubPort,
measure), so they can be loaded with the description into Sigma-rs, where a
conflict is a contradiction.
"""

from __future__ import annotations

from typing import Dict, List, Optional

MODEL_OF_RECORD = {"FX": "OutBackFXInverter", "FXR": "OutBackFXRInverter", "Radian": "OutBackRadianInverter"}
# A type-3 record comes from a FLEXmax or an MX60 alike, so it shows only an MPPT controller.
CLASS_OF_KIND = {"charge_controller": "MPPTChargeController", "battery_monitor": "OutBackFLEXnetDC"}
KIND_NAME = {"inverter": "an inverter", "charge_controller": "a charge controller",
             "battery_monitor": "a FLEXnet DC battery monitor"}
#: Seconds of data needed before a missing device counts as missing.
MIN_SPAN_S = 60.0
#: The window of recent data the checks look at.
WINDOW_S = 600.0
#: The window the rating checks (array, generator) look at.
RATING_WINDOW_S = 6 * 3600.0


def _c(key: str, title: str, detail: str, observed: str, cites: List[Dict], severity: str = "serious",
       device: Optional[str] = None) -> Dict:
    return {"id": f"conflict:{key}", "kind": "conflict", "severity": severity, "title": title,
            "detail": detail, "observed": observed, "statements": cites, "device": device}


class Citer:
    """Statements behind each configuration value: the description's, or the JSON list's."""

    def __init__(self, sd=None):
        self.sd = sd

    def __call__(self, device: str, *attrs: str) -> List[Dict]:
        out = []
        for a in attrs:
            if self.sd is not None:
                out += self.sd.cite(device, a)
            else:
                out.append({"text": f"equipment list: {device} {a.replace('_', ' ')}"})
        seen, uniq = set(), []
        for s in out:
            k = (s.get("line"), s.get("text"))
            if k not in seen:
                seen.add(k); uniq.append(s)
        return uniq


def check(cfg: Dict, store, sd=None) -> List[Dict]:
    """Conflicts between the configuration (described by sd, if given) and the stream."""
    cite = Citer(sd)
    out: List[Dict] = []
    eq = cfg["equipment"]
    with store.lock:
        latest = dict(store.latest)
        latest_t = dict(store.latest_t)
        now = store.current.t if store.current else None
        frames = [f for f in store.frames if now is not None and f.t >= now - WINDOW_S]
        summaries = [s for s in store.summaries if now is not None and s["t"] >= now - WINDOW_S]
        # Ratings do not change, so their checks look further back (every 5th sample).
        rating_frames = [f for f in store.frames if now is not None and f.t >= now - RATING_WINDOW_S][::5]
        rating_summaries = [s for s in store.summaries if now is not None and s["t"] >= now - RATING_WINDOW_S][::5]
    if now is None:
        return out
    span = (now - frames[0].t) if frames else 0.0
    seen_ports = {}
    for (kind, port), d in latest.items():
        if now - latest_t[(kind, port)] <= WINDOW_S:
            seen_ports[port] = d

    # 1. What is on each HUB port.
    declared = {}
    for group, kind in (("inverters", "inverter"), ("charge_controllers", "charge_controller")):
        for item in eq.get(group) or []:
            if item.get("port") is not None:
                declared[item["port"]] = (item, kind)
    mon = eq.get("battery_monitor")
    if mon and mon.get("port") is not None:
        declared[mon["port"]] = (mon, "battery_monitor")
    for port, (item, kind) in declared.items():
        d = seen_ports.get(port)
        dev = item["id"]
        want = item.get("model") if kind == "inverter" else CLASS_OF_KIND[kind]
        if d is None:
            if span >= MIN_SPAN_S:
                out.append(_c(f"{dev}:missing", f"{dev} is not reporting",
                              f"The description puts {dev} on HUB port {port}, but the MATE3 has sent nothing "
                              f"from port {port} in the last {span / 60:.0f} min.  Check the port number, the "
                              "network cable, and that the MATE3's Data Stream includes it.",
                              f"no records from port {port}", cite(dev, "class", "port"), device=dev))
            continue
        if d["kind"] != kind:
            out.append(_c(f"{dev}:kind", f"HUB port {port} has a different device",
                          f"The description says {dev}, {KIND_NAME[kind]}, is on port {port}; the MATE3 "
                          f"reports {KIND_NAME[d['kind']]} there.",
                          f"(reportsOnHubPort MATE3 {port} {_record_class(d)})",
                          cite(dev, "class", "port"), device=dev))
        elif kind == "inverter" and MODEL_OF_RECORD.get(d.get("model")) != want:
            out.append(_c(f"{dev}:model", f"{dev} is a different inverter model",
                          f"The description says {dev} is an {want}; the record on port {port} is an "
                          f"{d.get('model')} record ({MODEL_OF_RECORD.get(d.get('model'))}).",
                          f"(reportsOnHubPort MATE3 {port} {MODEL_OF_RECORD.get(d.get('model'))})",
                          cite(dev, "class", "port"), device=dev))
    # A device described with no port, or on the wrong one: the remaining checks
    # read the one undescribed device of its kind, when there is exactly one.
    assigned = assign_ports(eq, seen_ports)
    stand_in = {i: p for i, p in assigned.items() if p != _declared_port(eq, i)}
    taken = {p: i for i, p in stand_in.items()}
    # A matched inverter is checked for its model like one described with its port.
    for inv in eq.get("inverters") or []:
        port = stand_in.get(inv["id"])
        d = seen_ports.get(port) if port is not None else None
        want = inv.get("model")
        if d and d["kind"] == "inverter" and MODEL_OF_RECORD.get(d.get("model")) != want:
            got = MODEL_OF_RECORD.get(d.get("model"))
            out.append(_c(f"{inv['id']}:model", f"{inv['id']} is a different inverter model",
                          f"The description says {inv['id']} is an {want}; the inverter the MATE3 reports "
                          f"(on port {port}, the only one) sends {d.get('model')} records, so it is an {got}.",
                          f"(reportsOnHubPort MATE3 {port} {got})", cite(inv["id"], "class"), device=inv["id"]))
    for port, d in sorted(seen_ports.items()):
        if port in declared:
            continue
        dev = taken.get(port)
        if dev and _declared_port(eq, dev) is None:
            out.append(_c(f"{dev}:port", f"{dev} has no HUB port in the description",
                          f"The MATE3 reports {KIND_NAME.get(d['kind'], d['kind'])} on port {port}, the only one of "
                          f"its kind, so the monitor takes it to be {dev}.  Add (hubPort {dev} {port}) to the "
                          "description to make this certain.",
                          f"(reportsOnHubPort MATE3 {port} {_record_class(d)})", cite(dev, "class"),
                          severity="info", device=dev))
            continue
        out.append(_c(f"port{port}:undeclared", f"Undescribed device on HUB port {port}",
                      f"The MATE3 reports {KIND_NAME.get(d['kind'], d['kind'])} on port {port}, which the "
                      "description does not mention.  Add it, or correct the port of the device meant.",
                      f"(reportsOnHubPort MATE3 {port} {_record_class(d)})", [], severity="warning"))
    def port_for(item: Dict) -> Optional[int]:
        return stand_in.get(item["id"], item.get("port"))
    def assumed(item: Dict) -> str:
        p = stand_in.get(item["id"])
        return f" (assuming the device on port {p} is {item['id']})" if p is not None else ""

    # 2. Battery voltage against the nominal voltage.
    bat = eq.get("battery") or {}
    nominal = bat.get("nominal_v")
    vs = [s["battery_v"] for s in summaries if s.get("battery_v")]
    if nominal and vs:
        v = sorted(vs)[len(vs) // 2]
        if not 0.7 * nominal < v < 1.4 * nominal:
            guess = min((12, 24, 48), key=lambda n: abs(v / n - 1.1))
            out.append(_c("battery:nominal", f"The battery is not a {nominal:g} V bank",
                          f"The battery reads {v:.1f} V, outside {0.7 * nominal:.1f}–{1.4 * nominal:.1f} V for a "
                          f"{nominal:g} V bank; it looks like a {guess} V system.  Correct the nominal voltage "
                          "(and cells in series), or the battery voltage limits will be wrong.",
                          f"(measure {bat.get('id', 'Battery')} (MeasureFn {v:.1f} Volt))",
                          cite(bat.get("id", ""), "nominal_v", "cells_in_series"), device=bat.get("id")))
        cells = bat.get("cells_in_series")
        if cells and nominal and 0.7 * nominal < v < 1.4 * nominal:
            per = v / cells
            lo, hi = bat.get("min_cell_v"), bat.get("max_cell_v_equalize") or bat.get("max_cell_v")
            if lo and hi and not (0.9 * lo <= per <= 1.05 * hi):
                out.append(_c("battery:cells", "Battery voltage does not fit its cells",
                              f"{v:.1f} V over {cells} cells is {per:.2f} V per cell, outside {lo:.2f}–{hi:.2f} V "
                              f"for {bat.get('chemistry')}.  Check the chemistry and the number of cells.",
                              f"(measure {bat.get('id')} (MeasureFn {v:.1f} Volt))",
                              cite(bat.get("id", ""), "class", "cells_in_series"), device=bat.get("id")))

    # 3. Solar: array ratings and the controllers' maximum input voltage.
    arrays_of: Dict[str, List[Dict]] = {}
    for a in eq.get("pv_arrays") or []:
        arrays_of.setdefault(a.get("controller"), []).append(a)
    for cc in eq.get("charge_controllers") or []:
        recs = [f.dec.get(("charge_controller", port_for(cc))) for f in rating_frames]
        recs = [r for r in recs if r]
        if not recs:
            continue
        rated = sum(float(a.get("panels") or 0) * float(a.get("panel_w") or 0) for a in arrays_of.get(cc["id"], []))
        pv = sorted(r["pv_a"] * r["pv_v"] for r in recs)
        top = pv[int(0.95 * (len(pv) - 1))]
        if rated and top > 1.15 * rated:
            ids = [a["id"] for a in arrays_of.get(cc["id"], [])]
            out.append(_c(f"{cc['id']}:pvrated", f"More solar power than {', '.join(ids)} is rated for",
                          f"In the last {RATING_WINDOW_S / 3600:.0f} h {cc['id']} has taken {top:.0f} W from the array, but the description rates "
                          f"{' + '.join(ids)} at {rated:.0f} W{assumed(cc)}.  Panels rarely exceed their rating; "
                          "the panel count or wattage is probably too low, or another array feeds this controller.",
                          f"PV input {top:.0f} W on port {port_for(cc)}",
                          sum((cite(i, "panels", "panel_w", "controller") for i in ids), []), device=cc["id"]))
        vmax = max(r["pv_v"] for r in recs)
        if cc.get("max_pv_v") and vmax > cc["max_pv_v"]:
            out.append(_c(f"{cc['id']}:pvv", f"Array voltage above {cc['id']}'s maximum",
                          f"{cc['id']} reports {vmax:.0f} V from the array{assumed(cc)}, above the {cc['max_pv_v']:.0f} V "
                          "the description gives.  Either the limit is wrong or the array is wired with too many "
                          "panels in series, which can damage the controller.",
                          f"PV input {vmax:.0f} V", cite(cc["id"], "max_pv_v"), device=cc["id"]))

    # 4. Inverters: rating, and the AC source.
    for inv in eq.get("inverters") or []:
        recs = [f.dec.get(("inverter", port_for(inv))) for f in frames]
        recs = [r for r in recs if r]
        if not recs:
            continue
        if inv.get("rated_w"):
            out_w = sorted(sum(max(0.0, l["inv_a"] + l["buy_a"] - l["chg_a"]) * l["ac_out_v"] for l in r["legs"])
                           for r in recs)
            med = out_w[len(out_w) // 2]
            if med > 1.25 * inv["rated_w"]:
                out.append(_c(f"{inv['id']}:rated", f"{inv['id']} carries more than its rating",
                              f"Over the last {span / 60:.0f} min {inv['id']}{assumed(inv)} has supplied {med:.0f} W (median), "
                              f"well above the {inv['rated_w']:.0f} W in the description.  Check the rating, or "
                              "whether more than one inverter shares this port's load.",
                              f"AC output {med:.0f} W", cite(inv["id"], "rated_w"), device=inv["id"]))
        radian_src = {r.get("input") for r in recs if r.get("input")}
        live = [r for r in recs if any(l["ac_in_v"] > 80 for l in r["legs"])]
        if inv.get("ac_input_declared") is False and live and len(live) > 0.2 * len(recs):
            out.append(_c(f"{inv['id']}:acsource", f"{inv['id']} has a live AC input that is not described",
                          f"The AC input of {inv['id']} reads {live[-1]['legs'][0]['ac_in_v']:.0f} V, but the "
                          "description gives it no AC source.  Add (acInputSource "
                          f"{inv['id']} ...) naming the generator or the grid.",
                          f"AC input {live[-1]['legs'][0]['ac_in_v']:.0f} V", cite(inv["id"], "class"),
                          severity="warning", device=inv["id"]))
        elif inv.get("ac_input_declared") and len(radian_src) == 1:
            seen_src = radian_src.pop()
            if seen_src != inv.get("ac_input") and live:
                out.append(_c(f"{inv['id']}:acsource", f"{inv['id']}'s AC source is the {seen_src}",
                              f"The Radian reports its {seen_src} input in use; the description says its AC "
                              f"source is the {inv.get('ac_input')}.",
                              f"Radian input: {seen_src}", cite(inv["id"], "ac_input"), device=inv["id"]))
    gen = eq.get("generator") or {}
    gw = [s.get("generator_w") or 0 for s in rating_summaries]
    if gen.get("rated_w") and gw:
        top = sorted(gw)[int(0.95 * (len(gw) - 1))]
        if top > 1.2 * gen["rated_w"]:
            out.append(_c("generator:rated", f"{gen['id']} supplies more than its rating",
                          f"The inverters have drawn {top:.0f} W from the AC input, above the {gen['rated_w']:.0f} W "
                          f"the description gives {gen['id']}.  Is the AC source the grid, or is the rating wrong?",
                          f"AC input {top:.0f} W", cite(gen["id"], "rated_w"), device=gen["id"]))

    # 5. Equalizing a battery the description says must not be equalized.
    from . import config as cfgmod  # noqa: E402 (avoid a cycle at import time)
    eqz = any((r["kind"] == "charge_controller" and r["mode"] == 4) or (r["kind"] == "inverter" and r["mode"] == 6)
              for r in seen_ports.values())
    if eqz and bat.get("chemistry") not in cfgmod.EQUALIZABLE:
        out.append(_c("battery:equalize", f"Equalizing a battery described as {bat.get('chemistry')}",
                      "A device reports an equalize charge, which only an EqualizableBattery (flooded lead-acid) "
                      "receives.  Either the chemistry in the description is wrong, or the charger is set up for "
                      "the wrong battery.", "charge stage: equalize",
                      cite(bat.get("id", ""), "class"), device=bat.get("id")))

    # 6. Shunts of the FLEXnet DC.
    if mon:
        recs = [f.dec.get(("battery_monitor", mon.get("port"))) for f in frames]
        recs = [r for r in recs if r]
        roles = mon.get("shunts") or {}
        if recs:
            last = recs[-1]
            for ch in "ABC":
                role = roles.get(ch, "none")
                enabled = last["enabled"].get(ch, True)
                amps = [r["shunts"].get(ch, 0.0) for r in recs]
                if role != "none" and not enabled:
                    out.append(_c(f"{mon['id']}:{ch}:disabled", f"Shunt {ch} is turned off in the FLEXnet DC",
                                  f"The description says shunt {ch} measures the {role.replace('_', ' ')}, but the "
                                  "FLEXnet DC reports the channel disabled, so it measures nothing.",
                                  f"shunt {ch} disabled", cite(mon["id"], f"shunt_{ch}"), device=mon["id"]))
                    continue
                if role == "none" and enabled and max(abs(a) for a in amps) > 2:
                    out.append(_c(f"{mon['id']}:{ch}:undescribed", f"Shunt {ch} carries current but measures nothing described",
                                  f"Shunt {ch} reads up to {max(abs(a) for a in amps):.1f} A; the description says "
                                  "nothing about what it measures.",
                                  f"shunt {ch} {amps[-1]:+.1f} A", [], severity="warning", device=mon["id"]))
                if role == "charge_controller":
                    neg = [a for a in amps if a < -1.0]
                    if len(neg) > 0.2 * len(amps):
                        out.append(_c(f"{mon['id']}:{ch}:ccsign", f"Shunt {ch} does not look like a charge controller",
                                      f"Shunt {ch} reads current drawn from the battery ({min(neg):.1f} A), which a "
                                      "charge controller never draws.  It may measure the inverter or a load, or be "
                                      "wired the wrong way round.", f"shunt {ch} {min(neg):.1f} A",
                                      cite(mon["id"], f"shunt_{ch}"), device=mon["id"]))
                    pairs = [(r["shunts"].get(ch, 0.0), sum(f.dec[k]["output_a"] for k in f.dec
                                                            if k[0] == "charge_controller"))
                             for f, r in zip(frames, [f.dec.get(("battery_monitor", mon.get("port"))) for f in frames])
                             if r]
                    big = [(s, c) for s, c in pairs if c > 5]
                    if len(big) >= 10:
                        off = sorted(abs(s - c) / c for s, c in big)[len(big) // 2]
                        if off > 0.3:
                            out.append(_c(f"{mon['id']}:{ch}:ccmatch", f"Shunt {ch} disagrees with the charge controllers",
                                          f"The controllers report {big[-1][1]:.1f} A out; shunt {ch} reads "
                                          f"{big[-1][0]:.1f} A (median difference {off * 100:.0f}%).  The shunt may "
                                          "measure something else.", f"shunt {ch} {big[-1][0]:+.1f} A",
                                          cite(mon["id"], f"shunt_{ch}"), severity="warning", device=mon["id"]))
                if role == "inverter":
                    inv_recs = [(r["shunts"].get(ch, 0.0), f) for f, r in
                                zip(frames, [f.dec.get(("battery_monitor", mon.get("port"))) for f in frames]) if r]
                    inverting = [a for a, f in inv_recs if any(
                        d["kind"] == "inverter" and sum(l["inv_a"] for l in d["legs"]) >= 2
                        and sum(l["chg_a"] for l in d["legs"]) == 0 for k, d in f.dec.items())]
                    pos = [a for a in inverting if a > 1.0]
                    if len(inverting) >= 10 and len(pos) > 0.5 * len(inverting):
                        out.append(_c(f"{mon['id']}:{ch}:invsign", f"Shunt {ch} does not look like the inverter",
                                      f"While inverting, shunt {ch} reads current into the battery ({max(pos):+.1f} A); "
                                      "an inverter draws from it.  The shunt may measure a charger, or be wired the "
                                      "wrong way round.", f"shunt {ch} {max(pos):+.1f} A",
                                      cite(mon["id"], f"shunt_{ch}"), device=mon["id"]))
                if role == "battery":
                    c = battery_shunt_conflict(frames, mon, ch, cite)
                    if c:
                        out.append(c)
    return out


def battery_shunt_conflict(frames, mon: Dict, ch: str, cite) -> Optional[Dict]:
    """Does a shunt described as on the battery cable read like one?

    On the battery cable the shunt carries the charge controllers' output minus
    what the inverter draws (plus what its charger puts in).  The inverter's DC
    current is estimated from its AC output (90% efficient, 25 W idle), or its
    charger current.  Over the samples where the controllers and the inverter
    both carry a few amps, the shunt is compared with three readings it could
    be giving: the battery's (controllers minus inverter), the controllers'
    alone, and the inverter's alone; and with the battery's the wrong way round.
    A conflict is reported when another reading fits clearly better."""
    rows = []
    for f in frames:
        r = f.dec.get(("battery_monitor", mon.get("port")))
        if not r or not r["battery_v"]:
            continue
        vb = r["battery_v"]
        cc_a = sum(d["output_a"] for k, d in f.dec.items() if k[0] == "charge_controller")
        inv_a, known = 0.0, True
        for k, d in f.dec.items():
            if k[0] != "inverter":
                continue
            out_w = sum(l["inv_a"] * l["ac_out_v"] for l in d["legs"])
            chg_w = sum(l["chg_a"] * l["ac_in_v"] for l in d["legs"])
            buy = sum(l["buy_a"] for l in d["legs"])
            if chg_w > 0:
                inv_a -= 0.9 * chg_w / vb
            elif buy == 0:
                inv_a += (out_w / 0.9 + 25.0) / vb if out_w > 0 else 25.0 / vb
            else:
                known = False                # passing AC through: its DC draw is not known
        if known and abs(cc_a) >= 3 and abs(inv_a) >= 1.5:
            rows.append((r["shunts"].get(ch, 0.0), cc_a, inv_a))
    if len(rows) < 30:
        return None
    med = lambda xs: sorted(xs)[len(xs) // 2]
    fits = {
        "battery": med([abs(s - (cc - inv)) for s, cc, inv in rows]),
        "charge controllers": med([abs(s - cc) for s, cc, inv in rows]),
        "inverter": med([abs(s + inv) for s, cc, inv in rows]),
        "battery, wired the wrong way round": med([abs(s + (cc - inv)) for s, cc, inv in rows]),
    }
    best = min(fits, key=fits.get)
    if best == "battery" or fits["battery"] < 2.0 or fits[best] > 0.5 * fits["battery"]:
        return None
    s, cc, inv = rows[-1]
    return _c(f"{mon['id']}:{ch}:batteryfit", f"Shunt {ch} reads like the {best}, not the battery",
              f"The description puts shunt {ch} on the battery cable, where it would carry the charge controllers' "
              f"output less the inverter's draw (lately {cc:.1f} A − {inv:.1f} A = {cc - inv:+.1f} A).  Over "
              f"{len(rows)} samples its readings match the {best} within {fits[best]:.1f} A (median), but the "
              f"battery only within {fits['battery']:.1f} A.  Check which cable passes through shunt {ch}.",
              f"shunt {ch} {s:+.1f} A", cite(mon["id"], f"shunt_{ch}"), severity="warning", device=mon["id"])


def _declared_port(eq: Dict, dev: str) -> Optional[int]:
    for group in ("inverters", "charge_controllers"):
        for item in eq.get(group) or []:
            if item["id"] == dev:
                return item.get("port")
    mon = eq.get("battery_monitor")
    if mon and mon["id"] == dev:
        return mon.get("port")
    return None


def assign_ports(eq: Dict, seen_ports: Dict[int, Dict]) -> Dict[str, int]:
    """The HUB port whose records belong to each described device: its own port
    when the right kind of device reports there; otherwise, when exactly one
    described device of a kind is unmatched and exactly one device of that kind
    reports on a port no description claims, that port."""
    out: Dict[str, int] = {}
    groups = [("inverter", eq.get("inverters") or []), ("charge_controller", eq.get("charge_controllers") or []),
              ("battery_monitor", [eq["battery_monitor"]] if eq.get("battery_monitor") else [])]
    claimed = {i.get("port") for _, items in groups for i in items if i.get("port") is not None}
    for kind, items in groups:
        unmatched = []
        for i in items:
            p = i.get("port")
            if p is not None and seen_ports.get(p, {}).get("kind") == kind:
                out[i["id"]] = p
            else:
                unmatched.append(i)
        free = [p for p, d in seen_ports.items() if d["kind"] == kind and p not in claimed]
        if len(unmatched) == 1 and len(free) == 1:
            out[unmatched[0]["id"]] = free[0]
    return out


def resolved_ports(cfg: Dict, store) -> Dict[str, int]:
    """assign_ports over the devices that have reported in the last WINDOW_S seconds."""
    with store.lock:
        now = store.current.t if store.current else None
        seen = {port: d for (kind, port), d in store.latest.items()
                if now is not None and now - store.latest_t[(kind, port)] <= WINDOW_S}
    return assign_ports(cfg["equipment"], seen)


def _record_class(d: Dict) -> str:
    if d["kind"] == "inverter":
        return MODEL_OF_RECORD.get(d.get("model"), "InverterCharger")
    return CLASS_OF_KIND.get(d["kind"], "ElectricDevice")


def observed_kif(cfg: Dict, store, controller: str = "MATE3") -> str:
    """The latest observations as SUO-KIF, for loading with the site description."""
    lines = [";; Observations from the MATE3 data stream, written by the monitor.",
             f"(instance {controller} OutBackMATE3)"]
    site = cfg.get("site")
    if site:
        lines.append(f"(systemPart {controller} {site})")
    with store.lock:
        latest = dict(store.latest)
    for (kind, port), d in sorted(latest.items(), key=lambda x: x[0][1]):
        lines.append(f"(reportsOnHubPort {controller} {port} {_record_class(d)})")
    snap = store.snapshot()
    bat = (cfg["equipment"].get("battery") or {}).get("id")
    if snap and snap.get("battery_v") and bat:
        lines.append(f"(measure {bat} (MeasureFn {snap['battery_v']:.1f} Volt))")
    return "\n".join(lines) + "\n"
