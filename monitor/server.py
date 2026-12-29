"""HTTP server: the dashboard's static files and its JSON API (standard library only)."""

from __future__ import annotations

import json
import math
import mimetypes
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from loadid import profiles as lprofiles

from . import alerts as alertmod
from . import config as cfgmod
from . import sitecheck, sitekif
from .analysis import Analyzer
from .store import Store

STATIC = Path(__file__).resolve().parent / "static"


def _clean(x):
    if isinstance(x, float):
        return None if math.isnan(x) or math.isinf(x) else round(x, 3)
    if isinstance(x, dict):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    return x


def load_site(cfg_path: Path, kif_path: Optional[Path]) -> Tuple[Dict, Optional[sitekif.SiteDescription], List[Dict]]:
    """The configuration, with the SUO-KIF site description (if any) in place of
    the JSON equipment list; the description; and where the two disagree."""
    raw = json.loads(Path(cfg_path).read_text())
    if kif_path is None and raw.get("site_kif"):
        kif_path = Path(cfg_path).parent / raw["site_kif"]
    if kif_path is None:
        return cfgmod.normalize(raw), None, []
    sd = sitekif.read_site(Path(kif_path).read_text())
    merged, notes = sitekif.apply(raw, sd)
    return cfgmod.normalize(merged), sd, notes


def energy_today(store: Store) -> Dict:
    """kWh since midnight (MATE3 clock) for solar, loads, battery in/out and the AC source."""
    with store.lock:
        rows = list(store.summaries)
    if not rows:
        return {}
    t_end = rows[-1]["t"]
    day0 = t_end - (t_end % 86400)
    out = {"solar_kwh": 0.0, "load_kwh": 0.0, "battery_in_kwh": 0.0, "battery_out_kwh": 0.0,
           "generator_kwh": 0.0, "grid_kwh": 0.0, "since": day0}
    prev = None
    for r in rows:
        if r["t"] < day0:
            continue
        if prev is not None:
            dt = min(r["t"] - prev["t"], 60.0) / 3600.0 / 1000.0
            out["solar_kwh"] += (prev.get("solar_w") or 0) * dt
            out["load_kwh"] += (prev.get("load_w") or 0) * dt
            b = prev.get("battery_w") or 0
            out["battery_in_kwh" if b > 0 else "battery_out_kwh"] += abs(b) * dt
            out["generator_kwh"] += (prev.get("generator_w") or 0) * dt
            out["grid_kwh"] += (prev.get("grid_w") or 0) * dt
        prev = r
    return out


class App:
    def __init__(self, cfg: Dict, cfg_path: Path, store: Store, analyzer: Analyzer, source,
                 site: Optional[sitekif.SiteDescription] = None, site_notes: Optional[List[Dict]] = None,
                 kif_path: Optional[Path] = None, history=None, codelog=None):
        self.cfg, self.cfg_path, self.store, self.analyzer, self.source = cfg, cfg_path, store, analyzer, source
        self.site, self.site_notes, self.kif_path = site, site_notes or [], kif_path
        self.history = history
        self.codelog = codelog
        self.log = alertmod.AlertLog()
        self.profile_list = sorted(lprofiles.load_profiles().values(), key=lambda p: p.sumo_class)
        self._checked = (0.0, [])
        self._energy = (0.0, {})

    def conflicts(self) -> List[Dict]:
        """Description-versus-stream conflicts, recomputed at most every 10 s."""
        t, c = self._checked
        if time.time() - t > 10:
            try:
                c = sitecheck.check(self.cfg, self.store, self.site)
            except Exception as exc:  # a check must never take the dashboard down
                c = [{"id": "conflict:error", "kind": "conflict", "severity": "warning",
                      "title": "Configuration check failed", "detail": repr(exc), "observed": "", "statements": []}]
            self._checked = (time.time(), c)
        return c

    def codes(self, days: float) -> Dict:
        """The error and warning code events of the last ``days`` days (0: all),
        with each device's name from the equipment list."""
        if self.codelog is None:
            return {"events": [], "error": "no code log"}
        now = self.store.now() or time.time()
        events = self.codelog.query(now - days * 86400 if days > 0 else 0.0)
        names = {}
        for group, kind in (("inverters", "inverter"), ("charge_controllers", "charge_controller")):
            for item in self.cfg["equipment"].get(group) or []:
                if item.get("port") is not None:
                    names[f"{kind}:{item['port']}"] = item["id"]
        for e in events:
            kind, port = e["device"].split(":")
            e["device_name"] = names.get(e["device"], f"{kind.replace('_', ' ')} on port {port}")
        return {"now": now, "days": days, "events": events,
                "active": sum(1 for e in events if e["end"] is None)}

    def energy(self) -> Dict:
        """Today's energy.  From the saved history when there is one, so it
        survives a restart of the monitor (the live store starts empty), else
        from the samples held in memory."""
        t, e = self._energy
        if time.time() - t > 30:
            e = None
            now = self.store.now()
            if self.history is not None and now is not None:
                try:
                    tot = self.history.query("day", now)
                    tt = tot["totals"]
                    if tot["span"]["buckets"]:
                        e = {"solar_kwh": tt["solar_kwh"], "load_kwh": tt["load_kwh"],
                             "battery_in_kwh": tt["bat_in_kwh"], "battery_out_kwh": tt["bat_out_kwh"],
                             "generator_kwh": tt["generator_kwh"], "grid_kwh": tt["grid_kwh"],
                             "since": tot["t0"], "from": "history"}
                except Exception:          # fall back to the live samples
                    e = None
            if e is None:
                e = energy_today(self.store)
            self._energy = (time.time(), e)
        return e

    def site_report(self) -> Dict:
        sd = self.site
        return {"source": "kif" if sd else "json",
                "kif_path": str(self.kif_path) if self.kif_path else None,
                "statements": sd.statements if sd else None,
                "issues": (sd.issues if sd else []) + self.site_notes,
                "unused": sd.unused if sd else [],
                "labels": sd.labels if sd else {}, "classes": sd.classes if sd else {}}

    def save_site_kif(self, text: str, apply_with_errors: bool = False, dry_run: bool = False) -> Dict:
        sd = sitekif.read_site(text)
        errors = [i for i in sd.issues if i["severity"] == "error"]
        out = {"ok": not errors or apply_with_errors, "issues": sd.issues, "unused": sd.unused,
               "statements": sd.statements, "equipment": sd.equipment, "loads": len(sd.loads),
               "applied": False}
        if dry_run:
            return out
        if not out["ok"]:
            out["error"] = f"{len(errors)} statement(s) have errors; nothing was applied"
            return out
        raw = json.loads(self.cfg_path.read_text()) if self.cfg_path.exists() else {}
        merged, notes = sitekif.apply(raw, sd)
        cfg = cfgmod.normalize(merged)
        lprofiles.inventory_from_dict(cfgmod.inventory_dict(cfg), lprofiles.load_profiles())
        if self.kif_path is None:
            self.kif_path = self.cfg_path.parent / "site.kif"
        self.kif_path.write_text(text)
        self.site, self.site_notes = sd, notes
        self._apply(cfg)
        out["applied"] = True
        return out

    def _apply(self, cfg: Dict) -> None:
        self.cfg = cfg
        self.store.set_config(cfg)
        self.analyzer.set_config(cfg)
        self._checked = (0.0, [])

    def state(self) -> Dict:
        snap = self.store.snapshot()
        info = {"seconds_since_data": time.time() - self.store.last_wall if self.store.last_wall else 1e9,
                "records": self.store.records, "bad_checksums": self.store.bad_checksums}
        ana = self.analyzer.latest()
        conflicts = self.conflicts()
        recent = self.store.recent(alertmod.CUTOFF_WINDOW_S)
        active = self.log.update(alertmod.evaluate(snap, self.cfg, info, ana, recent) + conflicts,
                                 self.store.now())
        snap = dict(snap or {})
        devices = snap.pop("devices", {})
        return {"site": self.cfg["site"], "now": self.store.now(), "snapshot": snap, "devices": devices,
                "source": {"name": self.source.name, "status": self.source.status,
                           "simulated": hasattr(self.source, "control_state"), **info},
                "analysis": ana, "analysis_error": self.analyzer.error,
                "alerts": active, "alert_history": self.log.history[:50],
                "equipment": self.cfg["equipment"], "loads": self.cfg["loads"],
                "conflicts": conflicts, "site_description": self.site_report(), "energy_today": self.energy(),
                "ports": sitecheck.resolved_ports(self.cfg, self.store),
                "classes": self.site.classes if self.site else {},
                "limits": {"pv_rated_w": cfgmod.pv_rated_w(self.cfg),
                           "battery_kwh": float(self.cfg["equipment"]["battery"].get("capacity_ah", 0))
                           * float(self.cfg["equipment"]["battery"].get("nominal_v", 0)) / 1000,
                           "soc_warning": self.cfg["alerts"]["soc_warning"],
                           "soc_critical": self.cfg["alerts"]["soc_critical"]}}

    def sim_control(self, body: Dict) -> Dict:
        """Apply one control-panel action to the demo, and return its new state."""
        src = self.source
        if not hasattr(src, "control_state"):
            raise ValueError("the simulator control panel works only with --demo")
        action = body.get("action")
        if action == "faults":
            src.engine.configure(body.get("faults_per_day"), body.get("likelihood"))
        elif action == "loads":
            src.set_loads(body.get("usage"), body.get("disabled"), bool(body.get("reshuffle")))
        elif action == "inject":
            cause = body.get("cause")
            src.inject(str(body.get("fault")), None if cause is None else int(cause))
        elif action == "clear":
            src.engine.clear(body.get("fault"), src.t, bool(body.get("repair")))
        else:
            raise ValueError(f"unknown action {action!r}")
        return src.control_state()

    def profiles(self):
        return [{"sumo_class": p.sumo_class, "profile": p.profile,
                 "states": [{"name": s.name, "w": [s.lo, s.hi]} for s in p.states]}
                for p in self.profile_list]

    def save_config(self, new: Dict) -> Dict:
        merged = sitekif.apply(new, self.site)[0] if self.site else new
        cfg = cfgmod.normalize(merged)
        lprofiles.inventory_from_dict(cfgmod.inventory_dict(cfg), lprofiles.load_profiles())  # validates loads
        cfgmod.save(new, self.cfg_path)
        self._apply(cfg)
        return cfg


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(_clean(obj)).encode(), "application/json")

        def do_GET(self):
            url = urlparse(self.path)
            q = parse_qs(url.query)
            if url.path == "/api/state":
                return self._json(app.state())
            if url.path == "/api/sim":
                if not hasattr(app.source, "control_state"):
                    return self._json({"error": "not a simulated system"}, 404)
                return self._json(app.source.control_state())
            if url.path == "/api/history":
                minutes = float(q.get("minutes", ["240"])[0])
                return self._json(app.store.history(minutes))
            if url.path == "/api/config":
                return self._json(json.loads(app.cfg_path.read_text()) if app.cfg_path.exists() else app.cfg)
            if url.path == "/api/options":
                return self._json({"profiles": app.profiles(), "chemistries": cfgmod.CHEMISTRIES,
                                   "inverter_models": cfgmod.INVERTER_MODELS,
                                   "controller_models": cfgmod.CONTROLLER_MODELS,
                                   "shunt_roles": cfgmod.SHUNT_ROLES})
            if url.path == "/api/codes":
                return self._json(app.codes(float(q.get("days", ["30"])[0])))
            if url.path == "/api/energy":
                if app.history is None:
                    return self._json({"error": "no history file"}, 404)
                period = q.get("period", ["day"])[0]
                end = float(q["end"][0]) if q.get("end") else None
                try:
                    return self._json(app.history.query(period, end))
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
            if url.path == "/api/site-kif":
                text = app.kif_path.read_text() if app.kif_path and app.kif_path.exists() else ""
                return self._json({"path": str(app.kif_path) if app.kif_path else None, "text": text,
                                   "report": app.site_report()})
            if url.path == "/api/observed.kif":
                body = sitecheck.observed_kif(app.cfg, app.store).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="observed.kif"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            if url.path == "/api/kif":
                body = (app.analyzer.kif or ";; no estimates yet\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="device_estimates.kif"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            name = "index.html" if url.path in ("/", "/index.html") else url.path.lstrip("/")
            path = (STATIC / name).resolve()
            if STATIC in path.parents and path.is_file():
                ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
                return self._send(200, path.read_bytes(), ctype)
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            path = urlparse(self.path).path
            if path not in ("/api/config", "/api/site-kif", "/api/sim"):
                return self._send(404, b"not found", "text/plain")
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if path == "/api/sim":
                    return self._json(app.sim_control(body))
                if path == "/api/site-kif":
                    out = app.save_site_kif(body.get("text", ""), bool(body.get("apply_with_errors")),
                                            bool(body.get("dry_run")))
                    # A check that finds problems has still worked; only a refused save is an error.
                    return self._json(out, 200 if out["ok"] or body.get("dry_run") else 400)
                app.save_config(body)
                self._json({"ok": True})
            except (ValueError, KeyError, TypeError, cfgmod.ConfigError) as exc:
                self._json({"ok": False, "error": str(exc)}, 400)

    return Handler


def serve(app: App, host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(app))
