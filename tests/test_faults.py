"""Tests for the demo's fault injection and control panel.  Run: python -m pytest tests"""

import copy
import csv
import json
import re
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from loadid import calibrate, profiles  # noqa: E402
from monitor import alerts, config, faults  # noqa: E402
from monitor.server import App  # noqa: E402
from monitor.sources import DemoSource  # noqa: E402
from monitor.store import Store  # noqa: E402

SITE = config.load(ROOT / "examples" / "site.json")
CATALOG = faults.load_catalog()
CODES = {}
with open(ROOT / "data" / "datastream_codes.csv", newline="") as fh:
    for row in csv.DictReader(fh):
        CODES[(row["table"], int(row["code"]))] = row
TABLES = {("FX", "error"): "FX_ERROR", ("Radian", "error"): "RADIAN_ERROR",
          ("FX", "warning"): "FX_WARNING", ("Radian", "warning"): "RADIAN_WARNING",
          ("FX", "cc_fault"): "CC_FAULT", ("Radian", "cc_fault"): "CC_FAULT",
          ("FX", "mode"): "INV_MODE", ("Radian", "mode"): "INV_MODE"}


def site(model="OutBackFXRInverter", generator=True):
    c = copy.deepcopy(SITE)
    c["equipment"]["inverters"][0]["model"] = model
    if not generator:
        c["equipment"]["generator"] = None
    return c


def codes_for(f, family):
    return f["codes"].get(family, f["codes"].get("all", []))


def run_with(fault_id, cfg, cause=None):
    """A three-minute demo with one fault active throughout; the alerts at its end."""
    st = Store(cfg)
    src = DemoSource(st, cfg, speed=0, hours=0.05, prefill_h=0, faults_per_day=0, start="12:00", soc0=60)
    src.engine.inject(fault_id, 0, cause=cause, minutes=1e9)
    src.run()
    info = {"seconds_since_data": 0 if st.records else 1e9, "records": st.records,
            "bad_checksums": st.bad_checksums}
    return st, alerts.evaluate(st.snapshot(), cfg, info, None)


def test_catalog_codes_and_sumo_attributes_match_the_code_table():
    ids = [f["id"] for f in CATALOG]
    assert len(ids) == len(set(ids))
    for f in CATALOG:
        assert f["causes"], f["id"]
        for family in ("FX", "Radian"):
            for c in codes_for(f, family):
                row = CODES[(TABLES[(family, c["field"])], c.get("bit", c.get("value")))]
                if f["sumo"] and row["sumo_attribute"]:
                    assert f["sumo"] in row["sumo_attribute"].split("|"), (f["id"], family, row)


def test_every_outback_fault_code_is_simulated():
    """Every error, warning and fault bit, and the error modes 90-92, for both inverter families."""
    for family, tables in (("FX", ("FX_ERROR", "FX_WARNING", "CC_FAULT")),
                           ("Radian", ("RADIAN_ERROR", "RADIAN_WARNING", "CC_FAULT"))):
        made = {(TABLES[(family, c["field"])], c.get("bit", c.get("value")))
                for f in CATALOG for c in codes_for(f, family)}
        wanted = {(t, code) for (t, code) in CODES if t in tables and code > 0}
        wanted |= {("INV_MODE", 90), ("INV_MODE", 91), ("INV_MODE", 92)}
        assert wanted <= made, (family, sorted(wanted - made))


@pytest.mark.skipif(not (Path.home() / "workspace" / "sumo").is_dir(), reason="needs a SUMO checkout")
def test_every_sumo_term_is_defined():
    defined = set()
    for p in list((Path.home() / "workspace" / "sumo").glob("*.kif")) + list((ROOT / "kif").glob("*.kif")):
        defined |= set(re.findall(r"^\((?:subclass|instance) ([A-Za-z0-9]+) ", p.read_text(errors="replace"), re.M))
    used = {f["sumo"] for f in CATALOG if f["sumo"]} | {t for f in CATALOG for c in f["causes"] for t in c["sumo"]}
    assert not used - defined


@pytest.mark.parametrize("fault_id", [f["id"] for f in CATALOG])
def test_each_fault_raises_its_alert(fault_id):
    f = next(x for x in CATALOG if x["id"] == fault_id)
    for model, family in (("OutBackFXRInverter", "FX"), ("OutBackRadianInverter", "Radian")):
        _, al = run_with(fault_id, site(model))
        titles = " | ".join(a["title"] for a in al)
        if f["id"] == "stream_lost":
            assert "No data" in titles
            continue
        if f["id"] == "stream_corrupt":
            assert "Corrupted records" in titles
            continue
        for c in codes_for(f, family):
            meaning = CODES[(TABLES[(family, c["field"])], c.get("bit", c.get("value")))]["meaning"]
            assert meaning in titles, (model, meaning, titles)


def test_fault_effects_change_the_system():
    st, _ = run_with("shorted_output", site())
    inv = st.snapshot()["devices"]["inverter:1"]
    assert inv["mode_name"] == "Inverter Off" and inv["legs"][0]["ac_out_v"] == 0
    st, _ = run_with("cc_high_voc", site())
    cc = st.snapshot()["devices"]["charge_controller:3"]
    assert cc["pv_v"] > 150 and cc["output_a"] == 0
    st, al = run_with("low_battery", site(), cause=2)            # the battery fire
    assert st.snapshot()["battery_temp_c"] >= 60
    assert any(a["id"] == "hot" for a in al)


def test_lasting_damage_outlives_the_fault():
    eng = faults.FaultEngine(SITE, faults_per_day=0)
    eng.inject("cc_fault_input", 0.0, cause=1, minutes=1)        # hail
    assert eng.effects()["pv_scale"] == 1.0
    eng.step(120.0)
    assert not eng.active and eng.effects()["pv_scale"] == pytest.approx(0.7)
    eng.clear(repair=True)
    assert eng.effects()["pv_scale"] == 1.0


def test_generator_faults_need_a_generator():
    eng = faults.FaultEngine(site(generator=False), faults_per_day=0)
    with pytest.raises(ValueError):
        eng.inject("ags_error", 0.0)
    cat = {f["id"]: f for f in eng.state(0)["catalog"]}
    assert cat["phase_loss"]["missing"] == ["generator"]
    assert not cat["low_battery"]["causes"][1]["possible"]       # out of fuel
    for _ in range(50):
        ev = eng.inject("low_battery", 0.0)
        assert ev["cause"] != 1


def test_random_faults_follow_rate_and_likelihood():
    eng = faults.FaultEngine(SITE, seed=3, faults_per_day=48)
    eng.configure(likelihood={f["id"]: "off" for f in CATALOG})
    eng.configure(likelihood={"fan_failure": "high"})
    t = 0.0
    for _ in range(86400):
        eng.step(t)
        t += 1
    starts = [e for e in eng.log if e["how"] == "at random"]
    assert starts and {e["fault"] for e in starts} == {"fan_failure"}
    eng.configure(faults_per_day=0)
    n = len(eng.log)
    for _ in range(20000):
        eng.step(t)
        t += 1
    assert len(eng.log) == n


def test_usage_intensity_scales_the_day():
    inv = profiles.inventory_from_dict(config.inventory_dict(SITE), profiles.load_profiles())
    rng = np.random.default_rng(1)
    assert calibrate.random_scenario(inv, rng, intensity=0)["events"] == []
    rng = np.random.default_rng(1)
    quiet = sum(len(calibrate.random_scenario(inv, rng, intensity=0.5)["events"]) for _ in range(20))
    busy = sum(len(calibrate.random_scenario(inv, rng, intensity=2.5)["events"]) for _ in range(20))
    assert busy > 3 * quiet


def test_control_panel_api(tmp_path):
    cfg_path = tmp_path / "site.json"
    cfg_path.write_text(json.dumps(SITE))
    st = Store(SITE)
    src = DemoSource(st, SITE, speed=0, hours=0.02, prefill_h=0, faults_per_day=0, start="12:00")
    src.run()
    app = App(SITE, cfg_path, st, analyzer=type("A", (), {"latest": lambda s: None, "error": None})(), source=src)
    out = app.sim_control({"action": "faults", "faults_per_day": 10, "likelihood": {"backfeed": "high"}})
    assert out["faults"]["faults_per_day"] == 10
    assert next(f for f in out["faults"]["catalog"] if f["id"] == "backfeed")["likelihood"] == "high"
    out = app.sim_control({"action": "inject", "fault": "fan_failure", "cause": 0})
    assert [a["fault"] for a in out["faults"]["active"]] == ["fan_failure"]
    out = app.sim_control({"action": "clear"})
    assert not out["faults"]["active"] and out["faults"]["log"][0]["ended_how"] == "cleared"
    out = app.sim_control({"action": "loads", "usage": 2.0, "disabled": ["KitchenOven", "Nonsense"]})
    assert out["usage"] == 2.0
    assert [d["id"] for d in out["devices"] if not d["enabled"]] == ["KitchenOven"]
    with pytest.raises(ValueError):
        app.sim_control({"action": "inject", "fault": "no_such_fault"})
    assert app.state()["source"]["simulated"] is True
