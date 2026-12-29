# loadid: which devices are running?

`loadid` reads the AC load power that an OutBack MATE3 reports and makes a best guess at which household devices are running at each moment. It states that guess as SUO-KIF facts that sigma-rs can reason with.

It works from three things:

- **Device power profiles:** `data/appliance_load_profiles.json`, covering 53 SUMO device classes. For each class it gives the shape of its power curve, its operating states with their power and duration ranges, and its standby power, start-up surge and sources. `tools/build_load_profiles.py` turns the same file into `kif/ApplianceLoadProfiles.kif`.
- **A site inventory:** the devices that could be drawing power at your site. Each entry is a device ID and its SUMO class, optionally with that device's own rated or measured power (`examples/inventory.json`).
- **MATE3 data:** SD-card logs, a capture of the UDP Data Stream, or any `timestamp,watts` CSV.

## Running it

```bash
cd ~/workspace/energy
# Run once per inventory: simulate 10 random days to calibrate confidences (about 4 minutes)
python -m loadid calibrate --inventory examples/inventory.json --out examples/calibration.json
# Analyse SD-card logs (Excel mode), writing SUO-KIF and a JSON timeline
python -m loadid analyze /media/sdcard/*.CSV --inventory examples/inventory.json \
    --calibration examples/calibration.json --kif today.kif --json today.json
# Record the live Data Stream (set the MATE3's Data Stream target to this machine and port)
python -m loadid listen --port 57027 --out stream.tsv
python -m loadid analyze stream.tsv --inventory examples/inventory.json --kif live.kif
# With a FLEXnet DC whose shunt A is on the inverter's battery cable (or put
# "dc_shunt": {"shunt": "A", "measures": "inverter"} in the inventory)
python -m loadid analyze /media/sdcard/*.CSV --inventory examples/inventory.json --dc-shunt A --kif today.kif
# Simulate a day from a scenario, analyse it, and score the result against the known truth
# (add --fndc to simulate the FLEXnet DC as well)
python -m loadid simulate --inventory examples/inventory.json --scenario examples/scenario.json \
    --calibration examples/calibration.json
```

`python -m pytest tests` runs the tests. The package needs numpy, and Python 3.9 or newer.

## How it works

1. **Load power** (`mate3.py`). For each FX or FXR inverter, and for each leg of a Radian, the load current is inverter current plus buy current minus charger current. Multiplying it by the AC output voltage gives power, which is summed over inverters and legs. For a 230 V FX unit (misc bit 1) the parser doubles the voltages and halves the currents, as OutBack's decoding table specifies. Records with a bad checksum are dropped.
   - **FLEXnet DC input (optional).** The FN-DC reports shunt currents in tenths of an amp, about 5 W at 48 V. Name the shunt on the inverter's battery cable with `--dc-shunt A` (or B or C). If the shunt carries the whole battery's current, use `battery:A`, and the charge controllers' output current is added back. The inverter's DC draw is the shunt current times the battery voltage, and AC load is modelled as efficiency × DC draw + offset, where the offset accounts for the inverter's own idle use.

     The tool fits efficiency and offset by least squares against the coarse AC-side load, using every sample where the inverter is only inverting, so no nameplate figures are needed. The analysis notes report the fitted line; a simulation recovered 0.94 × DC − 38 W against a true 0.93 × DC − 28 W. The fine values replace the coarse ones on inverting-only samples. While grid or generator power passes through to the loads, the DC side can't see them, so those samples keep the AC value. Each sample carries its own resolution, which the later stages use.
2. **Plateaus** (`segment.py`). A median filter removes rounding flicker and single-sample spikes. A new plateau starts when the filtered power stays more than one amp-step away from the current level. Each plateau's mean is taken from the raw samples, which averages out some of the rounding. A spike at a switching edge is kept as the start-up surge. When the series holds fine FLEXnet DC values, the coarse AC-side reading at the edge is checked too, because it sometimes catches a surge the shunt's reading misses; it counts only if it stands more than 250 W (about two amp-steps) above the new level, so rounding is not mistaken for a surge.

   **A change of measurement source is not a device.** While a generator or the grid charges the battery, the shunt cannot give the load, so the series switches to the inverter's whole-amp AC readings, which run tens of watts away from the shunt's values (about 90-110 W high on a real system). Left alone, that offset looked like a 20 V tool charger switching on when the generator started. Each run of AC readings is therefore shifted to the shunt's level before plateaus are found (`align_sources`). The shift is the difference between the low levels on each side of the boundary, over 30 minutes, so that a fridge running at the moment of the switch is not carried through the whole run. 

   **A device smaller than one amp-step is found from one-minute means.** In whole-amp readings a steady load flickers between the two amp-steps around it, and the median filter that finds switching events keeps that flicker, so a fridge's compressor (about 55 W, under one 114 W step) was merged into the plateau around it. The flicker averages out over a minute: each long plateau of AC readings is split again where three consecutive 30-sample means lie on one side of its level, each by more than 24 W and together by more than 40 W on average (`_split_coarse`). One-minute means wander by about 35 W with nothing switching. A split is placed at the start-up surge when there is one, and otherwise where the means on its two sides differ most. On 28 December this found the fridge's four cycles during a four-hour generator run, about 70 minutes apart, the same rhythm as its cycles that evening. The same second pass splits long plateaus of the shunt's readings, at 25 W: their one-minute means wander by about 10 W, and a small fridge switching off (about 40 W on the AC side) is at the edge of the 40 W threshold for single samples. On the real system this found about 40% more of the fridge's cycles.

   **The baseline can correct the always-on loads, and is best estimated over a day.** The baseline is the power the listed devices' stated ranges do not explain. When the always-on loads' stated ranges add up to more than is measured, it goes negative: it moves them lower in their ranges, never below their bottoms. Before this, it could not go below zero, so every plateau was predicted too high and a small device's cycle could be taken for nothing switching. On a real system the always-on loads were stated at 154 W in the middle of their ranges and drew about 95 W at night. Within a 3-hour window, a load that is on for the whole window (a screen used all afternoon) looks like part of the baseline and is never seen. `estimate_baseline` therefore takes the 30% quantile of plateau levels over a day or more, between the always-on loads' night and day levels. The monitor passes the result to each window's recognizer as the inventory's `baseline_w`. A window almost entirely of AC readings (under 10% from the shunt) keeps its own estimate, because its readings cannot be aligned to the shunt's level.

   **A brief excursion that no listed device explains is a load not on the list.** A plateau shorter than 90 s may step up by at least 30 W and come back to within 30 W (and within 30% of the step) of where it was. If no listed device runs that briefly at that power, the excursion is set aside before the search (`brief_unlisted`). It is reported in the result's `unlisted` list, and its plateau is joined to the ones around it. A device can explain an excursion when a state's power range, widened by 25%, holds the step and its shortest spell is at most twice the excursion's length. A start-up surge more than twice the step marks a motor, and only a motor or a device with a measured surge can explain it. Before this rule, the search had to give the excursion to some listed device: on a real system, a 33-second motor blip of +83 W with a 610 W surge was reported as a battery charger that charges for 20 minutes or more. Excursions under 10 s are not loads. A few seconds above the level that follows, where a device switches on and stays on, is that device's start-up surge, and becomes the peak of the plateau after it.

   **A surge missing from whole-amp AC readings says nothing.** A motor's start-up surge lasts under a second. The 2-second AC readings taken while a generator charges usually miss it, so a device with a measured surge is not penalized for its absence there; on the shunt's readings it still is. Before this, the well pump's runs during a generator charge cost 10 units for the missing surge, and a brief run could go to anything else.
3. **Search** (`disaggregate.py`). This is a beam search over joint states of every device in the inventory: off, or one of the device's states, such as a dishwasher's wash pump or heating. Each hypothesis is scored on four things:
   - **Fit:** how well it explains each plateau's power. Each device contributes the middle of its power range, with an uncertainty set by the width of that range.
   - **Step size:** how well it explains each step between plateaus. This is the most precise evidence, because devices that don't switch cancel out.
   - **Switching costs:** turning on a rarely used device costs more, two devices switching at the same instant is unlikely, and a start-up surge is evidence for a motor. A device whose own surge was measured (`"peak_w"` in the inventory, `peakPowerRange` in a site description) is judged by it: a surge of its size (the edge's peak less the level before it) counts strongly for it starting, no surge or a far smaller one counts strongly against, and a far larger one (another device's start) counts a little against.
   - **Durations:** how plausible the time spent in each state and each use is. `"durations_s"` in the inventory (`stateDurationRange` in a site description, in minutes) narrows a state's range for one device, such as a fridge compressor's 12-20 minute runs. This is what tells apart two loads of similar power, such as a toaster's two-minute run from a pressure pump's one minute.

   Devices too small to see can turn off unseen alongside any visible event. Some appliances only move forward through their stages; a coffee maker, for example, brews and then keeps warm.
4. **Confidence** (`calibrate.py`). The reliability of a guess depends mainly on the inventory, so confidences are calibrated for each inventory. `calibrate` simulates random days of use for your devices, encodes them exactly as the MATE3 would, analyses them, and records how often each device's guesses were right. A small adjustment uses each activity's evidence, which is its log-likelihood ratio against the best alternative explanation. Without a calibration file, confidences are a logistic function of the evidence alone and are not calibrated.
5. **Output** (`sumo_out.py`). For each device it writes `(instance KitchenFridge Refrigerator)` and `(electricalLoadOf KitchenFridge HomeSystem)`. For each activity it writes a `TimeInterval` with `BeginFn` and `EndFn` given as SUMO dates, `(estimatedDeviceOperation KitchenFridge <interval> 0.83)`, and `(averageLoadPower HomeSystem <interval> <W>)`.

## Limits

- **Resolution without a FLEXnet DC.** The MATE3 reports AC currents in whole amps, so one step is about 120 W on a 120 V leg. Loads under about 150 W, such as LED lighting, a TV, a laptop or a coffee maker's keep-warm, are seen only when they push the total across a rounding boundary. Treat guesses about them as weak; the calibration gives them low confidence.
- **Similar devices are confused.** A 1.1 kW toaster and a 1.2 kW microwave look alike, as do a fridge and a freezer. Giving each device's measured power in the inventory (`"states": {"heating": [1800, 2000]}`) helps more than anything else, and a measured start-up surge (`"peak_w"`) separates a motor from a heater of the same power, such as a well pump from a toaster.
- **Inrush surges** last under a second. A 1-second SD log usually shows them; at the MATE3 web page's 2-second polling they were still caught at nearly every start of a fridge compressor, but a missed surge makes that start look like another device.
- **A device whose class has no profile** can still be listed if it gives its own power (`"states"` in the inventory, `statePowerRange` in a site description). Its profile is built from that range: always on if it says so, otherwise a long constant block like a light.
- **Times** are the MATE3's local clock.
- **Use the FLEXnet DC if you have one.** On three simulated days with the example inventory, mean F1 (overlap of estimated and true running time) rose from 0.62 with AC currents alone to 0.77 with the shunt. Fridge and freezer rose from about 0.44 to 0.88, lights from 0.31 to 0.73, and the microwave from 0.46 to 1.00. TVs and PCs, whose draw drifts with use, stay hard (about 0.3 to 0.5). Re-run `loadid calibrate` after adding `dc_shunt` to the inventory, because calibration simulates the same measurement setup.
- **DC loads.** In `battery` mode, any DC loads wired to the battery are counted as inverter draw.
