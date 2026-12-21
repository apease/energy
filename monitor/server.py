"""HTTP server: the dashboard's static files and its JSON API (standard library only)."""

from __future__ import annotations

import json
import math
import mimetypes
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict
from urllib.parse import parse_qs, urlparse

from loadid import profiles as lprofiles

from . import alerts as alertmod
from . import config as cfgmod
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


class App:
    def __init__(self, cfg: Dict, cfg_path: Path, store: Store, analyzer: Analyzer, source):
        self.cfg, self.cfg_path, self.store, self.analyzer, self.source = cfg, cfg_path, store, analyzer, source
        self.log = alertmod.AlertLog()
        self.profile_list = sorted(lprofiles.load_profiles().values(), key=lambda p: p.sumo_class)

    def state(self) -> Dict:
        snap = self.store.snapshot()
        info = {"seconds_since_data": time.time() - self.store.last_wall if self.store.last_wall else 1e9,
                "records": self.store.records, "bad_checksums": self.store.bad_checksums}
        ana = self.analyzer.latest()
        active = self.log.update(alertmod.evaluate(snap, self.cfg, info, ana), self.store.now())
        snap = dict(snap or {})
        devices = snap.pop("devices", {})
        return {"site": self.cfg["site"], "now": self.store.now(), "snapshot": snap, "devices": devices,
                "source": {"name": self.source.name, "status": self.source.status, **info},
                "analysis": ana, "analysis_error": self.analyzer.error,
                "alerts": active, "alert_history": self.log.history[:50],
                "equipment": self.cfg["equipment"],
                "limits": {"pv_rated_w": cfgmod.pv_rated_w(self.cfg),
                           "battery_kwh": float(self.cfg["equipment"]["battery"].get("capacity_ah", 0))
                           * float(self.cfg["equipment"]["battery"].get("nominal_v", 0)) / 1000}}

    def profiles(self):
        return [{"sumo_class": p.sumo_class, "profile": p.profile,
                 "states": [{"name": s.name, "w": [s.lo, s.hi]} for s in p.states]}
                for p in self.profile_list]

    def save_config(self, new: Dict) -> Dict:
        cfg = cfgmod.normalize(new)
        lprofiles.inventory_from_dict(cfgmod.inventory_dict(cfg), lprofiles.load_profiles())  # validates loads
        cfgmod.save(new, self.cfg_path)
        self.cfg = cfg
        self.store.set_config(cfg)
        self.analyzer.set_config(cfg)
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
            if urlparse(self.path).path != "/api/config":
                return self._send(404, b"not found", "text/plain")
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                app.save_config(body)
                self._json({"ok": True})
            except (ValueError, KeyError, TypeError) as exc:
                self._json({"ok": False, "error": str(exc)}, 400)

    return Handler


def serve(app: App, host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(app))
