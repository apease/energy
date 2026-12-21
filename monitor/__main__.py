"""Run the OutBack system monitor: python -m monitor --config examples/site.json [source]

Sources (pick one):
  --udp [PORT]        live MATE3 Data Stream (default port 57027)
  --replay FILE ...   SD-card logs or Data Stream captures, replayed --speed times faster
  --demo              a simulated system built from the configuration (default)

Then open http://localhost:8080/ (or the --port given).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import config as cfgmod
from .analysis import Analyzer
from .server import App, serve
from .sources import DemoSource, ReplaySource, UDPSource
from .store import Store


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="monitor", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, required=True, help="site configuration JSON")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--udp", type=int, nargs="?", const=57027, metavar="PORT")
    src.add_argument("--replay", type=Path, nargs="+", metavar="FILE")
    src.add_argument("--demo", action="store_true")
    ap.add_argument("--capture", type=Path, help="with --udp, also append the stream to this file")
    ap.add_argument("--speed", type=float, default=30.0, help="replay/demo speed-up (default 30)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--window-h", type=float, default=3.0, help="hours of data the load recognizer sees")
    ap.add_argument("--analysis-interval", type=float, default=15.0, help="seconds between recognitions")
    args = ap.parse_args(argv)

    cfg = cfgmod.load(args.config)
    store = Store(cfg)
    analyzer = Analyzer(store, cfg, args.window_h, args.analysis_interval, base_dir=args.config.parent)
    if args.udp:
        source = UDPSource(store, args.udp, capture=args.capture)
    elif args.replay:
        source = ReplaySource(store, args.replay, args.speed)
    else:
        source = DemoSource(store, cfg, args.speed)
    source.start()
    analyzer.start()
    app = App(cfg, args.config, store, analyzer, source)
    httpd = serve(app, args.host, args.port)
    print(f"OutBack monitor for {cfg['site']}: http://{args.host}:{args.port}/  (source: {source.name})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
