"""Run the OutBack system monitor: python -m monitor --config examples/site.json [source]

Sources (pick one):
  --udp [PORT]        live MATE3 Data Stream (default port 57027)
  --http HOST         live readings polled from the MATE3's web status page
  --replay FILE ...   SD-card logs or Data Stream captures, replayed --speed times faster
  --demo              a simulated system built from the configuration (default)

Then open http://localhost:8080/ (or the --port given).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

from . import config as cfgmod
from .analysis import Analyzer
from .history import History
from .codelog import CodeLog
from .server import App, load_site, serve
from .sources import DemoSource, HTTPSource, ReplaySource, UDPSource, _ts, seed_from_capture
from .store import Store


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="monitor", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, required=True, help="site configuration JSON")
    ap.add_argument("--site-kif", type=Path, help="SUO-KIF description of the site's equipment and loads, "
                    "used in place of the JSON equipment list (default: the JSON file's \"site_kif\" key)")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--udp", type=int, nargs="?", const=57027, metavar="PORT")
    src.add_argument("--replay", type=Path, nargs="+", metavar="FILE")
    src.add_argument("--http", metavar="HOST", help="poll the MATE3's web status page (Dev_status.cgi) at "
                     "HOST, e.g. 192.168.0.64 (the MATE3 factory default); needs no Data Stream setting on the MATE3")
    src.add_argument("--demo", action="store_true")
    ap.add_argument("--demo-truth", type=Path, metavar="JSON",
                    help="with --demo, simulate the system of this JSON configuration instead of the "
                         "monitor's own, e.g. to see the checks catch a wrong site description")
    ap.add_argument("--faults-per-day", type=float, default=4.0, metavar="N",
                    help="with --demo, how many faults start at random per simulated day (default 4; "
                         "the Simulator tab changes it while the demo runs)")
    ap.add_argument("--capture", type=Path, help="with --udp or --http, also append the records to this file "
                    "(replayable with --replay)")
    ap.add_argument("--poll", type=float, default=2.0, help="with --http, seconds between polls (default 2)")
    ap.add_argument("--history", type=Path, help="SQLite file for the long-term history (default: the JSON "
                    "file's \"history\" key, else history.sqlite next to it; a demo uses demo_history.sqlite)")
    ap.add_argument("--speed", type=float, default=30.0, help="replay/demo speed-up (default 30)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--window-h", type=float, default=3.0, help="hours of data the load recognizer sees")
    ap.add_argument("--analysis-interval", type=float, default=15.0, help="seconds between recognitions")
    args = ap.parse_args(argv)

    cfg, site, notes = load_site(args.config, args.site_kif)
    kif_path = args.site_kif
    if kif_path is None and site is not None:
        kif_path = args.config.parent / json.loads(args.config.read_text())["site_kif"]
    store = Store(cfg)
    raw = json.loads(args.config.read_text())
    demo = not (args.udp or args.replay or args.http)
    hist_path = args.history or (args.config.parent / raw["history"] if raw.get("history") and not demo
                                 else args.config.parent / ("demo_history.sqlite" if demo else "history.sqlite"))
    history = History(hist_path)
    codelog = CodeLog(hist_path)
    store.record_listeners.append(codelog.observe)       # before the reload, which rebuilds recent events
    if args.capture and (args.udp or args.http):
        # Pick up where the last run left off, before the history listens (it already has these samples).
        t0 = time.time()
        n = seed_from_capture(store, args.capture, _ts(dt.datetime.now()) - store.keep_s)
        if n:
            print(f"Reloaded {n} records from {args.capture} ({time.time() - t0:.1f} s)")
    store.listeners.append(history.add)
    if demo:
        history.backfill_demo_on_first_sample(cfgmod.load(args.demo_truth) if args.demo_truth else cfg)
    analyzer = Analyzer(store, cfg, args.window_h, args.analysis_interval, base_dir=args.config.parent)
    if args.udp:
        source = UDPSource(store, args.udp, capture=args.capture)
    elif args.http:
        source = HTTPSource(store, args.http, args.poll, capture=args.capture)
    elif args.replay:
        source = ReplaySource(store, args.replay, args.speed)
    else:
        source = DemoSource(store, cfgmod.load(args.demo_truth) if args.demo_truth else cfg, args.speed,
                            faults_per_day=args.faults_per_day)
    source.start()
    analyzer.start()
    app = App(cfg, args.config, store, analyzer, source, site, notes, kif_path, history, codelog)
    httpd = serve(app, args.host, args.port)
    print(f"OutBack monitor for {cfg['site']}: http://{args.host}:{args.port}/  (source: {source.name})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        history.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
