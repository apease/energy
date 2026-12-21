"""Command line: python -m loadid {analyze,simulate,listen} ...

analyze   Read MATE3 data, recognize devices, write SUO-KIF and JSON.
simulate  Make a synthetic MATE3 SD-card log from an inventory and scenario,
          analyse it, and score the result against the known truth.
calibrate Simulate random days for an inventory to calibrate confidences.
listen    Record the MATE3 UDP Data Stream to a capture file.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from . import calibrate, disaggregate, mate3, profiles, segment, simulate, sumo_out


def _analyze(series: mate3.PowerSeries, inv: profiles.Inventory, args) -> disaggregate.Result:
    segs = segment.segment(series, threshold_w=args.threshold)
    settings = disaggregate.Settings(beam=args.beam)
    result = disaggregate.recognize(segs, inv, series.resolution_w, settings)
    if getattr(args, "calibration", None):
        calibrate.apply(result, calibrate.load(args.calibration))
    elif not args.quiet:
        print("note: confidences are uncalibrated; run 'loadid calibrate' for this inventory",
              file=sys.stderr)
    return result


def _summary(result: disaggregate.Result, series: mate3.PowerSeries) -> str:
    lines = [f"{len(series)} samples, {len(result.segments)} plateaus, "
             f"resolution {series.resolution_w:.0f} W per step, "
             f"unlisted baseline {result.baseline[0]:.0f}-{result.baseline[1]:.0f} W"]
    lines += series.notes
    for a in result.activities:
        lines.append(f"  {sumo_out._dt(a.start):%H:%M:%S}-{sumo_out._dt(a.end):%H:%M:%S} "
                     f"{a.device.id:<22} {a.duration / 60:6.1f} min  conf {a.confidence:.2f}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="loadid", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--inventory", type=Path, required=True, help="site inventory JSON")
        p.add_argument("--profiles", type=Path, default=profiles.DEFAULT_PROFILES)
        p.add_argument("--kif", type=Path, help="write SUO-KIF statements here")
        p.add_argument("--json", type=Path, help="write a JSON timeline here")
        p.add_argument("--min-confidence", type=float, default=0.0)
        p.add_argument("--threshold", type=float, default=None, help="switching step, W")
        p.add_argument("--beam", type=int, default=48)
        p.add_argument("--calibration", type=Path, help="calibration JSON from 'loadid calibrate'")
        p.add_argument("--dc-shunt", help="FLEXnet DC shunt on the inverter cable: A, B or C, "
                       "or battery:A if it measures the whole battery (overrides the inventory)")
        p.add_argument("--ac-only", action="store_true", help="ignore FLEXnet DC data")
        p.add_argument("-q", "--quiet", action="store_true")

    a = sub.add_parser("analyze", help="analyse MATE3 data")
    a.add_argument("inputs", type=Path, nargs="+")
    a.add_argument("--format", choices=["auto", "sd", "capture", "power"], default="auto")
    common(a)

    s = sub.add_parser("simulate", help="simulate, analyse and score")
    s.add_argument("--scenario", type=Path, required=True)
    s.add_argument("--inverter", choices=["fxr", "radian"], default="fxr")
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--sd-out", type=Path, help="keep the synthetic SD-card CSV here")
    s.add_argument("--fndc", action="store_true",
                   help="also simulate a FLEXnet DC with shunt A on the inverter cable")
    common(s)

    c = sub.add_parser("calibrate", help="calibrate confidences for an inventory")
    c.add_argument("--inventory", type=Path, required=True)
    c.add_argument("--profiles", type=Path, default=profiles.DEFAULT_PROFILES)
    c.add_argument("--days", type=int, default=10, help="simulated days (about 25 s each)")
    c.add_argument("--seed", type=int, default=100)
    c.add_argument("--out", type=Path, required=True)

    li = sub.add_parser("listen", help="record the MATE3 UDP Data Stream")
    li.add_argument("--port", type=int, default=57027)
    li.add_argument("--out", type=Path, required=True)

    args = ap.parse_args(argv)

    if args.cmd == "listen":
        print(f"listening on UDP {args.port}, appending to {args.out}; Ctrl-C to stop")
        try:
            for i, _ in enumerate(mate3.listen(args.port, args.out)):
                if i % 60 == 0:
                    print(f"{i} packets", file=sys.stderr)
        except KeyboardInterrupt:
            pass
        return 0

    profs = profiles.load_profiles(args.profiles)
    inv = profiles.load_inventory(args.inventory, profs)

    if args.cmd == "calibrate":
        with tempfile.TemporaryDirectory() as tmp:
            samples = calibrate.collect(inv, args.days, args.seed, Path(tmp))
        cal = calibrate.fit(samples, [d.id for d in inv.devices])
        calibrate.save(cal, args.out)
        print(json.dumps(cal, indent=1))
        return 0

    dc = None
    if args.cmd in ("analyze", "simulate") and not args.ac_only:
        if args.dc_shunt:
            dc = mate3.DCShunt.parse(args.dc_shunt)
        elif inv.dc_shunt:
            dc = mate3.DCShunt.from_dict(inv.dc_shunt)

    if args.cmd == "analyze":
        series = mate3.read_any(args.inputs, args.format, dc)
        result = _analyze(series, inv, args)
        sumo_out.write(result, inv, args.kif, args.json, args.min_confidence)
        if not args.quiet:
            print(_summary(result, series))
        return 0

    scen = simulate.load_scenario(args.scenario)
    t, w, split, truth = simulate.simulate(inv, scen, seed=args.seed)
    sd = args.sd_out or Path(tempfile.gettempdir()) / f"loadid_sim_{args.seed}.csv"
    simulate.encode_sd_csv(t, w, split, sd, inverter=args.inverter, fndc=args.fndc)
    if args.fndc and dc is None:
        dc = mate3.DCShunt("A")
    series = mate3.read_sd_csv([sd], dc=dc if args.fndc else None)
    result = _analyze(series, inv, args)
    sumo_out.write(result, inv, args.kif, args.json, args.min_confidence)
    scores = simulate.evaluate(result.activities, truth, [d.id for d in inv.devices])
    if not args.quiet:
        print(_summary(result, series))
    print(json.dumps(scores, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
