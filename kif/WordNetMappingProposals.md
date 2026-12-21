# WordNet-SUMO mapping changes proposed for `EnergySystems.kif`

These changes apply to `~/workspace/sumo/WordNetMappings/WordNetMappings30-noun.txt` when `EnergySystems.kif` is merged into SUMO. They have **not** been made, because the terms are not in the SUMO repository yet. Change only the final `&%Term[=+@]` token. In the mapping files, `@` maps a synset to an instance of the term (the form used for units), `=` means equivalent, and `+` means subsumed.

| Synset | Words | Gloss (abridged) | Current | Proposed | Why |
|---|---|---|---|---|---|
| 13637124 | ampere-hour | unit of charge equal to 3600 coulombs | `&%UnitOfMeasure@` | `&%AmpereHour@` | The new term is this exact unit. |
| 13727333 | watt-hour | unit of energy, one watt for one hour | `&%UnitOfMeasure@` | `&%WattHour@` | The new term is this exact unit. |
| 13645132 | volt-ampere, var | unit of electrical power in an AC circuit | `&%UnitOfMeasure@` | `&%VoltAmpere@` | The gloss describes apparent power. WordNet folds "var" into the same synset, though SUMO now separates `VoltAmpereReactive`. |
| 13645331 | kilovolt-ampere | 1000 volt-amperes | `&%KilovoltAmpere@` (dangling: the term was undefined) | no change | `EnergySystems.kif` now defines `KilovoltAmpere`, so the existing mapping resolves. |

## Checked, no change proposed

- **inverter** (03582959) is already `&%PowerInverter=`. `InverterCharger` is narrower and has no synset of its own.
- **charger / battery charger** (03008976) is already `&%Charger=`. `SolarChargeController` and `MPPTChargeController` have no synsets.
- **solar array / solar panel** (04257790) is mapped `&%SolarPanel=`. WordNet treats "solar array" as a synonym of "solar panel", with a gloss that fits a single panel ("a large array of connected solar cells"), so I did not move it to `PhotovoltaicArray`.
- **shunt** (04211001, "a conductor having low resistance in parallel with another device to divert a fraction of the current") is mapped `&%ElectricalCircuit+`. The gloss is broader than `CurrentShunt` (a metering shunt), so `CurrentShunt` cannot be used. `&%ResistorElement+` would be a closer parent, but that is a change to an existing term and is outside this file's scope.
- **monitor** (03781787, equipment that "keeps track of the operation of a system") is mapped `&%Device+`. `BatteryMonitor` is narrower, so no change.
- **generator** (03433877) is `&%Generator=`. WordNet has no engine-generator or genset synset.
- No synsets exist for state of charge, charge controller, photovoltaic array, equalization (in the battery sense), or the inverter modes and faults.

## Input-mode terms (added later)

WordNet 3.0 has no synsets for uninterruptible power supply, mini grid, backup power or grid-tie (checked by word and gloss), so the input-mode terms in section 6 of the KIF file need no mapping changes.
