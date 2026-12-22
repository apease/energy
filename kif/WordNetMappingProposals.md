# WordNet-SUMO mapping changes proposed for `EnergySystems.kif`

These changes apply to `~/workspace/sumo/WordNetMappings/WordNetMappings30-noun.txt` when `EnergySystems.kif` is merged into SUMO. They have **not** been made, because the terms are not in the SUMO repository yet. Change only the final `&%Term[=+@]` token. In the mapping files, `@` maps a synset to an instance of the term (the form used for units), `=` means equivalent, and `+` means subsumed.

| Synset | Words | Gloss (abridged) | Current | Proposed | Why |
|---|---|---|---|---|---|
| 13637124 | ampere-hour | unit of charge equal to 3600 coulombs | `&%UnitOfMeasure@` | `&%AmpereHour@` | The new term is this exact unit. |
| 13727333 | watt-hour | unit of energy, one watt for one hour | `&%UnitOfMeasure@` | `&%WattHour@` | The new term is this exact unit. |
| 13645132 | volt-ampere, var | unit of electrical power in an AC circuit | `&%UnitOfMeasure@` | `&%VoltAmpere@` | The gloss describes apparent power. WordNet folds "var" into the same synset, though SUMO now separates `VoltAmpereReactive`. |
| 13645331 | kilovolt-ampere | 1000 volt-amperes | `&%KilovoltAmpere@` (dangling: the term was undefined) | no change | `EnergySystems.kif` now defines `KilovoltAmpere`, so the existing mapping resolves. |
| 03651388 | lead-acid battery, lead-acid accumulator | battery with lead electrodes in dilute sulfuric acid, cells of about 2 volts | `&%Device+` | `&%LeadAcidBattery=` | The new term is exactly this battery type. |
| 02961225 | car battery, automobile battery | a lead-acid storage battery in a motor vehicle | `&%Device+` | `&%LeadAcidBattery+` | The gloss makes it a kind of lead-acid battery. |
| 02991048 | cell, electric cell | a device that delivers an electric current as the result of a chemical reaction | `&%EngineeringComponent+` | `&%BatteryCell=` | The new term is exactly this. |
| 04540761 | voltaic cell, galvanic cell, primary cell | an electric cell that cannot be recharged | `&%EngineeringComponent+` | `&%BatteryCell+` | A kind of battery cell. |
| 03509608 | heat pump | apparatus that extracts heat from a liquid at a higher temperature than its surroundings | `&%Machine+` | `&%HeatPump=` | The new term is this device. |
| 04354487 | sump pump | a suction pump for removing liquid from a sump | `&%Device+` | `&%SumpPump=` | The new term is this device. |
| 04442441 | toaster oven | a small electric oven for toasting or warming food | `&%Device+` | `&%ToasterOven=` | The new term is this device. |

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

## Battery-chemistry terms (added later)

- **storage battery / accumulator** (04328329) is mapped `&%Device+`; `&%RechargeableBattery=` would fit, but that term is in Cars.kif, outside this file's scope.
- **nicad** (03823312) and **nickel-iron battery** (03823673) have no new terms.
- WordNet has no synsets for lithium-ion, LiFePO4, AGM, gel or VRLA batteries, or for equalization.
- No synsets exist for battery management system, state of health, cell balancing or contactor.

## Load-profile terms (added later)

- **water heater** (04560113) stays `&%WaterHeater=`; `ElectricWaterHeater` is narrower.
- **air conditioner** (02686379) stays `&%AirConditioner=`; `CentralAirConditioner` and `WindowAirConditioner` are narrower.
- **electric heater** and **space heater** stay `&%RoomHeater+`; **blower** (a device producing a current of air) stays `&%Aerator+`, broader than `FurnaceBlower`.
- WordNet has no synsets for dehumidifier, well pump, pool pump, EV charger, or load profiles.

## Fault-cause terms (section 12, added later)

Checked by word and gloss for `InternalInverterFault`, `GeneratorStartFault`, `FaultInputActiveFault`, and the relations `faultCausedBy`, `typicalFaultCause`, `acOutputConductor`, `communicationCable`, `temperatureSensorCable`, `faultInputDevice` and `generatorStartCommanded`. No mapping changes are proposed:

- **fault** (07422244, "(electronics) equipment failure attributable to some defect in a circuit (loose connection or insulation failure or short circuit etc.)") is `&%NormativeAttribute+`. None of the new faults is this broad, and `PowerSystemFaultAttribute` covers only power-system devices, so the synset is not subsumed by any of them.
- **engine failure** (07421669, "engine does not run") is `&%NormativeAttribute+`. `GeneratorStartFault` is narrower: it is about a generator that does not start when its automatic start calls for it. A broader synset cannot map to a narrower term with `+`.
- **power outage / power failure** (07422036) and **blackout** (07422506) are about the supply of power failing, which the new terms do not cover.
- WordNet has no synsets for an arc-fault detector, rapid shutdown, a fault input, AGS, or backfeed.

Outside this file's scope, for the SUMO repository: **short circuit** (noun 04204755) is mapped `&%ElectricalCircuit+`, and **short-circuit / short** (verb 01618884, "create a short circuit in") is mapped `&%Damaging+`. `ShortCircuit` in `ElectricalEngineering.kif` would fit both, as `&%ShortCircuit=` for the noun and `&%ShortCircuit+` for the verb.
