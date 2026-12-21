# energy

Energy-system data and ontology work, starting with an OutBack MATE3 / MATE3s solar-plus-battery system:

- [MATE3_Data_Dictionary.md](MATE3_Data_Dictionary.md): every data field the MATE3 exposes (Modbus/SunSpec, Data Stream, SD logs, HTTP JSON), with its encoding and its SUMO mapping.
- [kif/EnergySystems.kif](kif/EnergySystems.kif): the SUMO extension that the mapping uses (units, devices, charge stages, inverter modes, faults, warnings).
- [kif/ApplianceLoadProfiles.kif](kif/ApplianceLoadProfiles.kif): typical power usage profiles of 53 household device classes, generated from `data/appliance_load_profiles.json` by `tools/build_load_profiles.py`.
- [loadid/](loadid/README.md): a Python recognizer that guesses which devices are running from the MATE3's load power and states the result in SUO-KIF.
- [monitor/](monitor/README.md): a browser dashboard for the system: state of charge, solar, generator, battery and load power, the devices `loadid` estimates are running, and alerts. Try it with `python3 -m monitor --config examples/site.json --demo` and open http://127.0.0.1:8080/.
- `data/`: the machine-readable dictionary (CSV/JSON) and the appliance profiles. `reference/`: the generated register reference. `examples/`: a sample inventory, scenario and calibration.
- [PowerCurves.txt](PowerCurves.txt): notes on household appliance power curves, a source for the profiles.

Rebuild the generated files after editing `tools/build_dictionary.py` or replacing a source:

    python3 tools/build_dictionary.py      # needs openpyxl

Validate the KIF against full SUMO (sigma-rs), with `$FULL` holding the `-f` flags for the files listed in `~/workspace/sumo/.github/full-sumo.txt`:

    sumo --db /tmp/energy.lmdb $FULL -f kif/EnergySystems.kif -f kif/ApplianceLoadProfiles.kif load
    sumo --db /tmp/energy.lmdb validate | grep -A6 EnergySystems

Regenerate the appliance profile facts after editing the JSON, and run the recognizer's tests:

    python3 tools/build_load_profiles.py
    python3 -m pytest tests

`sources/` holds the OutBack documents the dictionary is built from (section 1 of the dictionary).
