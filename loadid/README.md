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
# Simulate a day from a scenario, analyse it, and score the result against the known truth
python -m loadid simulate --inventory examples/inventory.json --scenario examples/scenario.json \
    --calibration examples/calibration.json
```

`python -m pytest tests` runs the tests. The package needs numpy, and Python 3.9 or newer.

## How it works

1. **Load power** (`mate3.py`). For each FX or FXR inverter, and for each leg of a Radian, the load current is inverter current plus buy current minus charger current. Multiplying it by the AC output voltage gives power, which is summed over inverters and legs. For a 230 V FX unit (misc bit 1) the parser doubles the voltages and halves the currents, as OutBack's decoding table specifies. Records with a bad checksum are dropped.
2. **Plateaus** (`segment.py`). A median filter removes rounding flicker and single-sample spikes. A new plateau starts when the filtered power stays more than one amp-step away from the current level. Each plateau's mean is taken from the raw samples, which averages out some of the rounding. A spike at a switching edge is kept as the start-up surge.
3. **Search** (`disaggregate.py`). This is a beam search over joint states of every device in the inventory: off, or one of the device's states, such as a dishwasher's wash pump or heating. Each hypothesis is scored on four things:
   - **Fit:** how well it explains each plateau's power. Each device contributes the middle of its power range, with an uncertainty set by the width of that range.
   - **Step size:** how well it explains each step between plateaus. This is the most precise evidence, because devices that don't switch cancel out.
   - **Switching costs:** turning on a rarely used device costs more, two devices switching at the same instant is unlikely, and a start-up surge is evidence for a motor.
   - **Durations:** how plausible the time spent in each state and each use is.

   Devices too small to see can turn off unseen alongside any visible event. Some appliances only move forward through their stages; a coffee maker, for example, brews and then keeps warm.
4. **Confidence** (`calibrate.py`). The reliability of a guess depends mainly on the inventory, so confidences are calibrated for each inventory. `calibrate` simulates random days of use for your devices, encodes them exactly as the MATE3 would, analyses them, and records how often each device's guesses were right. A small adjustment uses each activity's evidence, which is its log-likelihood ratio against the best alternative explanation. Without a calibration file, confidences are a logistic function of the evidence alone and are not calibrated.
5. **Output** (`sumo_out.py`). For each device it writes `(instance KitchenFridge Refrigerator)` and `(electricalLoadOf KitchenFridge HomeSystem)`. For each activity it writes a `TimeInterval` with `BeginFn` and `EndFn` given as SUMO dates, `(estimatedDeviceOperation KitchenFridge <interval> 0.83)`, and `(averageLoadPower HomeSystem <interval> <W>)`.

## Limits

- **Resolution.** The MATE3 reports AC currents in whole amps, so one step is about 120 W on a 120 V leg. Loads under about 150 W, such as LED lighting, a TV, a laptop or a coffee maker's keep-warm, are seen only when they push the total across a rounding boundary. Treat guesses about them as weak; the calibration gives them low confidence.
- **Similar devices are confused.** A 1.1 kW toaster and a 1.2 kW microwave look alike, as do a fridge and a freezer. Giving each device's measured power in the inventory (`"states": {"heating": [1800, 2000]}`) helps more than anything else.
- **Inrush surges** last under a second and appear only if the log interval is 1 second.
- **Times** are the MATE3's local clock.
- **Better data.** A FLEXnet DC shunt on the inverter's battery cable measures 0.1 A at battery voltage, roughly 5 W at 48 V. Using its readings as a second, finer measure of load is the obvious next improvement.
