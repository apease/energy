# monitor: a browser dashboard for an OutBack system

`monitor` shows what an OutBack solar-plus-battery system is doing in a browser:

- battery state of charge;
- power coming from the solar array and the generator or grid;
- power going into or out of the battery, and to the loads;
- the household devices that [`loadid`](../loadid/README.md) estimates are running;
- alerts for faults, battery voltage limits and other anomalies.

It reads the MATE3's Data Stream live, or replays SD-card logs, or simulates a system for a demonstration. It uses only the Python standard library plus numpy, which `loadid` already needs.

```bash
cd ~/workspace/energy
python -m monitor --config examples/site.json --demo          # simulated system, 30x real time
python -m monitor --config examples/site.json --udp 57027     # live MATE3 Data Stream
python -m monitor --config examples/site.json --replay /media/sdcard/*.CSV --speed 60
```

Open <http://127.0.0.1:8080/>. The `--port`, `--host`, `--window-h` (hours the load recognizer looks at, default 3) and `--analysis-interval` (seconds between recognitions, default 15) options change the defaults. For the live stream, set the MATE3's Data Stream target to this computer's address and port under LOCK > Settings > MATE3 > Data Stream. `--capture stream.tsv` also records the stream for later replay.

## The dashboard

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
  - Load above the inverters' rating, and solar input above the array's rating.
  - A generator running.
  - A FLEXnet DC shunt that looks misconfigured.
  - Load the listed devices do not explain.
  - Corrupted records, and data that has stopped.

  Each alert shows its severity as an icon and a word, never by color alone. Cleared alerts move to a history list.

## The equipment list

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
| `sources.py` | UDP listener, log replay, and the demo system. The demo simulates household loads with `loadid.simulate`, a solar curve with clouds, a battery, and an automatic generator start. At 13:30 it injects a battery over-voltage and at 16:00 an inverter sensor warning. |
| `records.py` | Full decoding of FX/FXR, Radian, FLEXmax and FLEXnet DC records with the MATE3 code tables |
| `store.py` | Thread-safe buffer of the last 26 hours, with per-second power summaries |
| `analysis.py` | Every 15 s, runs `loadid` over the last 3 hours. It refits the DC-to-AC line over the whole stored day, at most every 10 minutes. |
| `alerts.py` | Alert rules, and the log of when each alert started and cleared |
| `server.py` | `ThreadingHTTPServer`, serving the static page and the JSON API: `/api/state`, `/api/history?minutes=`, `/api/config` (GET or POST), `/api/options`, `/api/kif` |
| `static/` | The page: plain HTML, CSS and JavaScript with hand-built SVG charts, following the system's light or dark setting |

Times are the MATE3's local clock. The server listens on 127.0.0.1 by default, and the API has no authentication. Before using `--host 0.0.0.0` to reach it from other computers, put it behind something that does authenticate, because anyone who can reach it can change the equipment list.
