"""Tests for the OutBack monitor back end.  Run: python -m pytest tests"""

import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from monitor import alerts, config, records  # noqa: E402
from monitor.store import ETA_MAX_H, Store, battery_eta  # noqa: E402

SITE = json.loads((ROOT / "examples" / "site.json").read_text())


def ck(f):
    return f + [f"{sum(int(c) for x in f for c in x if c.isdigit()):03d}"]


def cfg(**battery):
    c = copy.deepcopy(SITE)
    c["equipment"]["battery"].update(battery)
    return config.normalize(c)


def fx(inv=5, chg=0, buy=0, vin=0, vout=120, mode=2, err=0, ac=0, batt=528, warn=0, port=1):
    return ck([f"{port:02d}", "5", f"{inv:02d}", f"{chg:02d}", f"{buy:02d}", f"{vin:03d}", f"{vout:03d}",
               "00", f"{mode:02d}", f"{err:03d}", f"{ac:02d}", f"{batt:03d}", "000", f"{warn:03d}"])


def cc(out=10, pv=8, pvv=140, mode=2, faults=0, batt=528):
    return ck(["03", "3", "00", f"{out:02d}", f"{pv:02d}", f"{pvv:03d}", "040", "5", "00",
               f"{faults:03d}", f"{mode:02d}", f"{batt:03d}", "0100", "000"])


def fndc(a=-123, b=105, soc=80, batt=528, temp=35):
    status = (8 if a < 0 else 0) | (16 if b < 0 else 0)
    return ck(["02", "4", f"{abs(a):04d}", f"{abs(b):04d}", "0000", "07", "00080", f"{batt:03d}",
               f"{soc:03d}", "001", f"{status:02d}", f"{temp:02d}"])


def test_config_defaults_by_chemistry():
    c = cfg()
    bat = c["equipment"]["battery"]
    assert bat["cells_in_series"] == 16 and bat["max_cell_v"] == 3.65
    lead = cfg(chemistry="LeadAcidWetBattery", cells_in_series=None, nominal_v=24)
    assert lead["equipment"]["battery"]["cells_in_series"] == 12
    with pytest.raises(config.ConfigError):
        cfg(chemistry="Unobtainium")


def test_records_decode_codes():
    d = records.decode(fx(err=8 | 32, warn=128))
    assert d["errors"] == ["Low Battery", "High Battery"] and d["warnings"] == ["Fan Failure"]
    m = records.decode(fndc(temp=99))
    assert m["temperature_c"] is None and m["shunts"]["A"] == pytest.approx(-12.3)
    c = records.decode(cc(out=12, mode=3))
    assert c["output_a"] == pytest.approx(12.5) and c["mode_name"] == "Absorb"


def _store_with(*rows, c=None):
    st = Store(c or cfg())
    for t, fields in rows:
        st.add(t, fields)
    return st


def test_summary_power_flows():
    st = _store_with((0, fx(inv=5)), (0, cc(out=10)), (0, fndc(a=-60, b=105)), (1, fx()))
    s = st.summaries[0]
    assert s["solar_w"] == pytest.approx(10.5 * 52.8)
    assert s["load_w"] == pytest.approx(5 * 120)            # no DC fit yet: AC side
    assert s["battery_w"] == pytest.approx((10.5 - 6.0) * 52.8)
    assert s["soc"] == 80 and s["ac_source"] == "generator"


def _alerts(st, c=None):
    snap = st.snapshot()
    info = {"seconds_since_data": 0, "records": st.records, "bad_checksums": st.bad_checksums}
    return {a["id"]: a for a in alerts.evaluate(snap, c or cfg(), info, None)}


def test_voltage_limits_and_faults():
    over = _store_with((0, fx(batt=600)), (0, fndc(batt=600)))
    a = _alerts(over)
    assert a["overvoltage"]["severity"] == "critical"
    under = _store_with((0, fx(batt=390)), (0, fndc(batt=390, soc=5)))
    a = _alerts(under)
    assert "undervoltage" in a and a["soc"]["severity"] == "critical"
    fault = _store_with((0, fx(err=4, warn=32)), (0, cc(faults=128)))
    ids = set(_alerts(fault))
    assert {"inverter:1:err:Over Temp", "inverter:1:warn:Temp Sensor Failed", "charge_controller:3:fault:High VOC"} <= ids


def test_equalizing_lithium_is_flagged_but_flooded_lead_acid_is_not():
    st = _store_with((0, fx()), (0, cc(mode=4)))
    assert "equalize" in _alerts(st)
    lead = cfg(chemistry="LeadAcidWetBattery", nominal_v=48, cells_in_series=24)
    st2 = _store_with((0, fx(batt=600)), (0, cc(mode=4, batt=600)), c=lead)
    a = _alerts(st2, lead)
    assert "equalize" not in a and "overvoltage" not in a        # 60 V < 24 x 2.70 V while equalizing


def test_cold_lithium_charging():
    st = _store_with((0, fx(inv=0)), (0, cc(out=20)), (0, fndc(a=0, b=200, temp=5)))   # -5 C
    assert _alerts(st)["coldcharge"]["severity"] == "critical"


def _charge_rows(pattern, v=56.5):
    """Per-sample summaries every 4 s: (battery amps, AC input on, battery_v_max)."""
    rows = []
    for i, (amps, ac_on, vmax) in enumerate(pattern):
        rows.append({"t": 1000.0 + 4 * i, "battery_a": amps, "battery_v": v, "battery_v_max": vmax or v,
                     "charger_w": 1700.0 if ac_on and amps > CUTOFF_TO_A else (60.0 if ac_on else 0.0),
                     "ac_input_w": 1900.0 if ac_on else 0.0})
    return rows


CUTOFF_TO_A = alerts.CUTOFF_TO_A


def test_a_bms_cutting_off_the_charge_raises_an_alert():
    # 26 A, then gone within one sample while the generator stays connected, a
    # 63 V spike, the charger ramping back, and the same again: 29 Dec 2026.
    cycle = [(26.4, True, None)] * 5 + [(0.0, True, 63.3), (0.3, True, None), (4.2, True, None),
                                         (15.3, True, None)]
    c = cfg()
    found = alerts.charge_cutoffs(_charge_rows(cycle * 2), c)
    assert len(found["cutoffs"]) == 2 and len(found["spikes"]) == 2 and found["peak_v"] == 63.3
    a = {x["id"]: x for x in alerts.evaluate(_store_with((0, fx()), (0, fndc())).snapshot(), c,
                                              {"seconds_since_data": 0, "records": 10, "bad_checksums": 0},
                                              None, _charge_rows(cycle * 2))}
    assert a["bmscutoff"]["severity"] == "serious"
    assert "63.3 V" in a["bmscutoff"]["detail"]


def test_a_generator_stopping_or_a_charge_tapering_is_not_a_cutoff():
    stop = [(26.4, True, None)] * 5 + [(-5.1, False, None)] * 5           # the AC input goes too
    taper = [(26.0 - 2.5 * i, True, None) for i in range(11)] + [(0.5, True, None)] * 3
    assert alerts.charge_cutoffs(_charge_rows(stop), cfg()) is None
    assert alerts.charge_cutoffs(_charge_rows(taper), cfg()) is None


def _feed(log, *rows):
    for t, fields in rows:
        log.observe(t, records.decode(fields))


def test_code_log_records_spells_and_merges_quick_returns(tmp_path):
    from monitor.codelog import CodeLog
    log = CodeLog(tmp_path / "h.sqlite")
    _feed(log, (0, fx(err=4)), (2, fx(err=4)), (4, fx()),            # Over Temp for 4 s
          (30, fx(err=4)), (32, fx()),                               # back within a minute: the same spell
          (200, fx(err=4)), (202, fx(mode=92)), (204, fx()))         # a new spell, then the Comm Error mode
    ev = sorted(log.query(0), key=lambda e: (e["start"], e["kind"]))
    assert [(e["kind"], e["code"], e["start"], e["end"], e["count"]) for e in ev] == [
        ("error", "Over Temp", 0, 32, 2), ("error", "Over Temp", 200, 202, 1), ("mode", "Comm Error", 202, 204, 1)]
    assert ev[0]["title"] and ev[0]["sumo"] == "OverTemperatureFault"


def test_code_log_survives_a_restart_without_doubling(tmp_path):
    from monitor.codelog import CodeLog
    rows = [(0, fx(warn=32)), (2, fx(warn=32)), (4, fx()), (10, fx(err=8)), (12, fx(err=8))]
    _feed(CodeLog(tmp_path / "h.sqlite"), *rows)
    again = CodeLog(tmp_path / "h.sqlite")                           # the monitor restarts and reloads the capture
    _feed(again, *rows, (14, fx(err=8)), (16, fx()))
    ev = sorted(again.query(0), key=lambda e: e["start"])
    assert [(e["code"], e["start"], e["end"]) for e in ev] == [("Temp Sensor Failed", 0, 4), ("Low Battery", 10, 16)]


def test_code_meanings_follow_the_inverter_family():
    from monitor.codelog import describe
    assert describe("error", "Phase Loss", "FXR")["catalog_id"] == "phase_loss"     # FX error bit 16
    assert describe("error", "Comm Fault", "Radian")["catalog_id"] == "comm_fault"  # Radian error bit 16
    assert describe("fault", "High VOC")["catalog_id"] == "cc_high_voc"


def test_alert_log_tracks_start_and_clear():
    log = alerts.AlertLog()
    a = {"id": "x", "severity": "warning", "title": "t", "detail": "d"}
    assert log.update([a], 10)[0]["since"] == 10
    assert log.update([], 20) == [] and log.history[0]["cleared"] == 20


def test_bad_checksum_is_counted_not_stored():
    st = Store(cfg())
    bad = fx()
    bad[-1] = "000"
    st.add(0, bad)
    assert st.bad_checksums == 1 and st.records == 0


# -- time to full / to the low-battery warning ------------------------------------

def _eta(soc, amps, recent=(), **battery):
    c = cfg(**({"capacity_ah": 200} | battery))
    c["alerts"].update(soc_warning=30, soc_critical=15)
    return battery_eta({"soc": soc, "battery_a": amps}, list(recent), c)


def test_eta_charging_to_full():
    e = _eta(60, 20.0)
    assert e["state"] == "charging" and e["target"] == "full"
    assert e["hours"] == pytest.approx(0.4 * 200 / 20)          # 80 Ah at 20 A = 4 h


def test_eta_discharging_to_warning_then_critical():
    e = _eta(70, -10.0)
    assert (e["state"], e["target"], e["target_soc"]) == ("discharging", "warning", 30)
    assert e["hours"] == pytest.approx(0.4 * 200 / 10)          # 70% -> 30%
    e = _eta(25, -10.0)                                         # already below the warning
    assert (e["target"], e["target_soc"]) == ("critical", 15)
    assert e["hours"] == pytest.approx(0.1 * 200 / 10)
    assert _eta(10, -10.0)["state"] == "below"


def test_eta_averages_recent_current():
    e = _eta(50, 30.0, recent=[10.0, 10.0, 10.0])              # a brief surge does not set the rate
    assert e["amps"] == pytest.approx(15.0) and e["samples"] == 4
    assert e["hours"] == pytest.approx(0.5 * 200 / 15)


def test_eta_steady_full_and_long():
    assert _eta(50, 0.2)["state"] == "steady"
    assert _eta(50, 0.2)["hours"] is None
    assert _eta(100, 5.0)["state"] == "full"
    e = _eta(90, -0.6)                                          # 120 Ah at 0.6 A is over a week
    assert e["beyond"] and e["hours"] is None and 120 / 0.6 > ETA_MAX_H


def test_eta_needs_soc_and_capacity():
    assert _eta(None, 5.0) is None
    assert _eta(50, 5.0, capacity_ah=0) is None


def test_snapshot_carries_battery_eta():
    st = Store(cfg(capacity_ah=200))
    for t in range(1, 5):
        st.add(t, fndc(a=-100, b=0, soc=80))                    # -10.0 A on the battery shunt
    e = st.snapshot()["battery_eta"]
    assert (e["state"], e["target"], e["samples"]) == ("discharging", "warning", 4)
    assert e["hours"] == pytest.approx(0.5 * 200 / 10)          # 80% -> 30% of 200 Ah at 10 A


# -- reloading the capture after a restart ------------------------------------------

def _capture(tmp_path, n=200):
    """A capture with one inverter record every 2 s from 08:00:00, MATE3-local stamps."""
    lines = []
    for i in range(n):
        m, sec = divmod(2 * i, 60)
        stamp = f"2026-12-27T08:{m:02d}:{sec:02d}.000"
        lines.append(f"{stamp}\t<{','.join(fx(inv=i % 20))}>")
    path = tmp_path / "stream.tsv"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_read_capture_since_reads_only_the_tail(tmp_path):
    from monitor.sources import _ts, read_capture_since
    import datetime as dt
    path = _capture(tmp_path)
    since = _ts(dt.datetime(2026, 12, 27, 8, 5, 0))
    for chunk in (64, 1000, 1 << 20):                     # several back-reads, a few, or the whole file at once
        rows = list(read_capture_since(path, since, chunk=chunk))
        assert len(rows) == 200 - 150                      # 08:05:00 is the 151st sample
        assert rows[0][0] == since and rows[0][1][0] == "01"


def test_seed_from_capture_fills_the_store_but_not_the_history(tmp_path):
    from monitor.sources import _ts, seed_from_capture
    import datetime as dt
    st = Store(cfg())
    heard = []
    n = seed_from_capture(st, _capture(tmp_path), _ts(dt.datetime(2026, 12, 27, 8, 0, 0)))
    st.listeners.append(heard.append)                     # attached after seeding, as __main__ does
    assert n == 200 and len(st.frames) == 199             # the last sample is still the open frame
    assert st.last_wall == 0.0 and heard == []
    assert seed_from_capture(st, tmp_path / "missing.tsv", 0) == 0
