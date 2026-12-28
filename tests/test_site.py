"""Tests for SUO-KIF site descriptions and their checks against the MATE3 stream."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from monitor import config, sitecheck, sitekif  # noqa: E402
from monitor.server import App, load_site  # noqa: E402
from monitor.store import Store  # noqa: E402
from loadid import profiles  # noqa: E402
from test_monitor import cc, fndc, fx  # noqa: E402

SITE_JSON = ROOT / "examples" / "site.json"
SITE_KIF = (ROOT / "examples" / "site.kif").read_text()
CONFLICTS_KIF = (ROOT / "examples" / "site_conflicts.kif").read_text()


def test_example_description_matches_the_json_list():
    sd = sitekif.read_site(SITE_KIF)
    assert [i for i in sd.issues if i["severity"] in ("error", "warning")] == []
    want = json.loads(SITE_JSON.read_text())
    eq = sd.equipment
    assert eq["inverters"][0]["port"] == 1 and eq["inverters"][0]["rated_w"] == 3000
    assert eq["inverters"][0]["ac_input"] == "generator"
    assert eq["battery"]["chemistry"] == "LithiumIronPhosphateBattery" and eq["battery"]["cells_in_series"] == 16
    assert eq["battery_monitor"]["shunts"] == want["equipment"]["battery_monitor"]["shunts"]
    assert eq["pv_arrays"][0] == {"id": "RoofArray", "panels": 12, "panel_w": 400.0, "controller": "FM80"}
    assert {d["id"]: d.get("states") for d in sd.loads} == {d["id"]: d.get("states") for d in want["loads"]}
    # Every value can be traced to its statement.
    assert sd.cite("FXR1", "rated_w")[0]["text"] == "(ratedContinuousPower FXR1 (MeasureFn 3000 Watt))"


def _titles(text):
    return [i["title"] for i in sitekif.read_site(text).issues]


def test_statement_problems_are_reported():
    assert "Unclosed statement" in _titles("(instance A OutBackFLEXmax")
    assert "HUB port out of range" in _titles("(instance A OutBackFLEXmax) (hubPort A 12)")
    assert "Two devices on HUB port 3" in _titles(
        "(instance A OutBackFLEXmax) (hubPort A 3) (instance B OutBackFXRInverter) (hubPort B 3)")
    assert "Cells and voltage of B1 disagree" in _titles(
        "(instance B1 LithiumIronPhosphateBattery) (nominalVoltage B1 (MeasureFn 48 Volt)) (cellsInSeries B1 8)")
    assert 'Refrigerator has no state "humming"' in _titles(
        '(instance F Refrigerator) (electricalLoadOf F S) (statePowerRange F "humming" 1 2)')
    assert "The rating of A1 does not add up" in _titles(
        "(instance A1 PhotovoltaicArray) (panelCount A1 10) (panelRatedPower A1 (MeasureFn 400 Watt)) "
        "(ratedContinuousPower A1 (MeasureFn 5000 Watt))")
    assert "ratedContinuousPower takes 2 arguments" in _titles("(ratedContinuousPower X)")
    sd = sitekif.read_site("(instance Shed1 GardenShed) (documentation X EnglishWrittenLanguage \"x\")")
    assert sd.unused and "GardenShed" in sd.unused[0]["why"]


def _stream(cfg):
    st = Store(cfg)
    for t in range(0, 130):
        st.add(t, fx(port=1, inv=5, batt=528))
        st.add(t, cc(out=10, pv=8, pvv=140, batt=528))
        st.add(t, fndc(a=-123, b=105, batt=528))
    return st


def _site_cfg(text):
    sd = sitekif.read_site(text)
    merged, _ = sitekif.apply(json.loads(SITE_JSON.read_text()), sd)
    return config.normalize(merged), sd


def test_a_correct_description_has_no_conflicts():
    cfg, sd = _site_cfg(SITE_KIF)
    assert sitecheck.check(cfg, _stream(cfg), sd) == []


def test_wrong_statements_conflict_with_the_stream():
    cfg, sd = _site_cfg(CONFLICTS_KIF)
    found = {c["id"]: c for c in sitecheck.check(cfg, _stream(cfg), sd)}
    assert {"conflict:FXR1:model", "conflict:FM80:missing", "conflict:port3:undeclared",
            "conflict:battery:nominal", "conflict:FNDC:A:ccsign"} <= set(found)
    model = found["conflict:FXR1:model"]
    assert model["observed"] == "(reportsOnHubPort MATE3 1 OutBackFXRInverter)"
    assert [s["text"] for s in model["statements"]] == ["(instance FXR1 OutBackRadianInverter)", "(hubPort FXR1 1)"]
    assert "48 V" in found["conflict:battery:nominal"]["detail"]


def test_observations_as_kif():
    cfg, sd = _site_cfg(SITE_KIF)
    kif = sitecheck.observed_kif(cfg, _stream(cfg))
    assert "(reportsOnHubPort MATE3 1 OutBackFXRInverter)" in kif and "(measure Bank1 (MeasureFn 52.8 Volt))" in kif


def test_saving_statements_from_the_editor(tmp_path):
    cfg_path = tmp_path / "site.json"
    cfg_path.write_text(SITE_JSON.read_text())
    kif_path = tmp_path / "site.kif"
    kif_path.write_text(SITE_KIF)
    cfg, sd, notes = load_site(cfg_path, kif_path)

    class Stub:
        def set_config(self, c):
            self.cfg = c

    app = App(cfg, cfg_path, Store(cfg), Stub(), None, sd, notes, kif_path)
    bad = SITE_KIF + "\n(hubPort FNDC 12)\n"
    out = app.save_site_kif(bad, dry_run=True)
    assert out["applied"] is False and kif_path.read_text() == SITE_KIF
    out = app.save_site_kif(bad)
    assert out["ok"] is False and kif_path.read_text() == SITE_KIF          # errors block saving
    better = SITE_KIF.replace("(ratedContinuousPower FXR1 (MeasureFn 3000 Watt))",
                              "(ratedContinuousPower FXR1 (MeasureFn 2000 Watt))")
    out = app.save_site_kif(better)
    assert out["applied"] and "2000 Watt" in kif_path.read_text()
    assert app.cfg["equipment"]["inverters"][0]["rated_w"] == 2000


BATTERY_SHUNT_KIF = SITE_KIF.replace('(shuntChannelMeasures FNDC "A" FXR1)', '(shuntChannelMeasures FNDC "A" Bank1)') \
                            .replace('(shuntChannelMeasures FNDC "B" FM80)\n', "")


@pytest.mark.parametrize("shunt_a, verdict", [
    (74, None),                                         # 20.5 A in - 13.1 A to the inverter: the battery
    (205, "charge controllers"),                        # just the controller's output
    (-131, "inverter"),                                 # just the inverter's draw
    (-74, "battery, wired the wrong way round"),
])
def test_a_shunt_described_on_the_battery_cable(shunt_a, verdict):
    cfg, sd = _site_cfg(BATTERY_SHUNT_KIF)
    assert cfg["equipment"]["battery_monitor"]["shunts"]["A"] == "battery"
    st = Store(cfg)
    for t in range(0, 130):
        st.add(t, fx(port=1, inv=5, batt=528))          # 600 W AC: about 13.1 A from the battery
        st.add(t, cc(out=20, batt=528))                 # 20.5 A from the array
        st.add(t, fndc(a=shunt_a, b=0, batt=528))
    found = [c for c in sitecheck.check(cfg, st, sd) if c["id"] == "conflict:FNDC:A:batteryfit"]
    if verdict is None:
        assert found == []
    else:
        assert found and found[0]["title"] == f"Shunt A reads like the {verdict}, not the battery"


def test_charge_settings_are_checked_against_the_battery():
    text = SITE_KIF + """
(chargeStageTargetVoltage FM80 AbsorbChargeStage (MeasureFn 54.8 Volt))
(chargeStageTargetVoltage FXR1 AbsorbChargeStage (MeasureFn 57.6 Volt))
(chargeStageTargetVoltage FXR1 FloatChargeStage (MeasureFn 55.2 Volt))
(chargeStageTargetVoltage FXR1 EqualizeChargeStage (MeasureFn 56.4 Volt))
(lowBatteryCutOutVoltage FXR1 (MeasureFn 50.0 Volt))
(lowBatteryCutInVoltage FXR1 (MeasureFn 51.2 Volt))
(highBatteryCutOutVoltage FXR1 (MeasureFn 60.0 Volt))
"""
    sd = sitekif.read_site(text)
    titles = {i["title"]: i for i in sd.issues}
    assert "FM80's absorb voltage is low for Lithium Iron Phosphate" in titles      # 3.425 V per cell
    assert not any(t.startswith("FXR1's absorb") or t.startswith("FXR1's float") for t in titles)
    assert titles["FXR1 has an equalize setting"]["severity"] == "info"
    assert "FXR1 cuts out above the battery's maximum" in titles                       # 60 V > 16 x 3.65 V
    inv = sd.equipment["inverters"][0]
    assert inv["targets"] == {"absorb": 57.6, "float": 55.2, "equalize": 56.4} and inv["low_cutout_v"] == 50.0


def test_high_battery_cut_in_and_rebulk_are_checked():
    good = SITE_KIF + """
(highBatteryCutOutVoltage FXR1 (MeasureFn 58.0 Volt))
(highBatteryCutInVoltage FXR1 (MeasureFn 56.8 Volt))
(chargeStageTargetVoltage FM80 FloatChargeStage (MeasureFn 54.4 Volt))
(rebulkVoltage FM80 (MeasureFn 52.0 Volt))
"""
    sd = sitekif.read_site(good)
    assert not [i for i in sd.issues if i["severity"] == "error"]
    assert sd.equipment["inverters"][0]["high_cutin_v"] == 56.8
    assert sd.equipment["charge_controllers"][0]["rebulk_v"] == 52.0
    bad = good.replace("(MeasureFn 56.8 Volt)", "(MeasureFn 59.0 Volt)").replace(
        "(rebulkVoltage FM80 (MeasureFn 52.0 Volt))", "(rebulkVoltage FM80 (MeasureFn 55.0 Volt))")
    titles = {i["title"] for i in sitekif.read_site(bad).issues}
    assert "FXR1's high-battery cut-in is above its cut-out" in titles
    assert "FM80's rebulk voltage is not below its float voltage" in titles


def test_peak_power_and_state_duration_are_read():
    sd = sitekif.read_site('(instance F Refrigerator) (electricalLoadOf F S) (statePowerRange F "compressor" 50 75) '
                           '(peakPowerRange F 500 650) (stateDurationRange F "compressor" 12 20)')
    f = next(l for l in sd.loads if l["id"] == "F")
    assert f["peak_w"] == [500, 650] and f["durations_s"] == {"compressor": [720, 1200]}
    assert not [i for i in sd.issues if i["severity"] == "error"]
    assert "Peak power range upside down" in _titles("(instance F Refrigerator) (electricalLoadOf F S) "
                                                     "(peakPowerRange F 650 500)")
    assert 'Refrigerator has no state "humming"' in _titles(
        '(instance F Refrigerator) (electricalLoadOf F S) (stateDurationRange F "humming" 1 2)')
    assert "Duration range upside down or negative" in _titles(
        '(instance F Refrigerator) (electricalLoadOf F S) (stateDurationRange F "compressor" 20 12)')


def test_an_always_on_load_profile_is_read():
    sd = sitekif.read_site("(instance L PortablePersonalComputer) (electricalLoadOf L S) "
                           "(loadProfile L AlwaysOnBaselineLoadProfile) "
                           "(instance P MobilePhoneCharger) (electricalLoadOf P S)")
    loads = {l["id"]: l for l in sd.loads}
    assert loads["L"].get("always_on") is True and "always_on" not in loads["P"]
    inv = profiles.inventory_from_dict({"devices": sd.loads}, profiles.load_profiles())
    assert [d.profile.always_on for d in inv.devices] == [True, False]


def test_a_load_without_a_class_profile_stands_on_its_own_power_range():
    sd = sitekif.read_site("(instance M Modem) (electricalLoadOf M S) "
                           "(loadProfile M AlwaysOnBaselineLoadProfile) (statePowerRange M \"on\" 20 45) "
                           "(instance Q Modem) (electricalLoadOf Q S)")
    titles = [i["title"] for i in sd.issues]
    assert "M is known from its own statements" in titles
    assert "No power profile for Modem" in titles                  # Q gives no power
    assert [l["id"] for l in sd.loads] == ["M"]
    inv = profiles.inventory_from_dict({"devices": sd.loads}, profiles.load_profiles())
    p = inv.devices[0].profile
    assert p.always_on and [(s.name, s.lo, s.hi) for s in p.states] == [("on", 20.0, 45.0)]
    with pytest.raises(ValueError):
        profiles.inventory_from_dict({"devices": [{"id": "Q", "sumo_class": "Modem"}]}, profiles.load_profiles())
