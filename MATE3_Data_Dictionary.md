# OutBack MATE3 Data Dictionary

What data an OutBack MATE3 / MATE3s system controller exposes, how each field is encoded, what it means physically, and how each one maps to SUMO for reasoning in sigma-rs.

| File | Contents |
|---|---|
| this document | Sources, the five ways the MATE3 gives out data, the Data Stream and SD-log record layouts, Modbus conventions, the SUMO mapping |
| [reference/modbus_registers.md](reference/modbus_registers.md) | Every Modbus/SunSpec register (1,302 fields, 167 bit definitions), grouped by block, generated |
| [data/modbus_registers.csv](data/modbus_registers.csv), [.json](data/modbus_registers.json) | The same registers, machine-readable, with role, aggregation, subject and SUMO columns |
| [data/modbus_bitfields.csv](data/modbus_bitfields.csv) | Every bit or mask of every bitfield register |
| [data/datastream_fields.csv](data/datastream_fields.csv), [data/datastream_codes.csv](data/datastream_codes.csv) | Data Stream / SD-log fields, and their code tables with the SUMO attribute for each code |
| [kif/EnergySystems.kif](kif/EnergySystems.kif) | The SUMO extension: 73 new terms (section 5) |
| [kif/WordNetMappingProposals.md](kif/WordNetMappingProposals.md) | WordNet mapping changes to make when the KIF file goes into SUMO |
| [tools/build_dictionary.py](tools/build_dictionary.py) | Rebuilds everything in `data/` and `reference/` |

---

## 1. Sources and how far to trust them

| Source (in `sources/`) | Used for | Status |
|---|---|---|
| `m3_datalog_app_note.pdf`: OutBack, *MATE3-Class System Display Data Logging References* (RF-GE-7/21/17; MATE3 firmware ≥ 2.7.16, all MATE3s) | Data Stream and SD-log record layouts and code tables (section 3) | **Authoritative.** Supersedes the open-source parsers used in the first draft. Section 3.7 lists where those parsers are wrong. |
| `MATE3_Data_Use.pdf`: OutBack, *Guide To MATE3 Data Use* | HTTP interface (`app.js`, `Dev_status.cgi`, `CONFIG.XML`), SD and device logs, Data Stream setup | Authoritative. |
| `OutBack.Power.SunSpec.Map.xlsx`: OutBack's register list for the MATE3 and AXS Port (revision history to 2019-07-29) | All Modbus data (section 4 and the generated reference) | **Authoritative.** It also ships in the `mate3` Python library (github.com/adamcharnock/mate3, commit 887d321). The script reports 10 internal inconsistencies, listed in section 4.4. |
| `AXS_APP_NOTE.pdf`: OutBack, *SunSpec Data Blocks and the AXS Port* | Column meanings and block structure | Authoritative; the same content as the spreadsheet. |
| `user_guide_FNDC.pdf`, `Outback manual.pdf` (FXR operator's manual), `Outback Controller Manual.pdf` (MATE3 Configuration Wizard pages), `input_modes_tech_note.pdf` | Meanings of charge factor, charge stages and inverter input modes | Background. These have no data formats. |

## 2. The five ways a MATE3 gives out data

| Transport | Direction | Content | Rate | Setup |
|---|---|---|---|---|
| **Modbus/TCP with SunSpec blocks** | poll, read and write | Everything: real-time values, daily and lifetime totals, all configuration, gateway settings, and commands (start or stop bulk, AGS, inverter mode) | you choose | Network settings: enable Modbus; port 502 by default (`OutBack_Modbus_Port`) |
| **Data Stream** | push, one-way | One fixed-format status record per device (section 3) | about once a second | LOCK → (code 141) → Settings → System → Data Stream. It can go out the Ethernet port (UDP to a target IP and port) or the optional serial port. |
| **HTTP** (the MATE3's built-in web server) | poll, read-only (except `CONFIG.XML`) | `http://<mate3>/` is the status web page. `http://<mate3>/app.js` is the JavaScript that builds it (**the app.js you asked about**), which OutBack offers "as a reference for extracting data". `http://<mate3>/Dev_status.cgi?&Port=0` returns JSON for every device, or a single port's device if you give its number (section 3.6). `http://<mate3>/CONFIG.XML` holds every setting of every device. | you choose | none (Firefox or Chrome) |
| **SD-card data log** | file | The Data Stream records, one row per device per interval, with Date and Time columns added at the front ("Excel" mode) or without them ("Compact" mode). One CSV file per hour. | 1–60 s (`OutBack_SD_Card_Data_Log_Write_Interval`) | LOCK → Settings → MATE3 → Data Logging |
| **Device data logs** | file, on request | Daily summaries kept inside the devices themselves: 128 days from a FLEXmax, 368 days from a FLEXnet DC (OutBack's MATE3 note; the FN-DC guide says 128). The MATE3 writes them to the SD card as CSV. | daily | LOCK → Main Menu → Device Data Logs |

There is also OPTICS RE (OutBack's cloud service; its link statistics are in Modbus DID 64255), and the RS-232 serial protocol of the original MATE.

**Notes on the extra sources**

- `app.js` is not in `sources/`, because it lives on your MATE3. Fetch it with `curl http://<mate3-ip>/app.js -o sources/app.js`, and I can then document it field by field. It is the code behind the web page, so it reads the same `Dev_status.cgi` JSON as in section 3.6.
- `CONFIG.XML` is plain XML, but it ends with a proprietary checksum. A file you edit by hand will be rejected unless OutBack regenerates the checksum, so use Modbus for writing settings.
- The headers of the device data log CSVs are in the MATE3 manual (page 130 in OutBack's reference). That manual is not in `sources/`.

**Recommendation for your system:** use Modbus as the source of record, because it is a superset of everything else and carries units and scale factors. Subscribe to the Data Stream as a 1 Hz heartbeat, and use the same parser to import old SD-card logs. Pull the device data logs once a month to keep the 128- and 368-day daily histories.

---

## 3. The Data Stream (also the SD-card log format)

### 3.1 Framing

- Each record is ASCII: comma-separated, **fixed-width, zero-padded** decimal fields. On the network, records are enclosed in `<` … `>`, and several can share a datagram.
- Field 0 is the **port**: 01–10 for a HUB port, or **00 when the device is connected directly with no HUB**. Field 1 is the **device type**:

| Type | Device | Length | Layout |
|---|---|---|---|
| 2 | FX class (FX, VFX, GTFX, GVFX) | 52 chars, 15 fields | 3.2 |
| 5 | FXR class (FXR, VFXR) | 52 chars per OutBack | 3.2. One parser has seen 23-field records from FXRs, so **choose the layout by field count, not by type.** |
| 6 | Radian class (all GS models) | 80 chars, 23 fields | 3.3 |
| 3 | Charge controller (FLEXmax, FM, MX60) | 52 chars, 15 fields | 3.4 |
| 4 | FLEXnet DC | 52 chars, 13 fields | 3.5 |

- The **last field is a checksum**: the sum of every decimal digit before it, 000–999. For example, `00,2,00,00,00,119,000,00,00,000,01,254,008,000,033` has digit sum 33. Check it, and drop any record that fails.
- **SD-card CSV rows** are the same records with `Date` (M/DD/YY) and `Time` (HH:MM:SS) columns first, in Excel mode. Compact mode leaves those two out. Timestamps use the MATE3 clock; set its time server (`OutBack_Time_Server_Name`).

### 3.2 FX-class and FXR-class inverters (types 2 and 5)

| # | Field | Decoding | Unit | About |
|---|---|---|---|---|
| 2 | inverter_current | 00–99 A | A AC | delivered to loads from the batteries |
| 3 | charger_current | 00–99 A | A AC | taken from the AC input to charge |
| 4 | buy_current | 00–99 A | A AC | taken from the AC input for batteries and loads (`GridImport`) |
| 5 | ac_input_voltage | 000–256 V | V AC | AC input |
| 6 | ac_output_voltage | 000–256 V | V AC | AC output |
| 7 | sell_current | 00–99 A | A AC | from the batteries out through the AC input (`GridExport`) |
| 8 | operating_mode | `INV_MODE` | enum | |
| 9 | error_codes | `FX_ERROR` (bits, additive) | | |
| 10 | ac_mode | `AC_MODE` | enum | |
| 11 | battery_voltage | ×0.1 (resolution 0.1/0.2/0.4 V on 12/24/48 V systems) | V DC | battery |
| 12 | misc | `FX_MISC` | bits | |
| 13 | warning_codes | `FX_WARNING` | bits | |
| 14 | checksum | | | |

**230 V models:** when misc value 1 is set, *double* the voltages and *halve* all four currents (OutBack, Table 5).

### 3.3 Radian-class inverter (type 6)

| # | Field | # | Field |
|---|---|---|---|
| 2 | L1 inverter current (A) | 9 | L2 inverter current |
| 3 | L1 charger current (A) | 10 | L2 charger current |
| 4 | L1 buy current (A) | 11 | L2 buy current |
| 5 | L1 sell current (A) | 12 | L2 sell current |
| 6 | L1 grid input voltage (V, GRID = AC1) | 13 | L2 grid input voltage |
| 7 | L1 gen input voltage (V, GEN = AC2) | 14 | L2 gen input voltage |
| 8 | L1 output voltage (V) | 15 | L2 output voltage |
| 16 | operating_mode `INV_MODE` | 19 | battery_voltage ×0.1 V |
| 17 | error_codes `RADIAN_ERROR` | 20 | misc `RADIAN_MISC` |
| 18 | ac_mode `AC_MODE` | 21 | warning_codes `RADIAN_WARNING` |
| | | 22 | checksum |

**230 V models:** when misc value **128** is set, double the grid and gen input voltages.

### 3.4 Charge controller (type 3)

| # | Field | Decoding | Unit | About |
|---|---|---|---|---|
| 2 | (unused) | 00 | | |
| 3 | charger_current | whole amps; **add field 7** | A DC | into the battery |
| 4 | pv_current | 00–99 | A DC | PV array |
| 5 | pv_voltage | 000–255 | V DC | PV array |
| 6 | daily_kwh | ×0.1 | kWh | reset at controller wake-up or every 24 h |
| 7 | charger_current_tenths | ×0.1 (not used by MX60) | A | |
| 8 | aux_mode | `CC_AUX_MODE`; +64 when the AUX output is active | | |
| 9 | fault_codes | `CC_FAULT` (MX60: firmware > 5.11 only) | bits | |
| 10 | charger_mode | `CC_MODE` | enum | |
| 11 | battery_voltage | ×0.1 | V DC | battery |
| 12 | daily_ah | 0000–2000; **9999 = not available (MX60)** | Ah | reset at midnight |
| 13 | (unused) | 000 | | |
| 14 | checksum | | | |

### 3.5 FLEXnet DC battery monitor (type 4)

| # | Field | Decoding | Unit |
|---|---|---|---|
| 2–4 | shunt A/B/C current | ×0.1; **negative when status value 8/16/32 is set** | A DC |
| 5 | extra_data_id | type 0–13 (14–35 reserved); **+64 = Extra Data is negative** | |
| 6 | extra_data | per `FNDC_EXTRA` | |
| 7 | battery_voltage | ×0.1, from the sense wires | V DC |
| 8 | state_of_charge | 0–100 | % |
| 9 | shunt_enable | three digits for A, B, C: **0 = enabled, 1 = disabled** | |
| 10 | status_flags | `FNDC_STATUS` | bits |
| 11 | battery_temperature | °C = value − 10 (range −10 to 60 °C); **99 = no sensor** | °C |
| 12 | checksum | | |

**Multiplexed extra data.** Each record carries one slowly changing value, so a full set takes about 14 records. Keep the last value of each type with its timestamp.

| Type | Value | Scale | Type | Value | Scale |
|---|---|---|---|---|---|
| 0 | accumulated Ah, shunt A | 1 | 7 | today's minimum SOC % | 1 |
| 1 | accumulated kWh, shunt A | 0.01 | 8 | today's net input Ah | 1 |
| 2 | accumulated Ah, shunt B | 1 | 9 | today's net output Ah | 1 |
| 3 | accumulated kWh, shunt B | 0.01 | 10 | today's net input kWh | 0.01 |
| 4 | accumulated Ah, shunt C | 1 | 11 | today's net output kWh | 0.01 |
| 5 | accumulated kWh, shunt C | 0.01 | 12 | charge-factor-corrected net battery Ah | 1 |
| 6 | days since full | 0.1 | 13 | charge-factor-corrected net battery kWh | 0.01 |

### 3.6 HTTP `Dev_status.cgi` JSON

This is the same data with names attached. OutBack's example (MATE3_Data_Use.pdf):

```json
{"devstatus": {"Sys_Time": 1312982830, "Sys_Batt_V": 24.5, "ports": [
 {"Port": 1, "Dev": "FX", "Type": "120V",
  "Inv_I": 0, "Chg_I": 0, "Buy_I": 0, "Sell_I": 0,
  "VAC_in": 0, "VAC_out": 119, "Batt_V": 24.8,
  "AC_mode": "NO AC", "INV_mode": "Inverting",
  "Warn": ["none"], "Error": ["none"], "AUX": "disabled"},
 {"Port": 2, "Dev": "CC", "Type": "FM",
  "Out_I": 0.0, "In_I": 0, "Batt_V": 24.8, "In_V": 1.2,
  "Out_kWh": 0.0, "Out_AH": 0, "CC_mode": "Silent",
  "Error": ["none"], "Aux_mode": "Manual", "AUX": "disabled"},
 {"Port": 3, "Dev": "FNDC", "Enabled": ["A", "B"],
  "Shunt_A_I": -4.2, "Shunt_A_AH": -3, "Shunt_A_kWh": -0.060,
  "Shunt_B_I": 0.0, "Shunt_B_AH": 0, "Shunt_B_kWh": 0.000,
  "SOC": 98, "Min_SOC": 97, "Days_since_full": 92.1,
  "CHG_parms_met": false, "In_AH_today": 6, "Out_AH_today": 7,
  "In_kWh_today": 0.160, "Out_kWh_today": 0.170,
  "Net_CFC_AH": -2, "Net_CFC_kWh": -0.060, "Batt_V": 24.5,
  "Batt_temp": "23 C", "Aux_mode": "auto", "AUX": "disabled"}]}}
```

Each JSON key maps to a stream field:

- **FX:** `Inv_I`, `Chg_I`, `Buy_I`, `Sell_I`, `VAC_in`, `VAC_out`, `Batt_V`, `AC_mode`, `INV_mode`, `Warn`, `Error`, `AUX` are fields 2–13. The values are already scaled, and the flags are decoded to text.
- **CC:** `Out_I` = fields 3 + 7, `In_I` = 4, `In_V` = 5, `Out_kWh` = 6, `Out_AH` = 12.
- **FNDC:** the `*_AH`, `*_kWh`, `Min_SOC`, `Days_since_full`, `*_today` and `Net_CFC_*` keys are the 14 extra-data values, already collected.

`Sys_Time` is Unix seconds from the MATE3 clock. For a simple poller this endpoint is the easiest source, because it needs no checksums or demultiplexing. Its coverage is the same as the Data Stream's.

**What a MATE3s actually sends** (firmware 001.004.006, with an FXR, a FLEXmax 60/80 and a FLEXnet DC, December 2026):

- **Gateway:** `"Gateway_Type": "Mate3s"` comes before `Sys_Time`.
- **FXR keys:** the inverter's keys carry a leg suffix: `Inv_I_L2`, `Chg_I_L2`, `Buy_I_L2`, `Sell_I_L2`, `VAC_out_L2`.
- **AC input:** it has `VAC1_in_L2` and `VAC2_in_L2` (the grid and generator inputs) in place of `VAC_in`, and `"AC_Input": "Gen"` names the input selected.
- **Type field:** it says more than OutBack's example does: `"60Hz"` for the FXR, and `"FM60/80"` for the charge controller. The Data Stream can't tell a FLEXmax from an MX60; this field can.
- **Mode text** differs from the code tables of §3.7: `"Inverting"` for code 2, which the tables call "Inverter On".
- **Blank mode:** `CC_mode` can be blank (`" "`) while the controller is charging. `monitor` shows it as "Not reported", not as Silent.
- **No temperature sensor:** `Batt_temp` is `"###"`.

The same web server answers two other requests:

- **`Dev_batt.cgi`** gives the day's and the system's lowest and highest battery voltage, with their times (`today_min_batt`, `today_max_batt`, `sys_min_batt`, `sys_max_batt` and `*_time`).
- **`CONFIG.XML`** is the MATE3's configuration, which its own web page reads:
  - the system information (`System Type`, `Nominal_Voltage`, `PV_Size_Watts`, `Max_Inverter_Output_KW` and `Max_Charger_Output_KW` in tenths of a kW, `Battery_AH_Capacity`), which only scales the MATE3's meters;
  - per port, the device's type, **exact model** (`<Type>VFXR3648A</Type>` for an FXR) and firmware;
  - its settings, with voltages in tenths of a volt (`576` is 57.6 V): the inverter's charger absorb, float and equalize, and its low- and high-battery cut-out and cut-in; the charge controller's absorb, float, rebulk and equalize; the FLEXnet DC's battery capacity and which shunts are enabled.
  - Some values have no unit stated (`Input_size`, `Max_Amps`, the controller's `Output_Limit`), so leave them out until the manual confirms them.

None of these requests changes anything on the MATE3.

**Network.** A MATE3 leaves the factory with a fixed address, 192.168.0.64, and DHCP off; its **PORT** key shows the address in use. On a network in another range it can't be reached until DHCP is enabled (**LOCK**, 141, **Settings → System → Ethernet Addresses**) or a matching fixed address is set.

The Data Stream is set in **Settings → System → Data Stream**: Network Data Stream enabled, and the destination IP and port.

On one installation the stream never arrived at a computer on Wi-Fi, though it was set, while `Dev_status.cgi` answered at once. That is why `monitor` can poll it (`--http`).

### 3.7 Code tables

These are also in [data/datastream_codes.csv](data/datastream_codes.csv), with a `sumo_attribute` column giving the `EnergySystems.kif` attribute that each code asserts.

**`INV_MODE`**: 00 Inverter Off · 01 Search · 02 Inverter On · 03 Charge · 04 Silent · 05 Float · 06 Equalize · 07 Charger Off · 08 Support · 09 Sell Enabled · 10 Pass-through · 11 Slave Inverter On · 12 Slave Inverter Off · 14 Offset · 90 Inverter Error · 91 AGS Error · 92 Comm Error. Codes 11–14 are Radian only.

**`AC_MODE`**: 00 No AC · 01 AC Drop (AC present but not accepted) · 02 AC Use.

**`FX_ERROR`**: 1 Low Vac Output · 2 Stacking Error · 4 Over Temp · 8 Low Battery · 16 Phase Loss · 32 High Battery · 64 Shorted Output · 128 Backfeed.
**`RADIAN_ERROR`**: the same, except **16 = Comm Fault**.

**`FX_WARNING`**: 1 AC Input Freq High · 2 AC Input Freq Low · 4 Input Vac High · 8 Input Vac Low · 16 Buy Amps > Input size · 32 Temp Sensor Failed · 64 Comm Error (Shorted Relay Fault on an FX3048T with firmware 67) · 128 Fan Failure.
**`RADIAN_WARNING`**: the same, except **64 = Phase Loss**.

**`FX_MISC`**: 1 230 Vac unit · 128 AUX output ON · 2–64 reserved.
**`RADIAN_MISC`**: 16 AUX output ON · 32 Relay output ON · 64 set = **AC2 (GEN) selected**, clear = AC1 (GRID) · 128 set = 230 Vac inverter · 1–8 reserved.

**`CC_MODE`**: 00 Silent · 01 Float · 02 Bulk · 03 Absorb · 04 Equalize.
**`CC_AUX_MODE`**: 00 Disabled · 01 Diversion · 02 Remote · 03 Manual · 04 Vent Fan · 05 PV Trigger · 06 Float · 07 Fault Output · 08 Night Light · 09 PWM Diversion · 10 Low Battery. Add 64 when the AUX output is active.
**`CC_FAULT`**: 32 Shorted battery sensor · 64 Too hot · 128 High VOC. On the FLEXmax 100 and Extreme, also 8 Fault Input Active and 16 Over Temperature.

**`FNDC_STATUS`**: 1 Charge parameters met · 2 Relay State · 4 Relay Mode · 8/16/32 Shunt A/B/C negative. OutBack's text contradicts itself on 2 and 4: it describes "Relay State" as manual/automatic and "Relay Mode" as open/closed. Both parsers read 2 as relay closed and 4 as manual mode. Confirm on your unit by toggling the relay from the MATE3.

**Where the open-source parsers are wrong** (the first draft of this dictionary inherited these errors):

- monitormate reads Radian misc 64 the wrong way round (it shows "AC1 selected" when the bit is set).
- monitormate also invents a "60 Hz" bit (misc 8, which is reserved), and uses misc 1 as the Radian 230 V flag, where OutBack uses 128.
- Both parsers give Radian the FX error and warning tables, which swaps Phase Loss and Comm Fault.
- monitormate leaves FX current halving off by default. OutBack specifies it.

---

## 4. Modbus / SunSpec

### 4.1 Blocks

| DID | Block | Fields | What it holds |
|---|---|---|---|
| 1 | SunSpec Common | 8 | manufacturer, model, version, serial number, device address |
| 101 / 102 / 103 | SunSpec Inverter, single, split or three phase | 63 each | standard SunSpec inverter view: AC A/V/W/VA/VAR/PF/Hz, energy, DC side, cabinet temperatures, state, vendor events |
| 64110 | **OutBack** (the MATE3/AXS gateway itself) | 184 | firmware, network, e-mail, SD logging, time, AGS generator configuration, HUB info, battery and ambient temperatures, gateway errors |
| 64111 | Charge Controller (real time) | 28 | battery and array V/A, W, charger state, today's and lifetime kWh/Ah, max values, FM80 FET and enclosure temperatures |
| 64112 | Charge Controller Configuration | 78 | absorb, float, EQ and rebulk set points, MPPT, AUX modes, faults, serial number |
| 64113 / 64114 | FX Inverter real time / configuration | 62 / 58 | |
| 64115 | Split-phase Radian real time | 84 | per-leg currents and voltages, mode, flags, 6 internal temperatures, kWh by AC1/AC2 buy and sell, kW flows |
| 64116 | Radian configuration (also used by FXR) | 75 | |
| 64117 | Single-phase Radian real time (also used by FXR) | 72 | |
| 64118 | FLEXnet DC real time | 80 | all shunt currents and accumulators, SOC, today's min/max SOC, net Ah/kWh, charge factor and efficiency, historical charge and discharge maxima |
| 64119 | FLEXnet DC configuration | 38 | |
| 64120 | OutBack System Control | 42 | **commands**: start/stop bulk or EQ, AC use/drop, inverter mode, grid-tie mode; global set points; AGS state and generator run history |
| 64255 | OPTICS packet statistics | 58 | cloud-link diagnostics |
| 1001–1433 | "UPS Inverters" point list | 413 | a flat list of relays, inputs and values for OutBack UPS products. It is not a SunSpec block, and the DIDs are point numbers. Ignore it unless you own one. |

### 4.2 Reading the map

1. Holding registers start at **40000**. Registers 40000–40001 hold `0x5375 0x6E53` ("SunS"). Each block that follows starts with `DID`, then `Length` (the number of registers after these two). A block with DID `0xFFFF` and length 0 ends the chain. Walk the chain once to learn the base address of every block.
2. **Repeated blocks.** A system with three charge controllers has three DID-64111 blocks, so tell them apart by their `*_Port_number` field. Store `(DID, port)` as the device key, never the base address. Base addresses change when devices are added.
3. **Offsets** in the dictionary are 1-based within the block, with `DID` at offset 1. The absolute address is the block base + offset − 1.
4. **Scale factors.** A value's `scale_factor` column names an `*_SF` register in the same block. The engineering value is `raw × 10^SF`. Read SF registers once per session; they are constants. An `int16`/`uint16` value of `0x8000`/`0xFFFF` means "not implemented" (SunSpec convention).
5. **Types:** `uint32` and `Address` use 2 registers, most-significant word first. `string (n)` is n ASCII bytes, 2 per register, padded with NUL.
6. **Writing** requires `OutBack_Write_Password` to be written first. Never log the write-only password fields.

### 4.3 Columns added in the machine-readable dictionary

| Column | Meaning |
|---|---|
| `role` | `measurement` (sensed or derived physical value) · `setting` (R/W configuration) · `status` (read-only state, enum, firmware) · `status_flags` (bitfield) · `write_only` (passwords and commands) · `scale_factor` · `block_header` · `identity` (strings, serial numbers) · `constant` |
| `aggregation` | for measurements: `instantaneous` · `daily_total` · `daily_min` / `daily_max` · `lifetime_total` · `lifetime_max` · `accumulated_since_reset` · `min/max_since_reset` · `elapsed_since_event` · `energy_counter` (kWh/Ah register whose reset policy the source does not state) |
| `subject` | the physical thing the value is about: `Battery`, `PhotovoltaicArray`, `ACInput`, `ACOutput`, `ElectricalGrid`, `EngineGenerator`, `ShuntA/B/C`, `InternalComponent`, or the device itself. This is inferred from the field name, so **review it**. |
| `quantity`, `unit_canonical`, `sumo_unit` | the physical dimension and unit; `*` marks a SUMO unit that does not exist yet |
| `enum_values` | code → meaning, parsed from the description (97 fields) |
| `bitfield` | true if `modbus_bitfields.csv` defines its bits |
| `sumo_pattern` | a SUO-KIF template for asserting one reading (section 5) |
| `source_note` | a problem in OutBack's spreadsheet (section 4.4) |

### 4.4 Known defects in OutBack's map

- `OutBack_Minor_Firmware_Number` gives End 6, but its size is 1. It is offset 5 only.
- `OutBack_System_Name` gives End 191, but it is a string(60) of size 30 (offsets 167–196). The next field starts at 197, so the size is right and the End value is stale from before the 2018 revision.
- `GSconfig_*` offsets 60–66 in DID 64116 have End = Start − 1, a copy slip in the sheet. Use Start and Size 1.
- `CC_Lifetime_kAmp_Hours` gives units "Amps", but the value is kAh.
- The `scale_factor` given for `CC_Array_Current` is the *power* SF, and for the CC temperatures it is the power SF rather than `CC_Temp_SF`. These look like OutBack errors, so verify them on a live unit.
- `OB_Gen_Last_Run_Start_Time_GMT` is given in "Seconds" but is a **timestamp** (seconds since the epoch, GMT), not a duration.

---


---

## 5. Mapping to SUMO

The new terms are in [kif/EnergySystems.kif](kif/EnergySystems.kif). The file carries the standard SUMO header, and every term has `documentation` (with `&%` links that all resolve), a `termFormat`, and, for devices, the everyday human use that the term serves.

### 5.1 Principles

1. **Instances vs. readings.** Each device on the HUB is an instance, keyed by (DID, port) or by (device type, port) in the Data Stream, for example `CC4`, an instance of `OutBackFLEXmax`. Each reading becomes a fact about that instance, or about its battery, array, grid connection or generator. Field names are not SUMO terms.
2. **Measurements** use SUMO's idiom, `(measure ?Thing (MeasureFn ?Value ?Unit))`. Following ElectricalEngineering.kif, a current is a measure of an `ElectricTransmission` (`GridImport`, `GridExport`, `Charging`) or of the battery. State of charge has its own relation, `stateOfCharge`.
3. **Codes become attributes.** Each mode, stage, fault or warning code is asserted with `(deviceState ?Dev ?Attr)`, one fact per set bit. `contraryAttribute` makes the modes and the stages mutually exclusive, so contradictory data shows up as an inconsistency.
4. **Aggregates carry their interval.** `daily_max` and `lifetime_max` values become `(maxMeasureDuring ?Thing ?Interval ?Q)`, and minima become `minMeasureDuring`.
5. **Settings are targets.** For example, `(chargeStageTargetVoltage ?Charger AbsorbChargeStage (MeasureFn 58.4 Volt))` and `lowBatteryCutOutVoltage`, which you can compare with measured values.
6. **Decoding metadata is never asserted**: scale factors, block headers, checksums, passwords.

The `sumo_pattern` column of the register CSV and the `sumo_attribute` column of the codes CSV give the template for each field.

### 5.2 Snapshots and time

sigma-rs translates to first-order TPTP, which **drops every formula with a formula-valued argument**, including all `holdsDuring` statements. I confirmed this from the generated TPTP: neither a `holdsDuring` hypothesis nor a `holdsDuring` conjecture reached Vampire. The file therefore states each state rule twice:

- inside `holdsDuring`, for the temporal record (the time-series knowledge base, or a higher-order prover);
- untimed, for **snapshot reasoning**: assert one sample's facts (or one 5-minute summary's) without `holdsDuring` in a `--session`, ask, then discard.

Snapshot reasoning is what the monitoring pipeline should use. It is fast, and each question is about the system as it is now.

### 5.3 What's in EnergySystems.kif

| Kind | Terms |
|---|---|
| Units | `AmpereHour` (= 3600 `Coulomb`), `WattHour` (= 3600 `Joule`; 1000 per `KilowattHour`), `VoltAmpere`, `KilovoltAmpere`, `VoltAmpereReactive` |
| Relations | `stateOfCharge` (0–100), `ratedChargeCapacity`, `chargeStageTargetVoltage`, `averageStageChargingPower`, `lowBatteryCutOutVoltage`, `maxMeasureDuring`, `minMeasureDuring` |
| Devices | `PhotovoltaicArray`, `SolarChargeController`, `MPPTChargeController`, `InverterCharger` (a `PowerInverter` and a `Charger`), `CurrentShunt`, `BatteryMonitor`, `PowerSystemController`, `EngineGenerator`, `AutomaticGeneratorStartController`, `SolarBatteryPowerSystem` |
| Energy flows | `GridImport`, `GridExport` |
| Charge stages | `ChargeStageAttribute`: `BulkChargeStage`, `AbsorbChargeStage`, `FloatChargeStage`, `EqualizeChargeStage`, `SilentChargeStage` |
| Battery chemistries | `LeadAcidBattery` (flooded `LeadAcidWetBattery`, sealed `ValveRegulatedLeadAcidBattery`: `AbsorbentGlassMatBattery`, `GelBattery`), `LithiumIonBattery` (`LithiumIronPhosphateBattery`), `EqualizableBattery`; class-level relations `recommendedChargeStageVoltagePerCell`, `nominalCellVoltage`, `chargeVoltageTemperatureCoefficient`, `recommendedStorageStateOfCharge`, `monthlySelfDischargePercent` |
| Battery management | `BatteryManagementSystem` (`Centralized…`, `Distributed…`, `Modular…`), `ProtectionCircuitModule`, `SmartBatteryPack`, `BatteryCell`; relations `managedBattery`, `stateOfHealth` (0–100), `maximumCellVoltage`, `minimumCellVoltage`, `chargingTemperatureRange`, `chargeCurrentLimit`, `dischargeCurrentLimit`; `BatteryProtectionAttribute` (charge-inhibiting and/or discharge-inhibiting): `CellOverVoltageProtection`, `CellUnderVoltageProtection`, `ChargeOverCurrentProtection`, `DischargeOverCurrentProtection`, `OverTemperatureProtection`, `UnderTemperatureProtection`, `GroundFaultProtection`; processes `CellBalancing` (`PassiveCellBalancing`, `ActiveCellBalancing`) |
| Inverter modes | `InverterModeAttribute`: `InvertingMode`, `InverterSearchMode`, `InverterSupportMode`, `GridSellMode`, `PassThroughMode` (plus SUMO's `DeviceOff`); `ACInputInUse`, `ACInputDropped` |
| Inverter input modes | `InverterInputModeAttribute`: `GeneratorInputMode`, `SupportInputMode`, `GridTiedInputMode`, `UPSInputMode`, `BackupInputMode`, `MiniGridInputMode`, `GridZeroInputMode`; relation `inverterInputMode` (single-valued: the mode of the input in use) |
| Faults (13) | `PowerSystemFaultAttribute`: `LowACOutputVoltageFault`, `StackingFault`, `OverTemperatureFault`, `LowBatteryVoltageFault`, `HighBatteryVoltageFault`, `PhaseLossFault`, `ShortedOutputFault`, `ACBackfeedFault`, `HighArrayVoltageFault`, `ShortedBatteryTemperatureSensorFault`; from section 12, `InternalInverterFault` (mode 90), `GeneratorStartFault` (mode 91, AGS Error) and `FaultInputActiveFault` (FLEXmax 100 and Extreme fault bit 8) |
| Warnings (8) | `PowerSystemWarningAttribute`: AC input frequency high/low, AC input voltage high/low, input current limit exceeded, temperature sensor failure, communication error, fan failure |
| OutBack products | `OutBackPower` (a `Corporation`) as the `manufacturer` of `OutBackMATE3`, `OutBackFLEXmax`, `OutBackMX60`, `OutBackFLEXnetDC`, `OutBackFXInverter`, `OutBackFXRInverter`, `OutBackRadianInverter` |
| Fault causes (section 12) | `faultCausedBy` (a device, its fault or warning, and the process that caused it), `typicalFaultCause` (a process class that can cause a fault or warning); where causes act: `acOutputConductor`, `communicationCable`, `temperatureSensorCable`, `faultInputDevice`, `generatorStartCommanded` |
| Site descriptions (section 11) | `hubPort`, `ratedContinuousPower`, `nominalVoltage`, `cellsInSeries`, `panelCount`, `panelRatedPower`, `suppliesPowerTo`, `monitoredBattery`, `shuntChannelMeasures`, `statePowerRange`, `peakPowerRange`, `stateDurationRange`, `loadProfile`; the observation `reportsOnHubPort`; disjointness of the FX, FXR and Radian classes and of inverter/chargers, charge controllers and battery monitors |

Rules include:

- a fault on an inverter means it is not inverting;
- **fault and warning criteria** (section 5a of the file, from the FXR manual's Tables 7–9 and pp. 22–23). They are stated over three groups of new relations:
  - readings: `acOutputVoltage`, `acOutputCurrent`, `acInputVoltage`, `acInputFrequency`, `acInputCurrent`, `sensorReading`;
  - limits: `lowBatteryCutInVoltage`, `highBatteryCutOutVoltage`, `highBatteryCutInVoltage`, `minimumACOutputVoltage`, `maximumOutputSurgeCurrent`, `acInputVoltageAcceptanceRange`, `acInputFrequencyAcceptanceRange`, `acInputCurrentLimit`, `maximumOperatingTemperature`, `maximumArrayVoltage`, `fanOnTemperature`, `validReadingRange`, `minimumSensorResistance`, `communicationTimeout`;
  - structure: `stackedWith`, `StackMasterRole`, `acInputSource` and `acOutputSuppliedBy`.

  The criterion for each state:

| State | Criterion |
|---|---|
| `LowACOutputVoltageFault` | inverting with output voltage below `minimumACOutputVoltage` |
| `ShortedOutputFault` | output current above `maximumOutputSurgeCurrent` |
| `ACBackfeedFault` | the output is driven by something other than the inverter, and other than the AC input source it is passing through |
| `StackingFault` | stacked inverters, none of them `StackMasterRole` |
| `PhaseLossFault` | a stacked inverter is told by its master to transfer, and finds no AC source, or a different one, at its input |
| `LowBatteryVoltageFault` | battery below `lowBatteryCutOutVoltage` for 5 minutes while inverting on its own; cleared by 10 minutes above `lowBatteryCutInVoltage` |
| `HighBatteryVoltageFault` | battery above `highBatteryCutOutVoltage`; it ends once the battery falls to the `highBatteryCutInVoltage` (state the cut-in equal to the cut-out for an inverter that restarts straight away) |
| `OverTemperatureFault` | the device, or a part of it, above its `maximumOperatingTemperature` (FXR: transformer 125 °C, output FETs and capacitors 95 °C) |
| `HighArrayVoltageFault` | array voltage above the controller's `maximumArrayVoltage` |
| `ShortedBatteryTemperatureSensorFault` | the charger's temperature sensor below its `minimumSensorResistance` |
| `ACInputFrequencyHigh/LowWarning`, `ACInputVoltageHigh/LowWarning` | the AC source outside the acceptance range (each warning implies a live source) |
| `InputCurrentLimitExceededWarning` | AC input current above `acInputCurrentLimit` |
| `TemperatureSensorFailureWarning` | an internal sensor reading outside its `validReadingRange` |
| `FanFailureWarning` | the device above its `fanOnTemperature` with its fan not on |
| `CommunicationErrorWarning` | nothing received from the controller or the bus for longer than `communicationTimeout` |

  A condition that stops the device concludes `faultCriterionMet`. A bridging rule then puts the device in the fault state in the `ImmediateFutureFn` of the interval, because the cause and the stopped state do not hold at the same moment.

  Conditions that persist while the device is stopped (high battery or array voltage, heat) conclude the `deviceState` directly;

- pass-through implies AC in use;
- input modes (FXR manual pp. 14–21): selling only in Grid Tied; support only in Support; GridZero never charges (no bulk, absorb, float or equalize); UPS never searches; one input mode at a time;
- sell mode implies a `GridExport` with the inverter as instrument;
- silent means not charging;
- within one charge cycle, the average charging power is highest in bulk, lower in absorb and lowest in float (`averageStageChargingPower`), and a charger's absorb target voltage is above its float target;
- a charger in float whose battery falls below its `rebulkVoltage` starts a new bulk charge, and the rebulk voltage is below the float voltage (every FLEXmax has one);
- a `CurrentShunt` has a resistance under 0.01 Ω (0.1 mΩ for a FLEXnet DC's). The voltage across it is, in size, the current through it times its resistance, and it is positive while current flows into the battery and negative while it flows out;
- equalization is only for an `EqualizableBattery`: flooded lead-acid is one, lithium-ion (including LiFePO4) never is, and sealed VRLA is not unless its maker approves. Equalizing a LiFePO4 bank is therefore flagged as inconsistent;
- battery management (section 9 of the file, after Wikipedia's [Battery management system](https://en.wikipedia.org/wiki/Battery_management_system)):
  - **Protection states.** The BMS enters the matching protection state when a cell reads above `maximumCellVoltage` or below `minimumCellVoltage`, when the battery's temperature is outside `chargingTemperatureRange`, or when the current is above the `chargeCurrentLimit` or `dischargeCurrentLimit`.
  - **What each state stops.** A charge-inhibiting state means no `Charging` of the managed battery, and a discharge-inhibiting one no `Discharging`. Over-temperature and ground faults stop both. Under-voltage still allows charging, which is how the battery recovers.
  - **Balancing.** Cell balancing is the lithium counterpart of equalization.
  - **Reporting.** When a LiFePO4 bank's BMS reports through the MATE3 or a CAN link, its cell voltages, temperatures, CCL/DCL and SOH can be stated with these terms;
- causes of faults and warnings (section 12 of the file), in three layers. The monitor's simulator uses the same causes (`data/fault_catalog.json`).
  - `faultCausedBy` means the device is in the state and the cause began no later than the state. A process that `causes` a cause is a cause too.
  - Mechanism rules, which hold without exception:
    - a `ShortCircuit` through an inverter's `acOutputConductor` meets the `ShortedOutputFault` criterion;
    - a short through a charger's `temperatureSensorCable` gives `ShortedBatteryTemperatureSensorFault`;
    - a damaged `communicationCable` gives `CommunicationErrorWarning` (and a stacking error for a stacked inverter);
    - an `EngineGenerator` that is damaged, or has no `Fuel` in any of its parts, does not run, and an AGS that calls for it meets the `GeneratorStartFault` criterion;
    - a running source connected to an inverter's output wiring `acOutputSuppliedBy` it, which meets the `ACBackfeedFault` criterion;
    - a damaged inverter is in `InternalInverterFault`;
    - a battery on `Fire` puts its BMS in `OverTemperatureProtection`;
    - a device on the fault input of a charge controller puts the controller in `FaultInputActiveFault` and the silent stage.
  - Event rules, in SUMO's `modalAttribute … Possibility` style:
    - `Chewing` by a `Rodent` can short or damage a `Wire` or `Cable`;
    - `Flooding` can short an `ElectricalOutlet`, and `Impacting` (a nail) can short a `PowerCable`;
    - a `LightningStrike` can cause a `VoltageSpike`;
    - a `Windstorm` can fell a `Tree` onto a cable;
    - `Fire`, `ForestFire`, a `Nest` in a vent and a `DustStorm` can heat or damage devices;
    - `Snow` can stop an array generating;
    - `Hailing` can damage a `SolarPanel`, and a damaged panel can arc;
    - `Cooling` can raise an array's voltage above its controller's limit;
    - `Condensing` can lead to `Corrosion` of a cable.
  - 35 `typicalFaultCause` facts cover every simulator cause that has a SUMO process class. Overloads, governor failures and failing voltage regulators are device states rather than processes, so the criteria of section 5a cover them;
- chemistry facts per cell at 25 °C (section 8 of the file):

| Chemistry | Absorb V/cell | Float V/cell | Equalize V/cell | Other |
|---|---|---|---|---|
| Flooded lead-acid | 2.40–2.45 | 2.25–2.30 | 2.58–2.67 | 2 V nominal; −3.9 mV/°C/cell compensation; about 5 %/month self-discharge |
| AGM | — | 2.25–2.30 | not equalized | needs temperature compensation |
| Gel | — | about 2.175 (13.05 V per 12 V) | not equalized | an AGM profile gasses it |
| LiFePO4 | 3.55–3.60 (15–30 min) | none, or 3.30–3.35 storage float | never | no temperature compensation; store at 40–60 % SOC; 1–3 %/month |

  Sources (a battery's datasheet overrides these values):

  - Banshee Battery, [Battery Float Voltage: Practical Settings for Every Chemistry](https://bansheebatteries.com/blogs/news/what-is-battery-float-voltage) (2026);
  - U. Ekpenyong, [Solar Battery Charging Stages Explained](https://eneronix.com/solar-battery-charging-stages-explained/) (Eneronix, 2026);
  - OutBack FXR operator's manual, "Equalization" and "Battery Temperature Compensation".

- SOC is bounded to 0–100;
- every `PhotovoltaicArray` has a `SolarPanel` part, and every `EngineGenerator` has an `InternalCombustionEngine` part;
- purpose rules: a charge controller charges a battery from an array, a battery monitor lets a person know the SOC, an AGS starts the generator to charge the battery.
- site descriptions (section 11):
  - HUB ports run 1–10 and hold one device each per system;
  - what the MATE3 reports on a port is what is plugged into it (`reportsOnHubPort` plus `hubPort` gives the device's class);
  - a battery reads between 0.7 and 1.4 times its `nominalVoltage`;
  - an array's `ratedContinuousPower` is its `panelCount` times its `panelRatedPower`;
  - a charge controller's shunt never carries current drawn from the battery.

  So a description that says an inverter on port 1 is a Radian, when the MATE3 reports an FXR record there, is inconsistent, and Vampire proves it. Likewise for a "24 V" bank measured at 53.3 V. The same statements with the right class or voltage give no contradiction.

### 5.4 Validation (2026-12-20)

- **Syntax and semantics:** `sumo validate`, with the file loaded on top of the 52 CI constituents of full SUMO, reports **0 errors and 0 warnings** in `EnergySystems.kif`. The counts elsewhere were unchanged at 481 errors and 2,108 warnings.
- **Terms and links:** every symbol used is defined, and all 108 `&%` links resolve. (Rechecked after the battery-chemistry and battery-management sections were added: still 0 errors and 0 warnings; 131 `&%` links.)
- **Section 12 (2026-12-22):** with `ElectricalEngineering.kif` loaded too (it defines `ShortCircuit`, `VoltageSpike`, `ElectricArc`, `HeatSink` and `PowerInverter`), `sumo validate` reports no errors or warnings in the file. The same check found 6 errors in section 11, all from `\"` escapes in two documentation strings that SUO-KIF does not allow; they now use single quotes. All 45 `&%` links in section 12 resolve.
- **A stale KB made every TFF query prove.** The copy of SUMO in `~/.sigmakee/KBs` was older than the SUMO repository. Its `Economy.kif` axiom about `OrganicObjectFn` made every class non-empty, which contradicts the `DayFn` bound of 31 days. The repository fixed that axiom on 2026-11-05 (commit `787259d4`), and the KB copy was refreshed from the repository on 2026-12-22. The section 12 tests were first run with `--lang fof` to avoid the contradiction; after the refresh, all 24 give the same results with the default language choice.
- **Documentation backed by axioms (2026-12-26):** every `&%` term a definition mentions is now linked to the defined term by an axiom, directly or through one other specific term. Where a claim could be stated, it was. For example:
  - Each voltage, current and frequency relation takes its quantity in `Volt`, `Ampere` or `Hertz`.
  - Support input mode goes into support above the input current limit.
  - UPS and Backup modes invert from the battery when the AC source fails.
  - An MPPT controller's array voltage is above its battery's while it charges.
  - Typical power ranges are `Likely` draws.

  Where a claim could not be stated, the definition was narrowed. The idle-power comparisons of the UPS and Backup modes were dropped, and unit names in explanatory asides became plain words.

  Later the same day, two more parts were formalized:
  - **Mini Grid.** `miniGridConnectVoltage` and `miniGridConnectDelay` were added. The inverter connects to the grid after the battery has stayed below the set point for the delay, only then, and disconnects when its charger reaches float. Off the grid, it inverts from the battery.
  - **Charge stages.** For a battery with one charger and no remote temperature sensor, the battery is at or below the absorb target in bulk and absorb, and at or below the float target in float. While absorb holds the target voltage, the charging current does not rise. While float holds the float voltage, the state of charge does not change.

  `stateCriterionMet` generalizes `faultCriterionMet` to state changes such as connecting to the grid.

  What remains prose: that bulk delivers "as much current as it can" is stated only as "not yet holding a voltage", along with the 80 percent figure at the end of bulk and OutBack's advice on when to use Mini Grid.
- **Prover tests** (Vampire subprocess, 30 s):

| Test | Result |
|---|---|
| ∀x MPPTChargeController(x) → Charger(x) | Proved |
| ∀x OutBackRadianInverter(x) → PowerInverter(x) ∧ Charger(x) | Proved |
| Snapshot: FX inverter with `LowBatteryVoltageFault` ⊢ not `InvertingMode` | Proved |
| Same without the fault (negative control) | Not proved (timeout), as it should be |
| Radian with `OverTemperatureFault` and `InvertingMode` | Inconsistent, so the data is flagged |
| `stateOfCharge Batt1 150` | Inconsistent, so it is flagged |
| FXR in `PassThroughMode` ⊢ `ACInputInUse` | Proved |
| Radian in `GridZeroInputMode` and `GridSellMode` | Inconsistent, so it is flagged |
| Same in `GridTiedInputMode` (negative control) | Not proved (timeout), as it should be |
| FXR in `GridSellMode` ⊢ not `GeneratorInputMode` | Proved |
| FXR in `BackupInputMode` and `InverterSupportMode` | Inconsistent, so it is flagged |
| Radian in `GridZeroInputMode` and `FloatChargeStage` | Inconsistent, so it is flagged |
| Same in `SilentChargeStage` (negative control) | Not proved (timeout), as it should be |
| FXR in `UPSInputMode` ⊢ not `InverterSearchMode` | Proved |
| FXR with two input modes at once | Inconsistent, so it is flagged |
| One cycle with bulk 500 W and float 600 W | Inconsistent, so it is flagged |
| Bulk 500 W, absorb 300 W, float 20 W (negative control) | Not proved (timeout), as it should be |
| FLEXmax with absorb target 13.2 V below float target 13.6 V | Inconsistent, so it is flagged |
| FXR equalizing a `LithiumIronPhosphateBattery` | Inconsistent, so it is flagged |
| FXR equalizing a `LeadAcidWetBattery` (negative control) | Not proved (timeout), as it should be |
| Charger in `EqualizeChargeStage` ⊢ its battery is not a `LithiumIonBattery` | Proved |
| ∀x AbsorbentGlassMatBattery(x) → LeadAcidBattery(x) | Proved |
| One battery both `GelBattery` and `LithiumIronPhosphateBattery` | Inconsistent, so it is flagged |
| BMS on a LiFePO4 pack with max 3.65 V/cell; a cell at 3.70 V ⊢ `CellOverVoltageProtection` | Proved |
| Same cell at 3.40 V (negative control) | Not proved (timeout), as it should be |
| Cell at 3.70 V while the pack is charging | Inconsistent, so it is flagged |
| Cell at 3.40 V while charging (negative control) | Not proved (timeout), as it should be |
| Cell at 2.40 V (below 2.5 V) while charging (negative control: under-voltage allows charging) | Not proved (timeout), as it should be |
| Cell at 2.40 V ⊢ no `Discharging` of the pack | Proved |
| Charging at 120 A with a `chargeCurrentLimit` of 100 A ⊢ `ChargeOverCurrentProtection` | Proved |
| Charging at −5 °C with a charging range of 0–45 °C | Inconsistent, so it is flagged |
| `OverTemperatureProtection` ⊢ no `Discharging` | Proved |
| `stateOfHealth` 120 | Inconsistent, so it is flagged |
| ∀b SmartBatteryPack(b) → ∃m BatteryManagementSystem(m) ∧ part(m, b) | Proved |
| FXR battery 67 V with a 66 V high cut-out ⊢ `HighBatteryVoltageFault` | Proved |
| Same fault reported at 52 V, with a 64 V high cut-in | Inconsistent, so the report is flagged (without a cut-in, a stopped inverter's state below the cut-out depends on what came before, so there is no contradiction) |
| 56.0 V, cut-out 58 V, cut-in 56.8 V ⊢ no `HighBatteryVoltageFault` | Proved |
| 57.5 V, between that cut-in and cut-out, for fault or no fault (negative control) | Neither proved (timeout), as it should be |
| High cut-in 59 V above the 58 V cut-out | Inconsistent |
| Rebulk 55 V above a 54.4 V float | Inconsistent; at 52 V (negative control), no contradiction |
| 0.5 Ω `CurrentShunt` | Inconsistent; at 0.0001 Ω (negative control), no contradiction |
| −0.01 V across a shunt while 100 A flows into the battery | Inconsistent; while it flows out (negative control), no contradiction |
| 0.02 V across a 0.0001 Ω shunt carrying 100 A | Inconsistent; at 0.01 V (negative control), no contradiction |
| AC input voltage of 120 `Ampere`; absorb target of 57 `Ampere`; AC output current of 25 `Volt`; AC input frequency of 60 `Volt` | Inconsistent, so each is flagged; 120 `Volt` and 60 `Hertz` (negative controls), no contradiction |
| `SupportInputMode` with a generator, 20 A input limit, 25 A output ⊢ `InverterSupportMode` | Proved; at 15 A (negative control), not proved (timeout) |
| `InverterSupportMode` with no AC input source | Inconsistent, so it is flagged |
| `UPSInputMode`, no AC source, on and not faulted ⊢ `InvertingMode` | Proved; when the inverter is off (negative control), not proved (timeout) |
| FLEXmax in bulk from a 40 V array into a 52.8 V battery | Inconsistent (an MPPT controller only steps down); from 86 V (negative control), no contradiction |
| `examples/site.kif` and the private site description, all statements | No contradiction (60 s) |
| 24-cell `LeadAcidWetBattery` ⊢ nominal 48 V | Timeout through `sumo ask`. Run directly in Vampire, the TPTP proves 48 V and rejects 50 V once `(nominalCellVoltage LeadAcidBattery 2)` is selected and a numeral is typed as an `Integer` (see the note below the table) |
| The unit, support, failover and MPPT rows above, rerun with `-uwa one_side_interpreted` | Same results |
| *Mini Grid and charge stages (2026-12-26, Vampire with `-uwa one_side_interpreted`, 60 s):* | |
| `MiniGridInputMode`, grid present, battery at most 49.5 V for 15 min, connect voltage 50 V, delay 10 min ⊢ the criterion for `ACInputInUse` | Proved; at 50.5 V, or over 5 min (negative controls), not proved (timeout) |
| `MiniGridInputMode`, `ACInputInUse` and `FloatChargeStage` ⊢ the criterion for `ACInputDropped` | Proved; in `BulkChargeStage` (negative control), not proved (timeout) |
| `MiniGridInputMode` off the grid, on and not faulted ⊢ inverting or searching | Proved; while `ACInputInUse` (negative control), not proved (timeout) |
| FLEXmax, the battery's only charger, no temperature sensor, absorb target 54.8 V: in bulk or absorb with the battery at 55.5 V | Inconsistent, so each is flagged; in bulk at 53.0 V (negative control), no contradiction |
| Same in absorb at 55.5 V with a second charger on the battery (negative control) | No contradiction: the rule is only about a battery's only charger |
| Float target 54.4 V, battery at 54.6 V | Inconsistent; at 54.4 V (negative control), no contradiction |
| `tests/test_prover_section12.py` after these changes | 24 passed |
| Battery 60 V (negative control) | Not proved (timeout), as it should be |
| Inverting at 95 V output, minimum 108 V ⊢ low-output criterion met | Proved |
| 120 A output, 70 A surge limit ⊢ shorted-output criterion met | Proved |
| Generator driving the output, not the input ⊢ backfeed criterion met | Proved |
| Battery at most 44 V for 6 min, cut-out 46 V ⊢ low-battery criterion met | Proved |
| Same over 3 min (negative control) | Not proved (timeout), as it should be |
| Transformer at 130 °C, limit 125 °C ⊢ `OverTemperatureFault` | Proved (the chain on to "not inverting" timed out) |
| Array at 160 V on a 150 V controller ⊢ `HighArrayVoltageFault` | Proved |
| Temperature sensor at 2 Ω, minimum 100 Ω ⊢ `ShortedBatteryTemperatureSensorFault` | Proved |
| 52 Hz input, range 55–65 Hz ⊢ `ACInputFrequencyLowWarning` | Proved |
| `ACInputVoltageLowWarning` ⊢ some AC input source is present | Proved |
| 35 A input, 30 A limit ⊢ `InputCurrentLimitExceededWarning` | Proved |
| 70 °C, fan-on 60 °C, fan off ⊢ `FanFailureWarning` | Proved |
| Same at 50 °C (negative control) | Not proved (timeout), as it should be |
| Sensor reading 300 °C, valid −40 to 150 °C ⊢ `TemperatureSensorFailureWarning` | Proved |
| *Section 12, fault causes (sumo 2.4.5, Vampire, 30 s unless noted, with `ElectricalEngineering.kif`; `tests/test_prover_section12.py`):* | |
| Short circuit through an inverter's output conductor ⊢ `ShortedOutputFault` criterion | Proved |
| Same short through another wire (negative control) | Not proved (timeout), as it should be |
| Rat's `Chewing` that `causes` that short, inverter in the fault ⊢ the chewing is a `faultCausedBy` cause | Proved (120 s: see type guards below) |
| Same chewing without `causes` (negative control) | Not proved (timeout), as it should be |
| `faultCausedBy` a short ⊢ not `InvertingMode` | Proved |
| Short through a charger's temperature sensor cable ⊢ `ShortedBatteryTemperatureSensorFault` | Proved |
| Damaged communication cable ⊢ `CommunicationErrorWarning`; for a stacked inverter, the `StackingFault` criterion | Proved |
| Undamaged cable (negative control) | Not proved (timeout), as it should be |
| AGS calls for a damaged generator ⊢ `GeneratorStartFault` criterion; a damaged generator ⊢ not `DeviceOn` | Proved |
| AGS calls for a running generator (negative control) | Not proved (timeout), as it should be |
| Running generator wired into the output, inverter not using AC input ⊢ `acOutputSuppliedBy`, then the `ACBackfeedFault` criterion | Proved |
| Rapid-shutdown device on the fault input is on ⊢ `FaultInputActiveFault` ⊢ `SilentChargeStage`; the fault on a non-controller is inconsistent | Proved |
| Damaged inverter ⊢ `InternalInverterFault` and not `InvertingMode` | Proved (the second needed the composed rule; the two-step chain timed out) |
| Battery on `Fire` ⊢ its BMS in `OverTemperatureProtection` | Proved |
| `Heating` of an over-temperature inverter, and a `ForestFire` that `causes` the heating ⊢ both are causes | Proved |
| `typicalFaultCause Chewing BulkChargeStage` (not a fault or warning) | Inconsistent, so it is flagged |
| ∀ device, state and process with those types: `faultCausedBy` ⊢ `deviceState` | Proved |
| The modal event rules (possibilities) | Not tested: the FOF and TFF translations drop `modalAttribute` |
| 2 `AmpereHour` = 7200 `Coulomb` | Timeout with Vampire's default options; proved with `-uwa one_side_interpreted` (see the note below the table) |

Two sigma-rs behaviours shaped how the rules are written:

- **No distinct names.** SUO-KIF doesn't assume that different constant names denote different things, so a rule like "the mode must equal `GridTiedInputMode`" can't refute GridZero. The input-mode rules therefore list the excluded modes explicitly, and the file states the 21 pairwise disequalities of the modes.  For the same reason it states that `Volt`, `Ampere` and `Hertz` are different, so that each voltage, current and frequency relation, which requires its quantity in that unit, can reject a quantity in another.
- **Two-step chains time out.** Each BMS rule proves alone (reading → protection state; protection state → no charging), but the chain did not finish in 30 s, so section 9 also states the composed snapshot rules directly.
- **Type guards (sumo 2.4.5).** Every translated rule now applies only to arguments of the types its relations declare. A rule about `(faultCausedBy ?D ?F ?P)` fires only when ?D is provably a `Device`, ?F a `DeviceStateAttribute` and ?P a `Process`. Universally quantified test conjectures must therefore state those types. Facts whose type follows only through a long subclass chain need more time: the rat test proves in 120 s, because `Chewing` is a `Process` only by way of `BodyMotion` and `Motion`. Under 2.4.1, both proved in 30 s without these changes.
- **Unit conversions need unification with abstraction.** Arithmetic over `MeasureFn` translates correctly to TFF (`$product`, `$to_real`). But Vampire's default ordering keeps `MeasureFn($product(X,3600),Coulomb)` as the larger side of the `AmpereHour` equation, so `7200.0` never unifies with it. `vampire -uwa one_side_interpreted` proves the conversion, and the same option let the charge-stage voltage rules fire. `sumo ask --backend subprocess` doesn't pass it, so these tests ran with `SIGMA_VAMPIRE` pointing at a wrapper that adds it.
- **Numerals and type guards.** A rule guarded on `(instance ?N PositiveInteger)`, such as the nominal-cell-voltage rule through `cellsInSeries`, can't fire, because nothing in the problem says a `$int` numeral is an `Integer`. Adding `![X:$int] : s__instance__0InPred(X,s__Integer)` fixes it.
- **An `ElectricalGrid` is not an `Object`.** It is a `PhysicalSystem`, so `(origin ?X ?GRID)` and `(acInputSource ?I ?GRID)` were ill-typed, and the type guards blocked them. `acInputSource` now takes any `Physical`. The grid-import, charging, load-power and solar-purpose rules name a `systemPart` of the system as the origin.
- **`SingleValuedRelation` isn't used by the prover.** Its general axiom uses row variables and was not selected, so the file also states single-valuedness of `inverterInputMode` directly.

**Contradiction audit (`sumo audit`).** Two audits were run:

- **First (2026-12-20):** all 158 sentences the file had then.
- **Second (2026-12-20 to 21):** all 362 sentences of the current file, including the battery-chemistry, battery-management, load-profile and fault-criteria sections. It ran against full SUMO plus `ApplianceLoadProfiles.kif`, once with Vampire (30 s per neighbourhood) and once with the native prover (10 s).

No run found a contradiction. However, every neighbourhood hit its time limit (0 saturated clean), so the result is *no contradiction found*, not a proof of consistency.

The prover tests above give the stronger evidence: they show that the intended inconsistencies are detected and that the negative controls stay open.

### 5.5 Worked example: one charge-controller record

Data Stream `04,3,00,22,14,086,034,4,00,000,02,528,0071,000,066` (the checksum is the digit sum, 66), as a snapshot:

```lisp
(instance CC4 OutBackFLEXmax)
(instance Batt1 RechargeableBattery)
(instance PV1 PhotovoltaicArray)
(connected CC4 Batt1)
(connected PV1 CC4)
(measure PV1 (MeasureFn 86 Volt))         ; field 5
(measure Batt1 (MeasureFn 52.8 Volt))     ; field 11 x 0.1
(deviceState CC4 BulkChargeStage)         ; field 10 = 02
(exists (?C)
  (and
    (instance ?C Charging)
    (instrument ?C CC4)
    (destination ?C Batt1)
    (measure ?C
      (MeasureFn 22.4 Ampere))))          ; fields 3 + 7/10
```

These are rules you can state once and have checked against every snapshot. Examples: *a controller in bulk whose battery is already above its absorb `chargeStageTargetVoltage` is misbehaving*; *no AC input and SOC below the AGS threshold means the generator should be starting*.

### 5.6 Pipeline (the "more capable app.js")

As built in [`monitor/`](monitor/README.md) (§5.8):

```
MATE3 ── Data Stream, UDP, 1 Hz (--udp) ───┐
      ── Dev_status.cgi, HTTP poll (--http)┤
      ── Modbus/TCP (not used yet) ────────┤
SD-card logs, captures (--replay) ─────────┘
                    │
                    ▼
  decoder (this dictionary: fields, checksums, code tables)
                    │
                    ▼
  store: the last 26 h of samples, and a 5-minute history (SQLite)
        │                     │                     │
        ▼                     ▼                     ▼
  dashboard, alerts   checks against the     KIF emitter
  (loadid guesses)    site description       (one snapshot or
                      (section 11)            summary at a time)
                                                    │
                                                    ▼
                                  sigma-rs: sumo ask -t <facts> <question>
```

### 5.7 Recognizing devices from load power

The MATE3 reports the total AC load, not the power of each device. [`loadid/`](loadid/README.md) makes a best guess at which household devices are running from that total. It states the guess with section 10 of `EnergySystems.kif`, and the per-class facts are in [`kif/ApplianceLoadProfiles.kif`](kif/ApplianceLoadProfiles.kif).

- **Load power.** For each FX or FXR inverter, and for each leg of a Radian, the load current is fields `inverter_current` + `buy_current` − `charger_current` (§3.2–3.3). Multiplying it by `ac_output_voltage` gives power, which is summed over inverters and legs.
- **Device knowledge.** [`data/appliance_load_profiles.json`](data/appliance_load_profiles.json) covers 53 SUMO device classes. That includes the powered appliance classes of `HouseholdAppliances.kif` that the sources give figures for (none of them covers a garbage disposer, food processor, food mixer, razor, foot spa or waffle iron), plus 11 new classes defined in section 10 (`CentralAirConditioner`, `WindowAirConditioner`, `HeatPump`, `ElectricWaterHeater`, `WellPump`, `SumpPump`, `SwimmingPoolPump`, `FurnaceBlower`, `Dehumidifier`, `ToasterOven`, `ElectricVehicleCharger`). For each class it gives:
  - one of seven `ElectricLoadProfile`s: cyclic motor, thermostatic resistive, short block, multi-stage cycle, modulated electronic, always-on baseline, long constant block;
  - its operating states, with power and duration ranges;
  - its standby power and peak surge.

  The figures come from [PowerCurves.txt](PowerCurves.txt) and the references it cites: Enphase, Blackstone, Sioux Valley Energy, Daft Logic, CWLP, Thief River Falls and Penn State. The Silicon Valley Power chart refused automated access. Power figures are sourced; most state durations are engineering estimates, as the JSON's `duration_basis` field says.

- **Statements produced:**
  - `(estimatedDeviceOperation ?DEVICE ?INTERVAL ?CONFIDENCE)` with a confidence from 0 to 1, deliberately not `deviceState`, because it is a guess;
  - `(averageLoadPower ?SYSTEM ?INTERVAL ?WATTS)`;
  - `(electricalLoadOf ?DEVICE ?SYSTEM)`;
  - the interval's `BeginFn` and `EndFn` as SUMO dates.
- **FLEXnet DC input.** With `--dc-shunt A` (or `battery:A` for a whole-battery shunt), the load is taken from the FN-DC's shunt current (§3.5, 0.1 A, about 5 W at 48 V) times battery voltage. It is converted to AC load with an efficiency and offset fitted against the whole-amp AC measure over the samples where the inverter is only inverting. During pass-through from grid or generator the AC value is kept. On three simulated days this raised mean F1 from 0.62 to 0.77.
- **Accuracy with AC currents alone is limited by whole-amp currents** (about 120 W per step). On a simulated 18-hour day with the example inventory, large or distinctive appliances were found accurately: oven, kettle, hair dryer, vacuum, toaster, well pump and dishwasher. Loads under about 150 W, and pairs of devices of similar power, were not. Per-inventory calibration (`loadid calibrate`) gives those guesses correspondingly low confidence.

| KIF test (Vampire, 30 s) | Result |
|---|---|
| `(instance Fridge1 Refrigerator)` ⊢ `(loadProfile Fridge1 CyclicMotorLoadProfile)` | Proved |
| Same, for `ShortBlockLoadProfile` (negative control) | Not proved (timeout), as it should be |
| `estimatedDeviceOperation` with confidence 1.4 | Inconsistent, so it is flagged |
| `averageLoadPower` of −50 W | Inconsistent, so it is flagged |
| ∃ running range of `ElectricKettle` with a low end above 500 W, from the generated facts | Proved |
| ∀x WellPump(x) → Pump(x) ∧ ElectricDevice(x) | Proved |

### 5.8 Monitoring dashboard

[`monitor/`](monitor/README.md) is the "more capable app.js" of §5.6 in working form. It is a local web server that reads a MATE3 live, through the Data Stream (§2, §3) or its web status page (`--http`, §3.6), replays SD-card logs, or simulates a system. It decodes every inverter, charge controller and FLEXnet DC field with the code tables of §3. It shows state of charge and the power of solar, generator or grid, battery and loads, the devices `loadid` estimates are running (§5.7), and alerts. The alerts cover:

- the inverter error and warning bits and the charge controller fault bits;
- battery voltage against per-cell limits for the chemistry;
- low state of charge;
- equalization of a battery that must not be equalized, the `EqualizableBattery` rule of `EnergySystems.kif`;
- lithium charging temperature;
- overloads;
- unexplained load and stale or corrupted data.

The site's equipment can be edited in the browser and stored as JSON (`examples/site.json`), or described in SUO-KIF with the section-11 terms (`examples/site.kif`). A description replaces the JSON list.

Every statement the data stream can confirm is checked against it:

- the device class on each HUB port;
- the battery's nominal voltage and cells;
- array, inverter and generator ratings, and the controllers' maximum array voltage;
- the AC source;
- what each FLEXnet DC shunt measures.

A disagreement is shown as a conflict that quotes the statements involved, with their line numbers, and what was observed.

The **System** view draws the hardware from the description as simple line drawings, OPTICS RE style, with live power on every link. The battery bank's box is tinted by its state of charge (full, usable, warning, critical, by the alert thresholds) and outlined by the direction of the current: solid blue while charging, dashed purple while discharging. It also says both in words, gives the time to full or to the low-battery warning described below, and its text keeps at least 4.5:1 contrast on every tint, in light and dark themes. On a window too narrow for the diagram, such as a phone's, it is drawn vertically, with power flowing down the page, so its text keeps its size.

![System tab: the hardware diagram with live power on each link; the generator is running and charging the battery, so the battery box is pale green (usable) with a solid blue outline (charging) and gives the time to full, and the Loads box lists the four loads that are on all day: the laptop, its monitor, the satellite modem and the Wi-Fi router](docs/screenshots/system.png)

The **Details** view's battery tile (and the System view's battery box) says how long until the battery is full while it charges, and until the low-battery warning (then the critical level) while it discharges. The estimate divides the charge still to move by the net battery current averaged over the last 5 minutes. That current already counts every input against every load. It assumes the rate holds, so near full, where a charger tapers, time to full is a lower bound.

![Details tab: battery, solar, generator and load tiles, with the time to full in the battery tile, the power flow, alerts, the power and state-of-charge charts, and the devices recognized running and over the last 3 hours](docs/screenshots/dash.png)

The battery temperature reads "not reported" here. The MATE3 reports a temperature only from a sensor on the FLEXnet DC; a remote temperature sensor (RTS) plugged into the inverter or charge controller still compensates their charging, but its reading is not passed on.

The **Running now** and **Device timeline** panels show which listed devices the recognizer thinks were on. In this capture, the 3 hours to 10:52, the generator started at 08:30 and has been charging the battery at about 1.5 kW since. The recognizer finds only the four loads stated to be on all day: the laptop, its external monitor, the Viasat satellite modem and the Netgear Wi-Fi router. A first version took the generator's start for a 20 V tool charger switching on. When the generator starts, the load figure changes source, from the FLEXnet DC shunt (to ±2 W) to the inverter's whole-amp AC readings (to ±57 W, as the Loads tile says), which ran about 90 W higher here; the AC readings are now shifted to the shunt's level where the two meet, so the change of source no longer looks like a device. A load as small as the fridge's compressor is below one amp-step. In this capture the generator hid it entirely. Since 29 December the recognizer looks for it in one-minute means of the AC readings. Every fridge cycle during a generator run is now split out as its own plateau, and most are recognized as the fridge.

Two examples from the previous day's captures show what the recognizer does with short runs. A microwave run, paused to stir the food and then restarted, was shown as two runs of about 1.3 kW. A one-minute run of the RV water pump was recognized although the 2-second samples missed its start surge; its run length (`stateDurationRange`) told it from the toaster, whose power is close.

The **History** view shows generation (solar plus generator or grid), consumption and state of charge for a chosen day, week, month or year. The history is kept in 5-minute buckets in a SQLite file (`monitor/history.py`).

![History tab: one day's generation, consumption and battery totals, hourly solar, generator and consumption bars, and the state of charge](docs/screenshots/history.png)

The **Site statements** view edits the SUO-KIF description and reports what the monitor understood from it, with any problems quoted by line. Here it warns that the charge controller's 54.8 V absorb setting is low for a lithium iron phosphate bank, and notes the equalize settings that such a battery must never use.

![Site statements tab: the SUO-KIF editor, with the system's name shown as MySystem, and below it a note that the satellite modem is recognized from its own power range, and a warning and two notes about the charge settings](docs/screenshots/statements.png)

The **Equipment** view shows the same equipment and loads read-only, with each load's power range, and the alert thresholds, the only values edited there.

![Equipment tab: solar arrays, charge controller, inverter, battery bank, generator, battery monitor, the twelve loads with their power ranges, and the alert thresholds](docs/screenshots/equip.png)

Further features:

- **Matching HUB ports.** A device described without a HUB port is matched to the only device of its kind that reports.
- **Battery shunt check.** A shunt described as on the battery cable is checked by comparing its readings with the charge controllers' output less the inverter's estimated draw. They're also compared with the controllers alone, the inverter alone, and the battery wired backwards.
- **Charger settings.** Stage voltages and cut-outs from the description are checked against the battery's chemistry and cell limits.
- **History.** The **History** tab keeps 5-minute energy and state-of-charge buckets in SQLite, and shows any day, week, month or year.
- **Display.** The diagram draws each component as a simple line drawing, like OutBack's OPTICS RE, and turns vertical on narrow windows and phones.
- **Sharing.** `?redact` hides the system's name and addresses, for screenshots.

These screenshots were taken on a real system on the morning of 28 December 2026 with `?redact`, which hides the system's name and address.

### 5.9 Next steps

- Input-mode constraints that need relations not yet modelled: Grid Tied is unavailable on 12-volt FXR models; Mini Grid conflicts with the MATE3's HBX, Grid Use Time and Load Grid Transfer functions; stacked slaves follow the master's mode.
- `FXconfig_AC_Input_Type` on older FX units (0 = Grid, 1 = Gen, 2 = Grid Zero) is an input *type*, not one of the seven modes, so it isn't mapped yet.
- Contradiction audit of `ApplianceLoadProfiles.kif` on its own sentences with `sumo audit` (it was loaded as context for the `EnergySystems.kif` audit, but its sentences were not sampled).
- Merging into SUMO, as a new constituent with the WordNet changes in `kif/WordNetMappingProposals.md`.
- `app.js` and a real SD-card log from your MATE3, to confirm the FXR record length and the FNDC relay bits.
- The Radian's keys in `Dev_status.cgi` (two legs, two AC inputs), so `--http` can rebuild its records as it does the FX and FXR's.
- On a real system with one shunt on the battery cable, `loadid`'s fit of AC load against DC power first gave an efficiency of 0.55 from under an hour of data, which is implausible, so it fell back to defaults. Three hours later, with 3,364 inverting-only samples, the fit gave 0.77, which is plausible. Whole-amp AC readings at low load make short fits unreliable; the fit could wait for more samples before judging.
- Optimizing the charging schedule (absorb and float voltages, absorb time, when the generator runs) from the history, one change at a time. Systems that are switched off between visits have data only from visits, so compare visits with each other, and not a rainy week with a sunny one.
