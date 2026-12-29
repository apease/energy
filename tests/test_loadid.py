"""Tests for the loadid recognizer.  Run: python -m pytest tests"""

import dataclasses
import datetime as dt
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from loadid import disaggregate, mate3, profiles, segment, simulate, sumo_out  # noqa: E402

PROFILES = profiles.load_profiles()


def test_checksum_and_fx_decoding():
    fields = "00,2,00,00,00,119,000,00,00,000,01,254,008,000,033".split(",")
    assert mate3.checksum_ok(fields)
    assert not mate3.checksum_ok(fields[:-1] + ["034"])
    rec = "00,5,12,02,03,120,121,00,02,000,00,512,000,000".split(",")
    rec.append(f"{sum(int(c) for f in rec for c in f):03d}")
    s = mate3.decode_inverter(rec)
    assert s.load_w == (12 + 3 - 2) * 121


def test_fx_230v_misc_flag_halves_currents():
    rec = "00,2,10,00,00,000,115,00,02,000,00,512,001,000".split(",")
    rec.append(f"{sum(int(c) for f in rec for c in f):03d}")
    s = mate3.decode_inverter(rec)
    assert s.output_v == 230 and s.load_w == pytest.approx(5 * 230)


def test_radian_sums_both_legs():
    f = ["01", "6", "05", "00", "00", "00", "000", "000", "120", "03", "00", "01", "00",
         "000", "000", "121", "02", "000", "00", "512", "000", "000"]
    f.append(f"{sum(int(c) for x in f for c in x):03d}")
    s = mate3.decode_inverter(f)
    assert s.load_w == 5 * 120 + 4 * 121 and s.legs == 2


def test_segmentation_finds_steps_and_surge():
    t = np.arange(0, 600, 1.0)
    w = np.full(len(t), 120.0)
    w[200:400] = 1320.0
    w[200] = 3500.0                       # start-up surge
    segs = segment.segment(mate3.PowerSeries(t, w, 120.0))
    assert len(segs) == 3
    assert segs[1].peak_w == pytest.approx(3500.0)
    assert abs(segs[1].start - 200) <= 2 and abs(segs[2].start - 400) <= 2


def _inv(devs):
    import json, tempfile
    path = Path(tempfile.mkstemp(suffix=".json")[1])
    path.write_text(json.dumps({"site": "TestSite", "devices": devs}))
    return profiles.load_inventory(path, PROFILES)


def test_recognizes_distinct_appliances_end_to_end(tmp_path):
    inv = _inv([
        {"id": "Fridge", "sumo_class": "Refrigerator", "states": {"compressor": [130, 170]}},
        {"id": "Router", "sumo_class": "NetworkRouter"},
        {"id": "Kettle", "sumo_class": "ElectricKettle", "states": {"heating": [1800, 2000]}},
        {"id": "Oven", "sumo_class": "ElectricOven", "states": {"element": [2900, 3200]}},
        {"id": "Washer", "sumo_class": "ClothesWashingMachine"},
    ])
    scen = {"start": "2026-12-20T06:00:00", "hours": 6, "events": [
        {"device": "Kettle", "at": "07:00", "minutes": 4},
        {"device": "Washer", "at": "08:00", "minutes": 50},
        {"device": "Oven", "at": "10:00", "minutes": 45}]}
    t, w, split, truth = simulate.simulate(inv, scen, seed=3)
    sd = tmp_path / "sd.csv"
    simulate.encode_sd_csv(t, w, split, sd)
    series = mate3.read_sd_csv([sd])
    assert series.resolution_w == pytest.approx(120, abs=2)
    res = disaggregate.recognize(segment.segment(series), inv, series.resolution_w)
    scores = simulate.evaluate(res.activities, truth, [d.id for d in inv.devices])
    for dev in ("Kettle", "Oven", "Router"):
        assert scores[dev]["f1"] >= 0.9, (dev, scores[dev])
    assert scores["Washer"]["f1"] >= 0.6, scores["Washer"]


def test_kif_output(tmp_path):
    inv = _inv([{"id": "Kettle", "sumo_class": "ElectricKettle"}])
    t0 = dt.datetime(2026, 12, 20, 7, 0, 0, tzinfo=dt.timezone.utc).timestamp()
    seg = segment.Segment(t0, t0 + 240, 2000.0, 10.0, 240)
    act = disaggregate.Activity(inv.devices[0], t0, t0 + 240, 0.87, {"heating": 240.0}, 2000.0)
    res = disaggregate.Result([seg], inv.devices, [(1,)], np.ones((1, 1)), [act], (0, 20), np.zeros(1))
    kif = sumo_out.to_kif(res, inv)
    assert "(instance Kettle ElectricKettle)" in kif
    assert "(electricalLoadOf Kettle TestSite)" in kif
    assert ("(equal (BeginFn KettleOperation20261220T070000) (SecondFn 0 (MinuteFn 0 (HourFn 7 "
            "(DayFn 20 (MonthFn December (YearFn 2026)))))))") in kif
    assert "(estimatedDeviceOperation Kettle KettleOperation20261220T070000 0.87)" in kif


def test_profiles_cover_kif_classes():
    kif = (ROOT / "kif" / "ApplianceLoadProfiles.kif").read_text()
    for cls in PROFILES:
        assert f"(typicalLoadProfile {cls} " in kif


def _ck(f):
    return f + [f"{sum(int(c) for x in f for c in x):03d}"]


def test_fndc_decoding_sign_and_enable():
    f = _ck(["02", "4", "0123", "0045", "0000", "00", "00000", "512", "085", "001", "08", "35"])
    s = mate3.decode_fndc(f)
    assert s.shunts["A"] == pytest.approx(-12.3)      # status 8: shunt A negative
    assert s.shunts["B"] == pytest.approx(4.5)
    assert s.battery_v == pytest.approx(51.2)
    assert s.enabled == {"A": True, "B": True, "C": False}


def test_dc_shunt_spec():
    assert mate3.DCShunt.parse("B").measures == "inverter"
    assert mate3.DCShunt.parse("battery:a").shunt == "A"
    with pytest.raises(ValueError):
        mate3.DCShunt.parse("D")


def test_fndc_fusion_fits_efficiency_and_refines_resolution(tmp_path):
    t = 1.0e9 + np.arange(1200, dtype=float)
    w = 200 + 600 * (np.arange(1200) // 200 % 3) + 30 * np.sin(np.arange(1200) / 7)
    sd = tmp_path / "sd.csv"
    simulate.encode_sd_csv(t, w, np.zeros_like(w), sd, fndc=True)
    ac = mate3.read_sd_csv([sd])
    fused = mate3.read_sd_csv([sd], dc=mate3.DCShunt("A"))
    assert ac.resolution_w > 100 and fused.resolution_w < 10
    assert "fitted" in fused.notes[-1]
    assert np.abs(fused.w - w).mean() < 0.3 * np.abs(ac.w - w).mean()


def test_battery_shunt_adds_back_charge_controller_output():
    inv = mate3.decode(_ck("00,5,10,00,00,000,120,00,02,000,00,512,000,000".split(",")))
    fndc = mate3.decode(_ck(["02", "4", "0100", "0000", "0000", "00", "00000", "500", "085", "011", "00", "35"]))
    cc = mate3.decode(_ck("03,3,00,30,12,100,045,0,00,000,02,500,0100,000".split(",")))
    assert isinstance(cc, mate3.CCSample) and cc.output_a == pytest.approx(30.0)
    samples = {0.0: {("i", 0): inv, ("f", 2): fndc, ("c", 3): cc}}
    s = mate3._combine(samples, mate3.DCShunt("A", "battery", efficiency=1.0, offset_w=0.0), [])
    # battery charging at +10 A while the controller delivers 30 A: the inverter draws 20 A
    assert s.w[0] == pytest.approx(20 * 50.0)


# -- a device's own start-up surge and spell length ---------------------------------

def test_segmentation_takes_the_surge_from_the_ac_side():
    t = np.arange(0, 300, 2.0)
    w = np.full(len(t), 200.0)
    w[50:] = 260.0                        # fine DC-derived values: the surge is missed
    ac = np.full(len(t), 240.0)
    ac[50] = 840.0                        # the coarse AC side caught it
    segs = segment.segment(mate3.PowerSeries(t, w, 5.0, ac_w=ac))
    assert len(segs) == 2 and segs[1].peak_w == pytest.approx(840.0)
    assert segment.segment(mate3.PowerSeries(t, w, 5.0))[1].peak_w is None
    ac[50] = 360.0                        # one ampere of rounding is not a surge
    assert segment.segment(mate3.PowerSeries(t, w, 5.0, ac_w=ac))[1].peak_w is None


def test_inventory_takes_a_device_s_spells_and_surge():
    inv = profiles.inventory_from_dict({"devices": [
        {"id": "F", "sumo_class": "Refrigerator", "states": {"compressor": [50, 75]},
         "durations_s": {"compressor": [720, 1200]}, "peak_w": [500, 650]}]}, PROFILES)
    p = inv.devices[0].profile
    comp = p.states[0]
    assert (comp.lo, comp.hi, comp.min_s, comp.max_s) == (50, 75, 720, 1200)
    assert p.peak == (500, 650) and p.session_range() == (720, 1200)
    assert PROFILES["Refrigerator"].states[0].max_s == 2700          # the class profile is untouched


def _step_series(events, base=240.0, step_s=2.0, hours=1.0):
    """Fine (5 W) samples of a base load plus (start_s, seconds, watts, surge_w) events."""
    t = np.arange(0, hours * 3600, step_s)
    w = np.full(len(t), base)
    for start, secs, watts, surge in events:
        on = (t >= start) & (t < start + secs)
        w[on] += watts
        if surge:
            w[np.argmax(on)] = base + surge
    return mate3.PowerSeries(t, w, 5.0)


def test_run_length_and_surge_tell_a_toaster_from_a_pump():
    # A 900 W toaster sits inside the pump's range and below the toaster profile's middle,
    # so on power alone it looks like the pump.  The pump's measured surge and its
    # one-minute run settle it, even for a run whose surge the samples missed.
    devs = [{"id": "Toaster1", "sumo_class": "Toaster"},
            {"id": "Pump", "sumo_class": "WellPump", "states": {"motor": [800, 1200]}}]
    series = _step_series([(600, 130, 900, 0), (2000, 64, 1000, 4300), (2800, 66, 1000, 0)])
    plain = disaggregate.recognize(segment.segment(series), profiles.inventory_from_dict(
        {"devices": devs}, PROFILES), series.resolution_w)
    assert [a.device.id for a in plain.activities] == ["Pump", "Pump", "Pump"]
    devs[1]["peak_w"] = [3500, 5000]
    devs[1]["durations_s"] = {"motor": [45, 90]}
    res = disaggregate.recognize(segment.segment(series), profiles.inventory_from_dict(
        {"devices": devs}, PROFILES), series.resolution_w)
    got = [(a.device.id, round(a.start)) for a in res.activities]
    assert got == [("Toaster1", 600), ("Pump", 2000), ("Pump", 2800)]


def test_a_surge_of_the_wrong_size_does_not_count():
    inv = profiles.inventory_from_dict({"devices": [
        {"id": "F", "sumo_class": "Refrigerator", "states": {"compressor": [50, 75]}, "peak_w": [500, 650]}]},
        PROFILES)
    r = disaggregate.Recognizer(inv, 5.0)
    prev = segment.Segment(0, 100, 240.0, 1.0, 50, res_w=5.0)
    seg = lambda peak: segment.Segment(100, 900, 300.0, 1.0, 400, peak_w=peak, res_w=5.0)
    assert r._surge_fit(0, seg(240 + 560), prev) == "match"
    assert r._surge_fit(0, seg(240 + 4300), prev) == "larger"      # the pump's surge, not the fridge's
    assert r._surge_fit(0, seg(240 + 150), prev) == "missing"      # AC rounding, not a compressor
    assert r._surge_fit(0, seg(None), prev) == "missing"
    assert r._surge_fit(0, seg(None), None) is None


def _source_change_series(offset=110.0, fridge_at_switch=True):
    """Fine (5 W) samples of a 150 W base, then 40 minutes of whole-ampere AC
    readings (114 W steps) running ``offset`` high, as while a generator charges
    the battery, then fine samples again.  A 60 W fridge is running at the switch."""
    rng = np.random.default_rng(1)
    t = np.arange(0, 3 * 3600, 2.0)
    w = np.full(len(t), 150.0) + rng.normal(0, 2, len(t))
    res = np.full(len(t), 5.0)
    a, b = int(3600 / 2), int((3600 + 2400) / 2)
    if fridge_at_switch:
        w[a - 300:a + 200] += 60.0
    true_ac = 150.0 + offset
    amps = np.floor(true_ac / 114.0)
    frac = true_ac / 114.0 - amps
    w[a:b] = 114.0 * (amps + (rng.random(b - a) < frac))     # flickers between two ampere steps
    res[a:b] = 114.0
    return mate3.PowerSeries(t, w, res)


def test_a_change_of_measurement_source_is_not_a_device():
    series = _source_change_series()
    aligned = segment.align_sources(series)
    a, b = int(3600 / 2), int((3600 + 2400) / 2)
    assert np.mean(aligned.w[a:b]) == pytest.approx(150.0, abs=15)    # back at the shunt's level
    assert np.array_equal(aligned.w[:a], series.w[:a])                # fine samples untouched
    inv = profiles.inventory_from_dict({"devices": [
        {"id": "Charger", "sumo_class": "BatteryCharger", "states": {"charging": [80, 140]}},
        {"id": "Fridge", "sumo_class": "Refrigerator", "states": {"compressor": [50, 75]}}]}, PROFILES)
    res = disaggregate.recognize(segment.segment(series), inv, series.resolution_w)
    # Without the alignment the 110 W offset is taken for the charger, on for the whole run.
    assert not any(x.device.id == "Charger" for x in res.activities)
    assert all(x.end <= 3600 + 600 for x in res.activities if x.device.id == "Fridge")


def _coarse_series(fridge=True, seed=2):
    """Two hours of whole-ampere AC readings (114 W steps), as while a generator
    charges the battery: a 150 W base, and a 60 W fridge on for 17 minutes from
    the 50th minute with a 550 W start-up surge.  Each reading rounds to one of
    the two ampere steps around the true load, at random in proportion."""
    rng = np.random.default_rng(seed)
    t = np.arange(0, 7200, 2.0)
    true = np.full(len(t), 150.0) + rng.normal(0, 10, len(t))
    on, off = int(3000 / 2), int((3000 + 17 * 60) / 2)
    if fridge:
        true[on:off] += 60.0
    amps = np.floor(true / 114.0)
    w = 114.0 * (amps + (rng.random(len(t)) < true / 114.0 - amps))
    if fridge:
        w[on:on + 2] = 570.0
    return mate3.PowerSeries(t, w, np.full(len(t), 114.0)), on, off


def test_a_device_smaller_than_one_ampere_step_is_seen_in_coarse_readings():
    series, on, off = _coarse_series()
    segs = segment.segment(series)
    starts = [s.start for s in segs]
    # Before the one-minute split, the median filter kept the flicker and the
    # fridge was merged into one two-hour plateau.
    assert any(abs(x - series.t[on]) <= 4 for x in starts)            # placed at the surge
    assert any(abs(x - series.t[off]) <= 90 for x in starts)
    fridge_seg = next(s for s in segs if abs(s.start - series.t[on]) <= 4)
    assert fridge_seg.peak_w is not None
    inv = profiles.inventory_from_dict({"devices": [
        {"id": "Fridge", "sumo_class": "Refrigerator", "states": {"compressor": [50, 75]}}]}, PROFILES)
    res = disaggregate.recognize(segs, inv, series.resolution_w)
    hits = [a for a in res.activities if a.device.id == "Fridge"]
    assert len(hits) == 1 and abs(hits[0].start - series.t[on]) <= 4


@pytest.mark.parametrize("seed", range(5))
def test_flicker_alone_does_not_split_a_coarse_plateau(seed):
    series, _, _ = _coarse_series(fridge=False, seed=seed)
    assert len(segment.segment(series)) == 1


def _flat(t0, hours, w, res=5.0):
    return segment.Segment(t0, t0 + hours * 3600, w, 2.0, int(hours * 1800), res_w=res)


#: An always-on load stated higher than it draws (105 W in the middle of its
#: range, 95 W measured) and a 40 W screen that is on all day and off at night.
_DAY_INV = {"devices": [
    {"id": "Laptop", "sumo_class": "Modem", "always_on": True, "states": {"on": [60, 150]}},
    {"id": "Screen", "sumo_class": "Modem", "states": {"on": [30, 50]}}]}


def test_a_load_on_for_the_whole_window_is_found_with_the_days_baseline():
    inv = profiles.inventory_from_dict(_DAY_INV, PROFILES)
    window = [_flat(0, 3, 135.0)]                          # mid-afternoon: the screen is on throughout
    alone = disaggregate.recognize(window, inv, 5.0)
    # Within the window, 135 W is all baseline: the screen is never seen.
    assert alone.baseline[0] > 0 and not any(a.device.id == "Screen" for a in alone.activities)
    history = [_flat(-22 * 3600, 8, 95.0), _flat(-14 * 3600, 14, 135.0)]    # a night, then a day
    base = disaggregate.estimate_baseline(history, inv, 5.0)
    assert sum(base) / 2 == pytest.approx(95.0 - 105.0, abs=1.0)    # it draws less than stated
    seen = disaggregate.recognize(window, dataclasses.replace(inv, baseline_w=base), 5.0)
    assert any(a.device.id == "Screen" for a in seen.activities)


def test_the_baseline_correction_stops_at_the_bottom_of_the_stated_ranges():
    inv = profiles.inventory_from_dict(_DAY_INV, PROFILES)
    base = disaggregate.estimate_baseline([_flat(0, 24, 20.0)], inv, 5.0)    # far below 60 W
    assert sum(base) / 2 == pytest.approx(60.0 - 105.0, abs=1.0)


def _seg(t0, secs, w, peak=None):
    return segment.Segment(t0, t0 + secs, w, 2.0, max(1, int(secs / 2)), peak_w=peak, res_w=4.0)


_BRIEF_INV = {"devices": [
    {"id": "Charger", "sumo_class": "BatteryCharger", "states": {"charging": [50, 120]}},
    {"id": "Lights", "sumo_class": "LedBulb", "states": {"lit": [5, 80]}},
    {"id": "Pump", "sumo_class": "WellPump", "states": {"motor": [750, 1000]}},
    {"id": "Fridge", "sumo_class": "Refrigerator", "states": {"compressor": [50, 75]}}]}


def test_a_half_minute_motor_blip_is_an_unlisted_load_not_a_charger():
    # 29 Dec 2026, 12:49:38: +83 W for 33 s with a 610 W surge, back to the level after.
    inv = profiles.inventory_from_dict(_BRIEF_INV, PROFILES)
    segs = [_seg(0, 400, 225.0), _seg(400, 33, 308.0, peak=610.0), _seg(433, 600, 217.0)]
    res = disaggregate.recognize(segs, inv, 4.0)
    assert [(a.start, a.end) for a in res.unlisted] == [(400, 433)]
    assert not any(a.device.id == "Charger" for a in res.activities)
    assert len(res.segments) == 1                               # joined into one plateau


def test_a_brief_run_that_a_listed_device_explains_is_kept():
    inv = profiles.inventory_from_dict(_BRIEF_INV, PROFILES)
    segs = [_seg(0, 400, 140.0), _seg(400, 52, 1000.0, peak=4200.0), _seg(452, 600, 140.0)]
    res = disaggregate.recognize(segs, inv, 4.0)
    assert not res.unlisted and any(a.device.id == "Pump" for a in res.activities)


def test_a_start_up_spike_becomes_the_surge_of_the_plateau_after_it():
    inv = profiles.inventory_from_dict(_BRIEF_INV, PROFILES)
    segs = [_seg(0, 600, 95.0), _seg(600, 6, 390.0), _seg(606, 900, 157.0), _seg(1506, 600, 95.0)]
    kept, unlisted = disaggregate.brief_unlisted(segs, inv)
    assert not unlisted and len(kept) == 3
    assert kept[1].start == 600 and kept[1].mean_w == 157.0 and kept[1].peak_w == 390.0


def test_a_surge_missing_from_whole_amp_readings_does_not_count_against_a_motor():
    inv = profiles.inventory_from_dict({"devices": [
        {"id": "Pump", "sumo_class": "WellPump", "states": {"motor": [750, 1000]}, "peak_w": [3500, 5000]}]},
        PROFILES)
    rec = disaggregate.Recognizer(inv, 114.0)
    prev = segment.Segment(0, 600, 140.0, 50.0, 300, res_w=114.0)
    coarse = segment.Segment(600, 652, 990.0, 50.0, 26, res_w=114.0)
    fine = segment.Segment(600, 652, 990.0, 5.0, 26, res_w=4.0)
    assert rec.devs[0].profile.peak == (3500, 5000)
    assert rec._surge_fit(0, coarse, prev) is None                  # 2-second AC readings miss it
    assert rec._surge_fit(0, fine, prev) == "missing"               # the shunt would have shown it


def test_short_flickers_of_resolution_are_not_a_change_of_source():
    t = np.arange(0, 1200, 2.0)
    w = np.full(len(t), 200.0)
    res = np.full(len(t), 5.0)
    res[100:105] = 114.0                  # a few coarse samples among fine ones
    s = mate3.PowerSeries(t, w, res)
    assert segment.align_sources(s) is s
