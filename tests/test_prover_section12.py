"""Prover tests for kif/EnergySystems.kif section 12 (causes of faults and warnings).

They need the sigma-rs `sumo` CLI (2.4.5 or later), Vampire on PATH, the
SigmaKEE configuration that `sumo -c` reads, and a SUMO checkout with
ElectricalEngineering.kif.  They take about 18 minutes, so they run only when
asked:

    SUMO_PROVER_TESTS=1 python -m pytest tests/test_prover_section12.py

SUMO_DIR names the SUMO checkout (default ~/workspace/sumo).

Since sumo 2.4.5 every translated rule is guarded by the types its relations
declare: a rule about (faultCausedBy ?D ?F ?P) fires only when ?D is provably a
Device, ?F a DeviceStateAttribute and ?P a Process.  Universally quantified
conjectures therefore state those types, and tests whose instances reach their
type through a long subclass chain (Chewing is a BodyMotion, a Motion, then a
Process) get a longer timeout.  Each "Timeout" case is a negative control: the
conclusion must not follow.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SUMO_DIR = Path(os.environ.get("SUMO_DIR", Path.home() / "workspace" / "sumo"))

pytestmark = pytest.mark.skipif(
    os.environ.get("SUMO_PROVER_TESTS") != "1" or shutil.which("sumo") is None,
    reason="set SUMO_PROVER_TESTS=1 and put sumo on PATH to run the prover tests")

INV = "(instance Inv1 OutBackFXRInverter)"
SHORT = ["(instance S1 ShortCircuit)", "(path S1 W1)", "(instance W1 Wire)", INV, "(acOutputConductor Inv1 W1)"]
RAT = SHORT + ["(deviceState Inv1 ShortedOutputFault)", "(instance C1 Chewing)", "(agent C1 R1)",
               "(instance R1 Rat)", "(patient C1 W1)"]
GENSET_ON_OUTPUT = [INV, "(instance G2 EngineGenerator)", "(deviceState G2 DeviceOn)", "(instance W1 Wire)",
                    "(connected G2 W1)", "(acOutputConductor Inv1 W1)", "(not (equal G2 Inv1))"]

# (name, expected result, conjecture, facts told, timeout in seconds)
CASES = [
    ("short on output meets the shorted-output criterion", "Proved",
     "(faultCriterionMet Inv1 ShortedOutputFault)", SHORT, 30),
    ("negative: short through another wire", "Timeout",
     "(faultCriterionMet Inv1 ShortedOutputFault)",
     ["(instance S1 ShortCircuit)", "(path S1 W2)", "(instance W1 Wire)", INV, "(acOutputConductor Inv1 W1)"], 30),
    ("rat chewing that caused the short is a cause", "Proved",
     "(faultCausedBy Inv1 ShortedOutputFault C1)", RAT + ["(causes C1 S1)"], 120),
    ("negative: chewing that did not cause the short", "Timeout",
     "(faultCausedBy Inv1 ShortedOutputFault C1)", RAT, 30),
    ("a caused fault means not inverting", "Proved",
     "(not (deviceState Inv1 InvertingMode))",
     [INV, "(faultCausedBy Inv1 ShortedOutputFault S1)", "(instance S1 ShortCircuit)"], 30),
    ("short through the sensor cable gives the sensor fault", "Proved",
     "(deviceState CC1 ShortedBatteryTemperatureSensorFault)",
     ["(instance CC1 OutBackFLEXmax)", "(instance K1 Cable)", "(temperatureSensorCable CC1 K1)",
      "(instance S2 ShortCircuit)", "(path S2 K1)"], 30),
    ("damaged communication cable gives the communication warning", "Proved",
     "(deviceState Inv1 CommunicationErrorWarning)",
     [INV, "(instance K2 Cable)", "(communicationCable Inv1 K2)", "(attribute K2 DeviceDamaged)"], 30),
    ("negative: undamaged communication cable", "Timeout",
     "(deviceState Inv1 CommunicationErrorWarning)",
     [INV, "(instance K2 Cable)", "(communicationCable Inv1 K2)"], 30),
    ("AGS calling a damaged generator meets the start-fault criterion", "Proved",
     "(faultCriterionMet A1 GeneratorStartFault)",
     ["(instance A1 AutomaticGeneratorStartController)", "(instance G1 EngineGenerator)",
      "(generatorStartCommanded A1 G1)", "(attribute G1 DeviceDamaged)"], 30),
    ("negative: AGS calling a running generator", "Timeout",
     "(faultCriterionMet A1 GeneratorStartFault)",
     ["(instance A1 AutomaticGeneratorStartController)", "(instance G1 EngineGenerator)",
      "(generatorStartCommanded A1 G1)", "(deviceState G1 DeviceOn)"], 30),
    ("a damaged generator does not run", "Proved",
     "(not (deviceState G1 DeviceOn))",
     ["(instance G1 EngineGenerator)", "(attribute G1 DeviceDamaged)"], 30),
    ("a running generator wired into the output supplies it", "Proved",
     "(acOutputSuppliedBy Inv1 G2)", GENSET_ON_OUTPUT, 30),
    ("... and meets the backfeed criterion", "Proved",
     "(faultCriterionMet Inv1 ACBackfeedFault)", GENSET_ON_OUTPUT + ["(not (deviceState Inv1 ACInputInUse))"], 30),
    ("a device on the fault input gives the fault-input fault", "Proved",
     "(deviceState CC1 FaultInputActiveFault)",
     ["(instance CC1 OutBackFLEXmax)", "(instance X1 SafetyDevice)", "(faultInputDevice CC1 X1)",
      "(deviceState X1 DeviceOn)"], 30),
    ("the fault-input fault means the silent stage", "Proved",
     "(deviceState CC1 SilentChargeStage)",
     ["(instance CC1 OutBackFLEXmax)", "(deviceState CC1 FaultInputActiveFault)"], 30),
    ("the fault-input fault on a non-controller is inconsistent", "Proved",
     "(not (deviceState Inv1 FaultInputActiveFault))", [INV, "(not (instance Inv1 SolarChargeController))"], 30),
    ("a damaged inverter is in the internal fault", "Proved",
     "(deviceState Inv1 InternalInverterFault)", [INV, "(attribute Inv1 DeviceDamaged)"], 30),
    ("a damaged inverter does not invert", "Proved",
     "(not (deviceState Inv1 InvertingMode))", [INV, "(attribute Inv1 DeviceDamaged)"], 30),
    ("a battery fire puts its BMS in over-temperature protection", "Proved",
     "(deviceState BMS1 OverTemperatureProtection)",
     ["(instance B1 LithiumIronPhosphateBattery)", "(instance BMS1 BatteryManagementSystem)",
      "(managedBattery BMS1 B1)", "(instance F1 Fire)", "(patient F1 B1)"], 30),
    ("heating is a cause of the over-temperature fault", "Proved",
     "(faultCausedBy Inv1 OverTemperatureFault H1)",
     [INV, "(deviceState Inv1 OverTemperatureFault)", "(instance H1 Heating)", "(patient H1 Inv1)"], 30),
    ("a forest fire that caused the heating is a cause too", "Proved",
     "(faultCausedBy Inv1 OverTemperatureFault FF1)",
     [INV, "(deviceState Inv1 OverTemperatureFault)", "(instance H1 Heating)", "(patient H1 Inv1)",
      "(instance FF1 ForestFire)", "(causes FF1 H1)"], 60),
    ("a stacked inverter with a damaged cable meets the stacking criterion", "Proved",
     "(faultCriterionMet Inv1 StackingFault)",
     [INV, "(instance Inv2 OutBackFXRInverter)", "(stackedWith Inv1 Inv2)", "(instance K2 Cable)",
      "(communicationCable Inv1 K2)", "(attribute K2 DeviceDamaged)"], 30),
    ("a typical cause of a non-fault state is inconsistent", "Proved",
     "(not (typicalFaultCause Chewing BulkChargeStage))",
     ["(not (instance BulkChargeStage PowerSystemFaultAttribute))",
      "(not (instance BulkChargeStage PowerSystemWarningAttribute))"], 30),
    ("every well-typed caused fault is in force", "Proved",
     "(forall (?D ?F ?P) (=> (and (instance ?D Device) (instance ?F DeviceStateAttribute)"
     " (instance ?P Process) (faultCausedBy ?D ?F ?P)) (deviceState ?D ?F)))", [], 30),
]


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    path = tmp_path_factory.mktemp("prover") / "kb.lmdb"
    subprocess.run(["sumo", "--ugly", "-q", "-c", "--db", str(path),
                    "-f", str(SUMO_DIR / "ElectricalEngineering.kif"),
                    "-f", str(ROOT / "kif" / "EnergySystems.kif"), "load"],
                   check=True, capture_output=True, text=True)
    return path


def ask(db, conjecture, facts, timeout):
    cmd = ["sumo", "--ugly", "-q", "--db", str(db), "ask", "--backend", "subprocess",
           "--timeout", str(timeout)]
    for f in facts:
        cmd += ["-t", f]
    proc = subprocess.run(cmd + [conjecture], capture_output=True, text=True, timeout=timeout + 120)
    out = proc.stdout + proc.stderr
    for line in out.splitlines():
        if line.startswith("Result: "):
            return line[len("Result: "):].strip(), out
    return "?", out


@pytest.mark.parametrize("name,expected,conjecture,facts,timeout", CASES, ids=[c[0] for c in CASES])
def test_section12(db, name, expected, conjecture, facts, timeout):
    # One query at a time: concurrent sumo processes on one database run out
    # of LMDB reader slots (MDB_READERS_FULL).
    got, out = ask(db, conjecture, facts, timeout)
    assert got == expected, out[-2000:]
    if expected == "Proved":
        # A proof must use this file, or it may come from an inconsistent KB.
        assert "EnergySystems.kif" in out, out[-2000:]
