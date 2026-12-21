"""Tests for the loadid recognizer.  Run: python -m pytest tests"""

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
