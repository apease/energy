# monitor: a browser dashboard for an OutBack system

`monitor` shows what an OutBack solar-plus-battery system is doing in a browser:

- battery state of charge, and how long until the battery is full or, when it is discharging, until the low-battery warning (the `soc_warning` alert; the critical level once past it). The estimate divides the charge still to move by the net battery current averaged over the last 5 minutes, which already counts every input against every load. It assumes that rate holds, so near full, where a charger tapers, it is a lower bound. It needs a battery monitor for the state of charge and the bank's `capacity_ah`;
- power coming from the solar array and the generator or grid;
- power going into or out of the battery, and to the loads;
- the household devices that [`loadid`](../loadid/README.md) estimates are running;
- alerts for faults, battery voltage limits and other anomalies.

It reads a MATE3 live, through its Data Stream or its web status page, or replays SD-card logs, or simulates a system for a demonstration. It uses only the Python standard library plus numpy, which `loadid` already needs.

```bash
cd ~/workspace/energy
python -m monitor --config examples/site.json --demo          # simulated system, 30x real time
python -m monitor --config examples/site.json --site-kif examples/site.kif --demo   # equipment from SUO-KIF
python -m monitor --config examples/site.json --udp 57027     # live MATE3 Data Stream
python -m monitor --config examples/site.json --http 192.168.0.64   # live, polled from the MATE3's web status page
python -m monitor --config examples/site.json --replay /media/sdcard/*.CSV --speed 60
```

Open <http://127.0.0.1:8080/>. The `--port`, `--host`, `--window-h` (hours the load recognizer looks at, default 3) and `--analysis-interval` (seconds between recognitions, default 15) options change the defaults. `--http HOST` polls the MATE3's web status page (`Dev_status.cgi`, data dictionary §3.6) every `--poll` seconds (default 2) and rebuilds Data Stream records from each reply, so it needs no setting on the MATE3; FX, FXR, FLEXmax/MX60 and FLEXnet DC are mapped (not yet the Radian), and a charge mode the page leaves blank is shown as "Not reported". For the live stream, set the MATE3's Data Stream target to this computer's address and port under LOCK > Settings > MATE3 > Data Stream. `--capture stream.tsv` also records the stream for later replay. When the monitor starts with `--capture`, it first reloads the file's last 26 hours (a few seconds for a day's capture), so a restart keeps the device timeline, the load recognizer's window and the charts. Without it, the monitor starts empty and forgets, for example, a pump run from an hour before.

## Screenshots

A real system (an FXR inverter, a FLEXmax charge controller, a FLEXnet DC and a 48 V LiFePO4 bank), polled with `--http` and shown with `?redact`, which hides the system's name and network address:

**System.** Today's energy, the hardware diagram with live power on every link, and the configuration checks.

![System tab](../docs/screenshots/system.png)

**History.** Energy generated and consumed, and state of charge, for a day, week, month or year.

![History tab](../docs/screenshots/history.png)

**Details.** Tiles, power flow, alerts, power and state-of-charge charts, and the devices `loadid` guesses are running.

![Details tab](../docs/screenshots/dash.png)

**Log.** Every error and warning code the MATE3 has reported, one row per spell, with what each code means.

**Site statements.** The SUO-KIF description, what the monitor understood from it, and the problems found in it.

![Site statements tab](../docs/screenshots/statements.png)

**Equipment.** The equipment, loads and alert thresholds. Here they come from the SUO-KIF description, so they're shown read-only, and only the thresholds can be changed.

![Equipment tab](../docs/screenshots/equip.png)

To take such screenshots, open the page with `?redact` and a tab name, for example `http://127.0.0.1:8080/?redact#history`. The tab names are `system`, `history`, `dash`, `statements` and `equip`.

The redacted view hides three things:
- the system's name, and any names built on it;
- IP addresses;
- the comment block at the top of the site statements, which may name the owner.

Saving statements is turned off in that view, so the redacted text can't overwrite the real file. With headless Chrome:

```bash
google-chrome --headless=new --hide-scrollbars --window-size=1600,1500 \
  --virtual-time-budget=15000 --screenshot=history.png \
  "http://127.0.0.1:8080/?redact#history"
```

## Connecting to a MATE3

1. **Find it.** Press the MATE3's **PORT** key on its Home screen to see its IP address.
   - The factory setting is a fixed 192.168.0.64 with DHCP off. On a network that uses another range, such as 192.168.1.x, nothing can reach it there.
   - To fix that: press **LOCK**, enter **141**, then go to **Settings → System → Ethernet Addresses** and set **DHCP: Enabled**, so the router gives it an address on the network.
2. **Poll its web status page** (recommended):

   ```bash
   python -m monitor --config mySystem/site.json --http <MATE3 address> --capture mySystem/stream.tsv
   ```

   This needs no setting on the MATE3. Every `--poll` seconds (2 by default) it reads `Dev_status.cgi` and rebuilds Data Stream records from the reply, so everything downstream works as with the stream. `--capture` keeps the records for `--replay`.
3. **Or use the Data Stream.** Under **Settings → System → Data Stream** on the MATE3, set:
   - **Network Data Stream: Enabled**
   - **Destination IP:** this computer's address
   - **Destination Port: 57027**

   Then run with `--udp`. On one installation, the stream never reached a computer on Wi-Fi even though the settings were in place, while `--http` worked at once. Try `--http` first.

The MATE3s also serves its configuration as `CONFIG.XML`. It names each device's exact model and firmware, and holds its settings: charger and charge-controller stage voltages, low- and high-battery cut-outs, and the FLEXnet DC's capacity and shunts. See the data dictionary, §3.6. These settings can be written into the site description (`chargeStageTargetVoltage`, `lowBatteryCutOutVoltage` and so on), where they're checked against the battery.

## The System view

The System tab uses one large type size throughout (16 px, with 18 px titles). Its diagram is drawn at full size rather than shrunk to fit. When the horizontal layout does not fit the window (narrower than about 1,860 pixels for a system like the example), the diagram turns vertical instead, so the text stays the same size and nothing scrolls sideways:

- Power flows down the page: arrays, charge controllers, the battery bank with its FLEXnet DC, the AC source, inverters, then the loads.
- Boxes in the same row of that order sit side by side when they fit, as on a tablet, and are stacked on a phone.
- A link that would cross a box goes round it through a lane at the right.
- The MATE3 + HUB box lists each device's port instead of drawing a dashed line to it.

The diagram is redrawn when the window is resized or a phone is turned. On a narrow screen (under 760 pixels) the header scrolls away with the page, the tabs scroll sideways in one row, and the Details charts label each line's end with its value alone, since the legend names the lines. The **Theme** setting in the header chooses Light, Dark or Auto (the system's setting); the browser remembers the choice.

The first tab shows:

- **A summary strip**: solar, battery, loads and generator or grid, now and since midnight, and whether the configuration is consistent with the data.
- **The system diagram**: every array, charge controller, battery bank, FLEXnet DC, inverter, AC source and the loads, drawn from the site description. Each is shown with a simple line drawing of its kind (panel, controller, battery, monitor, inverter, generator, grid tower, house), after the style of OutBack's OPTICS RE.
  - Each box gives the live values from its own MATE3 record, its HUB port, and its status in words and color: OK, Warning, Fault, *Check description* (a conflict) or No data.
  - The battery bank's box is tinted by its state of charge: green when full (100%), pale green when usable, amber below the `soc_warning` level and red below `soc_critical`. Its outline shows the direction: solid blue while charging, dashed purple while discharging, and the plain border when idle (under 25 W either way). The box also says both in words, for example "69% charged · usable" and "▲ charging 340 W". While it charges or discharges, it also gives the time estimate from the Details tab, for example "Full in 5 h 01 min" or "Low warning in 16 h 06 min". Every line of text keeps a contrast of at least 4.5:1 on each tint, in the light and the dark theme.
  - Links carry the power between parts. Their width grows with the power, and their dashes move the way it flows; with reduced motion set, they stand still.
  - Dashed grey lines show the HUB network, labelled with ports (in the vertical layout, the MATE3 + HUB box lists the ports).
- **Configuration checks**: the conflicts between the description and the data stream (below), problems in the statements themselves, and the statements the monitor does not use.

## The History tab

The History tab shows energy and state of charge over a chosen **day, week, month or year**. The ‹ › buttons step between periods.

- **Totals for the period:** generation (solar plus generator or grid), consumption, energy into and out of the battery, and solar's share of what was generated.
- **Energy chart:** one pair of bars per hour (day), per day (week, month) or per month (year). The first bar of each pair is generation, stacked by source; the second is consumption.
- **State-of-charge chart:** a separate chart, so it has its own axis. The line is the average and the shaded band runs from the lowest to the highest in each interval.
- **Table view:** every interval as numbers, with how much of it had data.

The history is kept in a SQLite file:
- **Where:** the JSON file's `"history"` key names it, or `--history FILE`; by default it is `history.sqlite` next to the configuration.
- **What:** 5-minute buckets of energy (Wh) and state of charge, filled from the data stream as it arrives.
- **Gaps:** a gap in the data counts as no energy, not as the last reading carried on.
- **Old logs:** replaying SD-card logs with `--replay` fills in their period; a bucket written twice is replaced, not doubled.

The demo writes its own `demo_history.sqlite` with 400 simulated days, so the charts have something to show. The page says when a period includes simulated data. `*.sqlite` files are ignored by git.

## The Log tab

The Log tab lists every error and warning code the MATE3 has reported, newest first:
- inverter errors and warnings;
- the inverter error modes (Inverter Error, AGS Error, Comm Error);
- charge controller faults.

Each row is one spell of a code on one device: when it started and ended (or "Still active"), how long it lasted, and what it means. The meaning and the code's SUMO attribute come from `data/fault_catalog.json`, matched by the code's bit or value. The same bit can mean different things on an FX-class inverter and on a Radian; error bit 16 is an example. A code that clears and comes back within a minute is the same spell, and the *Times* column counts how often it appeared. The tab shows the last day, week or 30 days, or everything, and filters by device and by kind. It refreshes every 15 seconds while it is open.

The spells are written to the `code_events` table of the history file, so they outlast a restart. When the monitor starts, it reloads the last 26 hours of the capture, and those spells are rebuilt; a spell written twice is replaced, not doubled. Codes older than that, from before the log existed, are not in it. The API is `/api/codes?days=N`, where `N` is 0 for everything.

## The Simulator tab (demo only)

With `--demo`, a **Simulator** tab controls the simulated system. Its changes apply from the current moment to the end of the simulated day.

- **Household power use.**
  - A slider sets how busy the household is, from 0% to 300%. At 100%, each device is used about as often as on a typical day. At 0%, only the devices that run all day are left, such as the fridge and the router.
  - Checkboxes take devices out of use.
  - **Draw a new day of use** draws different random times and lengths for the uses.
- **How often faults happen.**
  - A slider sets the number of faults per simulated day, from 0 to 24. The default is 4, and `--faults-per-day N` sets it at start-up.
  - Each fault's likelihood (Never, Low, Normal, High) shares that rate out among the faults.
  - Buttons end all faults, or end them and also repair lasting damage.
- **Faults now** lists the active faults with their causes, and the **Fault log** records when each fault started and ended.
- **Fault catalog.** Every fault mode in the OutBack documentation of the MATE3 Data Stream is listed, 26 in all:
  - the inverter error bits, warning bits, and error modes 90 to 92, in both the FX/FXR and the Radian versions (the two disagree on bits 16 and 64);
  - the charge controller fault bits, including the two that only the FLEXmax 100 and Extreme report;
  - loss of the Data Stream, and records with bad checksums.

  **Start** starts a fault with a random cause. Opening a fault lets you start it with a particular cause.

A fault sets its code in the records, and it also changes what the system does:

- an inverter with a shorted output stops supplying the loads;
- a high VOC fault stops the charge controller and raises the array voltage it reports;
- AC input faults start the generator.

Each fault lists two to four real-world causes, named with SUMO terms. Some examples:

- rats chewing through a branch circuit (`Rat`, `Chewing`, `ShortCircuit`) cause a shorted output;
- hail cracking panels until an arc forms (`Hailing`, `ElectricArc`) trips the arc-fault detector wired to the controller's fault input;
- thermal runaway causing a battery fire (`Fire`, `BatteryManagementSystem`) causes a low-battery fault. The battery monitor then reads 60 °C.

Some causes add effects of their own, such as snow on the panels. Some leave lasting damage, such as stolen or hail-cracked panels: the array produces less after the fault ends, until you repair it.

The catalog is in `data/fault_catalog.json`. Every fault's SUMO attribute matches the one `data/datastream_codes.csv` gives its code, and every SUMO term it uses is defined in SUMO or `kif/EnergySystems.kif`. `tests/test_faults.py` checks both, and checks that every fault raises its alert for both inverter families.

## Keeping your own system private

Put your own `site.json`, `site.kif` and history in a directory that `.gitignore` excludes (this repository ignores `mySystem/`), and run:

```bash
python -m monitor --config mySystem/site.json --udp
```

A device described without a `hubPort` is matched to the only device of its kind the MATE3 reports. The System tab then says "HUB n (matched)", and the configuration checks suggest the `hubPort` statement to add.

## Describing the site in SUO-KIF

Instead of the Equipment tab's JSON list, the site can be described with the terms of `kif/EnergySystems.kif` section 11 (`examples/site.kif` describes the example system):

```lisp
(instance FXR1 OutBackFXRInverter)
(hubPort FXR1 1)
(ratedContinuousPower FXR1 (MeasureFn 3000 Watt))
(acInputSource FXR1 Gen1)
(instance RoofArray PhotovoltaicArray)
(panelCount RoofArray 12)
(panelRatedPower RoofArray (MeasureFn 400 Watt))
(suppliesPowerTo RoofArray FM80)
(instance Bank1 LithiumIronPhosphateBattery)
(nominalVoltage Bank1 (MeasureFn 48 Volt))
(cellsInSeries Bank1 16)
(shuntChannelMeasures FNDC "A" FXR1)
(instance KitchenFridge Refrigerator)
(electricalLoadOf KitchenFridge HomeSystem)
(statePowerRange KitchenFridge "compressor" 130 170)
(peakPowerRange KitchenFridge 600 900)
(stateDurationRange KitchenFridge "compressor" 15 30)
(instance Laptop1 PortablePersonalComputer)
(electricalLoadOf Laptop1 HomeSystem)
(loadProfile Laptop1 AlwaysOnBaselineLoadProfile)
```

`statePowerRange` gives a load's power in one of its states, `peakPowerRange` its start-up surge in watts and `stateDurationRange` how many minutes a spell in a state lasts, all as measured on that device. `(loadProfile D AlwaysOnBaselineLoadProfile)` says that a load runs all the time, like a laptop and monitor left on all day; it is then counted as part of the baseline and never switched off. A load that is on all day and off at night, like a monitor turned off at bedtime, should not be stated always-on: the recognizer estimates the baseline over the last 26 hours, so it sees such a load switch on each morning and off each night. A measured surge counts strongly, but not decisively: the MATE3's 2-second samples sometimes miss it, so a run with no surge seen can still go to the right device when its length fits. Two loads of the same power are told apart by their `stateDurationRange`. A load whose SUMO class has no load profile, such as a satellite `Modem`, is still recognized if it has a `statePowerRange`; without one it is reported as a problem in the statements.

Load it with `--site-kif FILE`, or `"site_kif": "site.kif"` in the JSON file, or edit it on the **Site statements** tab:

- **Check** reports problems without applying anything.
- **Save and apply** writes the file and switches the monitor to it.

The description replaces the JSON equipment and loads. The JSON file still holds the alert thresholds and the calibration. Each value keeps the statement it came from.

Batteries can also carry `maximumCellVoltage`, `minimumCellVoltage` and `chargingTemperatureRange`, and a `BatteryManagementSystem` that manages the bank can carry `chargeCurrentLimit` and `dischargeCurrentLimit`. The alerts use these limits: voltage per cell, charging outside the temperature range, and current near or above the BMS's limits.

Chargers can carry their stage voltages, `(chargeStageTargetVoltage FXR1 AbsorbChargeStage (MeasureFn 57.6 Volt))`, and their rebulk voltage (`rebulkVoltage`), and inverters their battery cut-outs and cut-ins (`lowBatteryCutOutVoltage`, `lowBatteryCutInVoltage`, `highBatteryCutOutVoltage`, `highBatteryCutInVoltage`). These are checked against the battery:
- **Stage voltages** are compared per cell with the chemistry's recommended range (EnergySystems.kif section 8) and with the battery's maximum cell voltage. Float gets extra room above, since makers often float LiFePO4 a little higher.
- **Equalize settings** on a battery that must not be equalized are noted.
- **Cut-outs** below the battery's minimum, or above its maximum, are flagged, as is a high-battery cut-in above its cut-out.
- **Rebulk voltages** at or above the charger's float voltage are flagged.

The alerts warn as the battery nears an inverter's cut-out.

Before applying, the statements are checked among themselves:
- syntax;
- arity;
- units;
- HUB ports 1–10, and one device per port;
- cells times cell voltage against the nominal voltage;
- an array's panels against its rating;
- load states the device's power profile has;
- missing ports and ratings.

Statements the monitor has no use for are listed, not rejected. `python -m monitor.sitekif FILE` prints what a file says.

### Conflicts with the data stream

Every 10 s, `sitecheck.py` compares the description with what the MATE3 reports:

| Check | Conflict when |
|---|---|
| HUB ports | a described device sends nothing from its port for 10 minutes; a different kind of device, or another inverter model (FX, FXR, Radian), reports there; a device reports on a port the description does not mention |
| Battery | its voltage is outside 0.7–1.4 times the nominal voltage, or its voltage per cell is impossible for the chemistry |
| Solar | a controller has taken more than 1.15 times the rating of its arrays in the last 6 hours, or array voltage above the controller's `maximumArrayVoltage` |
| Inverters | median output over the last 10 minutes above 1.25 times the rating; a live AC input with no `acInputSource`; a Radian reporting the other AC source |
| Generator | AC input above 1.2 times its rating |
| Chemistry | an equalize charge on a battery described as one that must not be equalized |
| Shunts | a described channel turned off in the FLEXnet DC; current on a channel described as measuring nothing; a charge controller's shunt drawing from the battery, or disagreeing with the controllers' output; an inverter's shunt charging while the inverter inverts; a battery shunt whose readings fit the charge controllers alone, the inverter alone, or the battery wired backwards clearly better than the battery (controllers' output less the inverter's estimated draw) |

Each conflict quotes the statements involved, with their line numbers, and what was observed (as SUO-KIF where it can be).

If a device is described on the wrong port, and exactly one undescribed device of that kind reports, the rating checks read that one and say so.

**Download the observations as SUO-KIF** gives `reportsOnHubPort` and `measure` facts. Loaded into Sigma-rs with the description, a port or voltage conflict is a contradiction under the section-11 axioms.

To see the checks at work, simulate the example system while checking it against a description with five mistakes in it:

```bash
python -m monitor --config examples/site.json --site-kif examples/site_conflicts.kif --demo --demo-truth examples/site.json
```

## The dashboard (Details tab)

- **Tiles.**
  - **Battery:** state of charge from the FLEXnet DC, voltage, charge or discharge power and current, temperature and the bank's specification.
  - **Solar:** power delivered to the battery, the array's power and voltage, today's kWh, and the charge stage.
  - **Generator or grid:** input power, charger power and AC input state.
  - **Loads:** power drawn, the inverter's mode, the measurement resolution (5 W with a FLEXnet DC shunt on the inverter, 120 W from AC amps alone) and the number of devices estimated to be on.
- **Power flow.** Animated links between solar, generator or grid, battery, inverter and loads. A link's width grows with its power.
- **Power chart.** Loads, solar, generator or grid, and battery over 1, 3, 6 or 24 hours, on one watt axis, with a crosshair tooltip and a table view. State of charge has its own chart below, rather than a second axis.
- **Running now (best guess).** The devices `loadid` places in their on states, each with its estimated power and a calibrated confidence. A link downloads the estimates as SUO-KIF `estimatedDeviceOperation` statements.
- **Device timeline.** Each estimated operation over the analysis window. The stronger the color, the higher the confidence.
- **Alerts.**
  - Inverter errors and warnings, and charge controller faults, as reported by the MATE3.
  - Battery over-voltage and under-voltage against per-cell limits for the chemistry, with a near-limit warning.
  - Low and critical state of charge.
  - Equalizing a battery that must not be equalized (the rule from `kif/EnergySystems.kif`).
  - Charging a lithium battery below 0 °C or above 45 °C, and a hot battery.
  - A battery disconnecting while it charges, over the last 15 minutes. This alert fires on either of two signs:
    - the charge current falls from at least 10 A (or 5% of capacity) to under 2 A within 10 seconds while the generator or grid stays connected;
    - any device reads the battery more than 1 V above its maximum (cells × maximum cell voltage).

    A charger ending a charge tapers over minutes, and a generator stopping takes the AC input with it, so neither counts. One sign raises a warning; two or more raise a serious alert. On 29 December 2026 the charge cut off four times in two minutes near 57.4 V, with readings spiking to 70.4 V; the likely cause is one battery's BMS, of the four in series.
  - Load above the inverters' rating, and solar input above the array's rating.
  - A generator running.
  - A FLEXnet DC shunt that looks misconfigured.
  - Load the listed devices do not explain.
  - Corrupted records, and data that has stopped.

  Each alert shows its severity as an icon and a word, never by color alone. Cleared alerts move to a history list.

## The equipment list

When a SUO-KIF description is in use, this tab shows the equipment and loads the monitor took from it, read-only. Edit them on the Site statements tab. Only the alert thresholds can be changed here, and saving writes just those into the JSON file. Without a description, the tab edits the JSON list as described below.

The **Equipment** tab edits the site configuration (`examples/site.json` is an example):

- solar arrays: panels, watts per panel, controller;
- charge controllers and inverters: model, HUB port, rated watts, and whether the AC input is a generator or the grid;
- the battery bank: chemistry, nominal voltage, capacity, cells in series, and optional per-cell voltage limits;
- the generator;
- the FLEXnet DC: HUB port, and what each shunt measures (`inverter`, `charge_controller`, `battery`, `dc_load` or `none`);
- the devices that draw power: id, SUMO class, and optionally each state's own power range;
- alert thresholds.

Saving validates the list and applies it at once. After changing the devices, run calibration again, with an inventory that includes `dc_shunt` if you have a FLEXnet DC. Set the file's `calibration` key to the result.

```bash
python -m loadid calibrate --inventory my_inventory.json --out examples/calibration_fndc.json
```

Default per-cell voltage limits are: LiFePO4 2.50–3.65 V, flooded lead-acid 1.75–2.50 V (2.70 V while equalizing), AGM 1.75–2.45 V and gel 1.75–2.40 V. LiFePO4's 3.65 V is the BMS limit in `EnergySystems.kif`; the others are common practice. Override them with the battery's datasheet values.

## How it fits together

| Module | Does |
|---|---|
| `sources.py` | UDP listener, log replay, and the demo system. The demo simulates household loads with `loadid.simulate`, a solar curve with clouds, a battery, an automatic generator start, and the faults that `faults.py` starts. It writes FX, FXR or Radian inverter records, according to the equipment list. |
| `faults.py` | Fault injection for the demo, from `data/fault_catalog.json`: random faults at the rate and likelihoods the Simulator tab sets, faults started by hand, and lasting damage |
| `records.py` | Full decoding of FX/FXR, Radian, FLEXmax and FLEXnet DC records with the MATE3 code tables |
| `store.py` | Thread-safe buffer of the last 26 hours, with per-second power summaries |
| `analysis.py` | Every 15 s, runs `loadid` over the last 3 hours. It refits the DC-to-AC line and re-estimates the baseline over the whole stored day, at most every 10 minutes. |
| `alerts.py` | Alert rules, and the log of when each alert started and cleared |
| `codelog.py` | The history of error and warning codes: one event per spell of a code on a device, kept in the history file's `code_events` table |
| `sitekif.py` | Reads a SUO-KIF site description into the equipment configuration, with the statement behind each value and the problems in the statements |
| `sitecheck.py` | Checks the description against the data stream; writes the observations as SUO-KIF |
| `server.py` | `ThreadingHTTPServer`, serving the static page and the JSON API: `/api/state`, `/api/history?minutes=`, `/api/config` (GET or POST), `/api/options`, `/api/kif`, `/api/site-kif` (GET, or POST `{"text", "dry_run"}`), `/api/observed.kif`, `/api/codes?days=` |
| `static/` | The page: plain HTML, CSS and JavaScript with hand-built SVG charts, following the system's light or dark setting |

Times are the MATE3's local clock. The server listens on 127.0.0.1 by default, and the API has no authentication. Before using `--host 0.0.0.0` to reach it from other computers, put it behind something that does authenticate, because anyone who can reach it can change the equipment list.
