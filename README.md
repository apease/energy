# energy

Energy-system data and ontology work, starting with an OutBack MATE3 / MATE3s solar-plus-battery system:

- [MATE3_Data_Dictionary.md](MATE3_Data_Dictionary.md): every data field the MATE3 exposes (Modbus/SunSpec, Data Stream, SD logs, HTTP JSON), with its encoding and its SUMO mapping.
- [kif/EnergySystems.kif](kif/EnergySystems.kif): the SUMO extension that the mapping uses (units, devices, charge stages, inverter modes, faults, warnings).
- `data/`: the machine-readable dictionary (CSV/JSON). `reference/`: the generated register reference.

Rebuild the generated files after editing `tools/build_dictionary.py` or replacing a source:

    python3 tools/build_dictionary.py      # needs openpyxl

Validate the KIF against full SUMO (sigma-rs), with `$FULL` holding the `-f` flags for the files listed in `~/workspace/sumo/.github/full-sumo.txt`:

    sumo --db /tmp/energy.lmdb $FULL -f kif/EnergySystems.kif load
    sumo --db /tmp/energy.lmdb validate | grep -A6 EnergySystems

`sources/` holds the OutBack documents the dictionary is built from (section 1 of the dictionary).
