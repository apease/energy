#!/usr/bin/env python3
"""Build the machine-readable MATE3 data dictionary.

Inputs
  sources/OutBack.Power.SunSpec.Map.xlsx   OutBack's official Modbus/SunSpec map
                                           (sheets: SunSpecMap, Bitfields)
  the DATASTREAM table below               the UDP "Data Stream" record layouts

Outputs
  data/modbus_registers.csv / .json        one row per register field
  data/modbus_bitfields.csv                one row per bit/mask
  data/datastream_fields.csv               one row per Data Stream field
  reference/modbus_registers.md            every register, grouped by block

Usage:  python3 tools/build_dictionary.py    (from the project root)
Needs:  openpyxl
"""

import csv
import json
import re
from collections import OrderedDict, defaultdict
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
XLSX = ROOT / "sources" / "OutBack.Power.SunSpec.Map.xlsx"

# --------------------------------------------------------------------------
# Block catalogue: DID -> (short id, name, device family, SUMO device class)
# --------------------------------------------------------------------------
BLOCKS = OrderedDict([
    (1,     ("common",       "SunSpec Common Model",                 "any",              "ElectricDevice")),
    (101,   ("ss_inv_1ph",   "SunSpec Inverter - Single Phase",      "inverter",         "PowerInverter")),
    (102,   ("ss_inv_split", "SunSpec Inverter - Split Phase",       "inverter",         "PowerInverter")),
    (103,   ("ss_inv_3ph",   "SunSpec Inverter - Three Phase",       "inverter",         "PowerInverter")),
    (64110, ("outback",      "OutBack Block (MATE3/AXS gateway)",    "system_controller", "PowerSystemController")),
    (64111, ("cc",           "Charge Controller (real time)",        "charge_controller", "SolarChargeController")),
    (64112, ("cc_config",    "Charge Controller Configuration",      "charge_controller", "SolarChargeController")),
    (64113, ("fx",           "FX Inverter Real Time",                "fx_inverter",      "PowerInverter")),
    (64114, ("fx_config",    "FX Inverter Configuration",            "fx_inverter",      "PowerInverter")),
    (64115, ("gs_split",     "Split Phase Radian Inverter Real Time", "radian_inverter", "PowerInverter")),
    (64116, ("gs_config",    "Radian Inverter Configuration (also FXR)", "radian_inverter", "PowerInverter")),
    (64117, ("gs_single",    "Single Phase Radian Inverter Real Time (also FXR)", "radian_inverter", "PowerInverter")),
    (64118, ("fndc",         "FLEXnet DC Real Time",                 "battery_monitor",  "BatteryMonitor")),
    (64119, ("fndc_config",  "FLEXnet DC Configuration",             "battery_monitor",  "BatteryMonitor")),
    (64120, ("system",       "OutBack System Control",               "system_controller", "PowerSystemController")),
    (64255, ("optics",       "OPTICS Packet Statistics",             "system_controller", "PowerSystemController")),
])

# --------------------------------------------------------------------------
# Units: raw spreadsheet unit -> (canonical, quantity kind, SUMO unit term)
# SUMO terms come from SUMO or from kif/EnergySystems.kif.
# --------------------------------------------------------------------------
UNITS = {
    "Volts": ("V", "Voltage", "Volt"),
    "DC Volts": ("V DC", "Voltage", "Volt"),
    "Volts DC": ("V DC", "Voltage", "Volt"),
    "Volts AC": ("V AC rms", "Voltage", "Volt"),
    "Milli Volts": ("mV", "Voltage", "(MilliFn Volt)"),
    "Amps": ("A", "Current", "Ampere"),
    "AH": ("Ah", "ElectricCharge", "AmpereHour"),
    "Watts": ("W", "Power", "Watt"),
    "kW": ("kW", "Power", "(KiloFn Watt)"),
    "kWatts": ("kW", "Power", "(KiloFn Watt)"),
    "VA": ("VA", "ApparentPower", "VoltAmpere"),
    "VAR": ("var", "ReactivePower", "VoltAmpereReactive"),
    "kWh": ("kWh", "Energy", "KilowattHour"),
    "KWH": ("kWh", "Energy", "KilowattHour"),
    "WattHours": ("Wh", "Energy", "WattHour"),
    "Hz": ("Hz", "Frequency", "Hertz"),
    "Hertz": ("Hz", "Frequency", "Hertz"),
    "Degrees C": ("degC", "Temperature", "CelsiusDegree"),
    "Percent": ("%", "Ratio", ""),
    "Percentage": ("%", "Ratio", ""),
    "Hour": ("h", "Duration", "HourDuration"),
    "Hours": ("h", "Duration", "HourDuration"),
    "Minute": ("min", "Duration", "MinuteDuration"),
    "Minutes": ("min", "Duration", "MinuteDuration"),
    "Mins": ("min", "Duration", "MinuteDuration"),
    "Seconds": ("s", "Duration", "SecondDuration"),
    "Seconds xx.x": ("s", "Duration", "SecondDuration"),
    "Secs": ("s", "Duration", "SecondDuration"),
    "secs": ("s", "Duration", "SecondDuration"),
    "msecs": ("ms", "Duration", "(MilliFn SecondDuration)"),
    "Days": ("d", "Duration", "DayDuration"),
    "Weeks": ("wk", "Duration", "WeekDuration"),
    "Cycles": ("count", "Count", "Integer"),
    "Enumerated": ("enum", "Category", "DeviceStateAttribute"),
    "Bitfield": ("flags", "Category", "DeviceStateAttribute"),
    "SF": ("exp10", "ScaleFactor", ""),
    "Registers": ("registers", "BlockLength", ""),
    "Address": ("IPv4", "NetworkAddress", "IPAddress"),
    "Port": ("tcp-port", "NetworkPort", ""),
    "key": ("key", "Secret", ""),
    "N/A": ("", "", ""),
}

# Field-name tokens -> what physical thing the value is about.  Matching is on
# the underscore-separated tokens of the field NAME only (descriptions mislead:
# "CC Wattage Output" is DC into the battery, not AC output).  Heuristic: review.
SUBJECTS = [
    ({"fet", "fets", "capacitor", "transformer", "enclosure"}, "InternalComponent"),
    ({"voc", "array", "pv"}, "PhotovoltaicArray"),
    ({"batt", "battery", "soc", "vdc"}, "Battery"),
    ({"gen", "generator", "ags"}, "EngineGenerator"),
    ({"grid", "sell", "buy", "gt"}, "ElectricalGrid"),
    ({"ac1", "ac2", "input", "in"}, "ACInput"),
    ({"output", "out", "load"}, "ACOutput"),
]
# On DC-only devices "input"/"output" refer to the battery side.
DC_FAMILIES = {"charge_controller", "battery_monitor"}

AGGREGATIONS = [
    (r"lifetime.*(max|peak)", "lifetime_max"),
    (r"lifetime", "lifetime_total"),
    (r"todays?_(min|minimum)|today.*min", "daily_min"),
    (r"todays?_(max|peak)|today.*(max|peak)", "daily_max"),
    (r"todays?|daily", "daily_total"),
    (r"accumulated|historical", "accumulated_since_reset"),
    (r"days_since", "elapsed_since_event"),
    (r"(^|_)(min|minimum)(_|$)", "min_since_reset"),
    (r"(^|_)(max|maximum)(_|$)", "max_since_reset"),
]


def clean(v):
    if v is None:
        return ""
    s = str(v).replace("\n", " ").strip()
    return re.sub(r"\s+", " ", s)


def parse_enum(desc):
    """'0 = Disabled; 1 = Enabled' or '0=AC Gen, 1=DC Gen' -> {0: 'Disabled', ...}"""
    pairs = re.findall(r"(?<![\w.-])(\d+)\s*=\s*([^;,=]+?)(?=\s*(?:[;,]\s*\d+\s*=|$|[;,]))", desc)
    out = OrderedDict()
    for k, v in pairs:
        v = v.strip().rstrip(".")
        if v and int(k) not in out:
            out[int(k)] = v
    return out if len(out) >= 2 else OrderedDict()


def role(row):
    name, units, contents, rw, typ = (row["field_name"], row["units"], row["contents"],
                                      row["rw"], row["type"])
    if re.search(r"_DID$|_Length$|^C_SunSpec_(ID|DID|Length)$", name):
        return "block_header"
    if units == "SF" or re.search(r"_SF$", name):
        return "scale_factor"
    if contents == "Write Only" or rw == "W":
        return "write_only"
    if contents == "Measured":
        return "measurement"
    if contents == "Programmable" or rw in ("R/W", "RW"):
        return "setting"
    if typ.startswith("string") or typ.startswith("ASCII"):
        return "identity"
    if units in ("Bitfield",):
        return "status_flags"
    if units == "Enumerated":
        return "status"
    if contents == "Read Only":
        # read-only registers with a physical unit are measurements too (FNDC block)
        return "measurement" if UNITS.get(units, ("", "", ""))[1] in PHYSICAL else "status"
    return "constant" if contents else "status"


PHYSICAL = {"Voltage", "Current", "ElectricCharge", "Power", "ApparentPower", "ReactivePower",
            "Energy", "Frequency", "Temperature", "Ratio", "Duration"}


def subject(row, family):
    tokens = {t for t in row["field_name"].lower().split("_") if t}
    if re.search(r"state_of_charge", row["field_name"], re.I):
        return "Battery"
    shunt = re.search(r"shunt_([abc])(?:_|$)", row["field_name"], re.I)
    if shunt:
        return "Shunt" + shunt.group(1).upper()
    for keys, subj in SUBJECTS:
        if tokens & keys:
            if subj in ("ACInput", "ACOutput") and family in DC_FAMILIES:
                return "Battery"
            return subj
    return {"charge_controller": "ChargeController", "battery_monitor": "BatteryMonitor",
            "system_controller": "SystemController"}.get(family, "Inverter")


def aggregation(row):
    if row["role"] != "measurement":
        return ""
    n = row["field_name"].lower()
    for pat, agg in AGGREGATIONS:
        if re.search(pat, n):
            return agg
    if row["quantity"] in ("Energy", "ElectricCharge"):
        return "energy_counter"   # kWh/Ah register with no 'today'/'lifetime' in its name: reset policy unstated
    return "instantaneous"


def sumo_pattern(r):
    """A one-line SUO-KIF template showing how one reading of this field becomes a fact."""
    rl, unit = r["role"], r["sumo_unit"]
    if re.search(r"(Grid|Gen)_Input_Mode$|Sched_\d_AC_Mode$", r["field_name"]):
        which = ("the GRID input" if "Grid_Input" in r["field_name"] else
                 "the GEN input" if "Gen_Input" in r["field_name"] else "a scheduled time")
        return f"(inverterInputMode ?Inverter ?Mode)  ; mode for {which}; asserted when that input is selected; ?Mode from INPUT_MODE"
    if rl == "measurement" and re.search(r"state_of_charge|_soc$|_soc_", r["field_name"], re.I):
        if r["aggregation"] in ("daily_min", "daily_max"):
            rel = "minMeasureDuring" if r["aggregation"] == "daily_min" else "maxMeasureDuring"
            return f"-- daily {r['aggregation'][6:]} SOC: ({rel} ...) needs a SOC quantity; assert as (holdsDuring (DayFn ...) (stateOfCharge ?Battery ?V)) per extreme"
        return "(holdsDuring ?T (stateOfCharge ?Battery ?V))"
    if rl == "measurement" and unit and r["quantity"] not in ("Category", "Count"):
        if r["aggregation"] in ("daily_max", "lifetime_max", "max_since_reset"):
            return f"(maxMeasureDuring ?{r['subject']} ?Interval (MeasureFn ?V {unit}))"
        if r["aggregation"] in ("daily_min", "min_since_reset"):
            return f"(minMeasureDuring ?{r['subject']} ?Interval (MeasureFn ?V {unit}))"
        return f"(holdsDuring ?T (measure ?{r['subject']} (MeasureFn ?V {unit})))"
    if rl == "setting" and r["quantity"] == "Voltage":
        stage = None
        n = r["field_name"].lower()
        if re.search(r"absorb_volt", n): stage = "AbsorbChargeStage"
        elif re.search(r"(^|_)float_volt", n): stage = "FloatChargeStage"
        elif re.search(r"(^|_)(eq|equalize)_volt", n): stage = "EqualizeChargeStage"
        if stage:
            return f"(holdsDuring ?T (chargeStageTargetVoltage ?Dev {stage} (MeasureFn ?V Volt)))"
        if re.search(r"low_battery_cut_out_volt|low_batt.*cut_?out", n):
            return "(holdsDuring ?T (lowBatteryCutOutVoltage ?Inverter (MeasureFn ?V Volt)))"
    if rl == "setting" and unit and r["quantity"] not in ("Category", "", "NetworkAddress"):
        return f"(holdsDuring ?T (setPoint ?Dev {r['field_name']} (MeasureFn ?V {unit})))"
    if r["enum_values"] or r["bitfield"]:
        return "(holdsDuring ?T (attribute ?Dev ?StateAttr))  ; one attribute per enum value / set bit"
    if rl == "measurement" and r["quantity"] == "Count":
        return f"(holdsDuring ?T (equal ({r['field_name']}Fn ?Dev) ?V))"
    if rl in ("block_header", "scale_factor"):
        return "-- decoding metadata; not asserted"
    if rl == "write_only":
        return "-- write-only (password/command); never logged"
    return ""


def load_registers():
    wb = openpyxl.load_workbook(XLSX, data_only=True)
    ws = wb["SunSpecMap"]
    rows, table = [], ""
    for raw in ws.iter_rows(values_only=True):
        cells = [clean(c) for c in raw[:11]]
        if cells[1].startswith("Table"):
            table = re.sub(r"^Table\s+\d+\s+", "", cells[1]).strip()
            continue
        if not cells[0].isdigit():
            continue
        did = int(cells[0])
        if did not in BLOCKS:          # 'UPS Inverters' table: DIDs 1001-1433
            block = ("ups", "UPS Inverters (point list, not a SunSpec block)", "ups_inverter", "PowerInverter")
        else:
            block = BLOCKS[did]
        start, end, size = cells[1], cells[2], cells[3]
        r = OrderedDict(
            did=did, block=block[0], block_name=block[1], family=block[2],
            start=start, end=end, size=size, rw=cells[4], field_name=cells[5],
            type=cells[6], units=cells[7], scale_factor=cells[8], contents=cells[9],
            description=cells[10],
        )
        try:
            if int(end) - int(start) + 1 != int(size):
                r["source_note"] = f"Start/End/Size inconsistent in source ({start}-{end} vs size {size})"
        except ValueError:
            pass
        rows.append(r)
    return wb, rows


def load_bitfields(wb):
    ws = wb["Bitfields"]
    bits = []
    for raw in ws.iter_rows(values_only=True):
        c = [clean(x) for x in raw[:6]]
        if not c[0].isdigit():
            continue
        bits.append(OrderedDict(did=int(c[0]), field_name=c[1], bit_name=c[2],
                                mask=c[3], value=c[4], description=c[5]))
    return bits


def enrich(rows, bits):
    bitnames = {(b["did"], b["field_name"]) for b in bits}
    for r in rows:
        canon, qty, sumo = UNITS.get(r["units"], (r["units"], "", ""))
        r["unit_canonical"], r["quantity"], r["sumo_unit"] = canon, qty, sumo
        r["role"] = role(r)
        r["subject"] = subject(r, r["family"])
        r["aggregation"] = aggregation(r)
        r["sumo_device_class"] = BLOCKS.get(r["did"], (0, 0, 0, "PowerInverter"))[3]
        r["enum_values"] = parse_enum(r["description"]) if r["units"] in ("Enumerated", "N/A", "") or "=" in r["description"] else {}
        r["bitfield"] = (r["did"], r["field_name"]) in bitnames
        if r["bitfield"]:
            r["role"] = "status_flags" if r["role"] in ("status", "measurement") else r["role"]
        r["sumo_pattern"] = sumo_pattern(r)
        if r["field_name"] == "CC_Lifetime_kAmp_Hours":
            r["unit_canonical"], r["quantity"], r["sumo_unit"] = "kAh", "ElectricCharge", "(KiloFn AmpereHour)"
            r["source_note"] = "Source gives units 'Amps'; the field is kilo-amp-hours"
        r.setdefault("source_note", "")
    return rows


# --------------------------------------------------------------------------
# Data Stream record layouts.  Authoritative source: OutBack application note
# "MATE3-Class System Display Data Logging References" (RF-GE-7/21/17,
# sources/m3_datalog_app_note.pdf), MATE3 firmware 2.7.16+ and all MATE3s.
# The same records are sent over the network (UDP) or the serial port, about
# once a second, and are written to SD-card CSV logs with Date and Time
# columns prepended.  Fixed-width, zero-padded decimal fields.
# Columns: device, index, name, raw format, decoding, unit, quantity,
#          subject, SUMO unit, notes
# --------------------------------------------------------------------------
FX = "fx"; RAD = "radian"; CC = "cc"; FN = "fndc"
DATASTREAM = [
    # ---------------- FX-class and FXR-class inverters (type 2 / 5), 52 chars
    (FX, 0, "port_address", "XX", "01-10 = HUB port; 00 = connected directly, no HUB", "", "Identifier", "Inverter", "", ""),
    (FX, 1, "device_type", "X", "2 = FX class, 5 = FXR class", "", "Identifier", "Inverter", "", "Includes VFX, GTFX, GVFX, FXR, VFXR"),
    (FX, 2, "inverter_current", "XX", "00-99 A; /2 if misc value 1", "A AC", "Current", "ACOutput", "Ampere", "AC current delivered to loads from the batteries"),
    (FX, 3, "charger_current", "XX", "00-99 A; /2 if misc value 1", "A AC", "Current", "ACInput", "Ampere", "AC current taken from the AC input to charge the batteries"),
    (FX, 4, "buy_current", "XX", "00-99 A; /2 if misc value 1", "A AC", "Current", "ElectricalGrid", "Ampere", "AC current taken from the AC input for batteries and loads (GridImport)"),
    (FX, 5, "ac_input_voltage", "XXX", "000-256 V; x2 if misc value 1", "V AC", "Voltage", "ACInput", "Volt", ""),
    (FX, 6, "ac_output_voltage", "XXX", "000-256 V; x2 if misc value 1", "V AC", "Voltage", "ACOutput", "Volt", ""),
    (FX, 7, "sell_current", "XX", "00-99 A; /2 if misc value 1", "A AC", "Current", "ElectricalGrid", "Ampere", "AC current from the batteries to the AC input (GridExport)"),
    (FX, 8, "operating_mode", "XX", "INV_MODE", "", "Category", "Inverter", "DeviceStateAttribute", ""),
    (FX, 9, "error_codes", "XXX", "FX_ERROR (additive bits)", "", "Category", "Inverter", "DeviceStateAttribute", ""),
    (FX, 10, "ac_mode", "XX", "AC_MODE", "", "Category", "ACInput", "DeviceStateAttribute", ""),
    (FX, 11, "battery_voltage", "XXX", "x0.1 V (resolution 0.1/0.2/0.4 V for 12/24/48 V systems)", "V DC", "Voltage", "Battery", "Volt", ""),
    (FX, 12, "misc", "XXX", "FX_MISC (additive bits)", "", "Category", "Inverter", "DeviceStateAttribute", ""),
    (FX, 13, "warning_codes", "XXX", "FX_WARNING (additive bits)", "", "Category", "Inverter", "DeviceStateAttribute", ""),
    (FX, 14, "checksum", "XXX", "sum of all preceding digits, 000-999", "", "Checksum", "", "", "Verify it and discard the record if it fails"),
    # ---------------- Radian-class (GS) inverter (type 6), 80 chars
    (RAD, 0, "port_address", "XX", "01-10; 00 = no HUB", "", "Identifier", "Inverter", "", ""),
    (RAD, 1, "device_type", "X", "6 = Radian class (all GS variants)", "", "Identifier", "Inverter", "", ""),
    (RAD, 2, "l1_inverter_current", "XX", "00-99 A", "A AC", "Current", "ACOutput", "Ampere", ""),
    (RAD, 3, "l1_charger_current", "XX", "00-99 A", "A AC", "Current", "ACInput", "Ampere", ""),
    (RAD, 4, "l1_buy_current", "XX", "00-99 A", "A AC", "Current", "ElectricalGrid", "Ampere", ""),
    (RAD, 5, "l1_sell_current", "XX", "00-99 A", "A AC", "Current", "ElectricalGrid", "Ampere", ""),
    (RAD, 6, "l1_grid_input_voltage", "XXX", "000-256 V; x2 if misc value 128", "V AC", "Voltage", "ElectricalGrid", "Volt", "Input terminals labelled GRID (AC1)"),
    (RAD, 7, "l1_gen_input_voltage", "XXX", "000-256 V; x2 if misc value 128", "V AC", "Voltage", "EngineGenerator", "Volt", "Input terminals labelled GEN (AC2)"),
    (RAD, 8, "l1_output_voltage", "XXX", "000-256 V", "V AC", "Voltage", "ACOutput", "Volt", ""),
    (RAD, 9, "l2_inverter_current", "XX", "00-99 A", "A AC", "Current", "ACOutput", "Ampere", "L2 = second leg of split phase"),
    (RAD, 10, "l2_charger_current", "XX", "00-99 A", "A AC", "Current", "ACInput", "Ampere", ""),
    (RAD, 11, "l2_buy_current", "XX", "00-99 A", "A AC", "Current", "ElectricalGrid", "Ampere", ""),
    (RAD, 12, "l2_sell_current", "XX", "00-99 A", "A AC", "Current", "ElectricalGrid", "Ampere", ""),
    (RAD, 13, "l2_grid_input_voltage", "XXX", "000-256 V; x2 if misc value 128", "V AC", "Voltage", "ElectricalGrid", "Volt", ""),
    (RAD, 14, "l2_gen_input_voltage", "XXX", "000-256 V; x2 if misc value 128", "V AC", "Voltage", "EngineGenerator", "Volt", ""),
    (RAD, 15, "l2_output_voltage", "XXX", "000-256 V", "V AC", "Voltage", "ACOutput", "Volt", ""),
    (RAD, 16, "operating_mode", "XX", "INV_MODE", "", "Category", "Inverter", "DeviceStateAttribute", ""),
    (RAD, 17, "error_codes", "XXX", "RADIAN_ERROR (additive bits)", "", "Category", "Inverter", "DeviceStateAttribute", ""),
    (RAD, 18, "ac_mode", "XX", "AC_MODE", "", "Category", "ACInput", "DeviceStateAttribute", ""),
    (RAD, 19, "battery_voltage", "XXX", "x0.1 V (resolution 0.4 V on 48 V systems)", "V DC", "Voltage", "Battery", "Volt", ""),
    (RAD, 20, "misc", "XXX", "RADIAN_MISC (additive bits)", "", "Category", "Inverter", "DeviceStateAttribute", ""),
    (RAD, 21, "warning_codes", "XXX", "RADIAN_WARNING (additive bits)", "", "Category", "Inverter", "DeviceStateAttribute", ""),
    (RAD, 22, "checksum", "XXX", "sum of all preceding digits, 000-999", "", "Checksum", "", "", ""),
    # ---------------- Charge controller, any OutBack model (type 3), 52 chars
    (CC, 0, "port_address", "XX", "01-10; 00 = no HUB", "", "Identifier", "ChargeController", "", ""),
    (CC, 1, "device_type", "X", "3 = charge controller (FLEXmax, FM, MX60)", "", "Identifier", "ChargeController", "", ""),
    (CC, 2, "unused", "00", "always 00", "", "", "", "", ""),
    (CC, 3, "charger_current", "XX", "00-99 A, whole amps; add field 7", "A DC", "Current", "Battery", "Ampere", "DC current from the controller output to the batteries"),
    (CC, 4, "pv_current", "XX", "00-99 A", "A DC", "Current", "PhotovoltaicArray", "Ampere", "DC current from the array into the controller"),
    (CC, 5, "pv_voltage", "XXX", "000-255 V", "V DC", "Voltage", "PhotovoltaicArray", "Volt", ""),
    (CC, 6, "daily_kwh", "XXX", "x0.1 kWh (000-999)", "kWh", "Energy", "ChargeController", "KilowattHour", "Reset at controller wake-up or every 24 h"),
    (CC, 7, "charger_current_tenths", "X", "x0.1 A, added to field 3 (not used by MX60)", "A DC", "Current", "Battery", "Ampere", ""),
    (CC, 8, "aux_mode", "XX", "CC_AUX_MODE; +64 when the AUX output is active", "", "Category", "ChargeController", "DeviceStateAttribute", "MX60 uses only the first six modes"),
    (CC, 9, "fault_codes", "XXX", "CC_FAULT (additive bits)", "", "Category", "ChargeController", "DeviceStateAttribute", "MX60: valid only above firmware 5.11"),
    (CC, 10, "charger_mode", "XX", "CC_MODE", "", "Category", "ChargeController", "DeviceStateAttribute", ""),
    (CC, 11, "battery_voltage", "XXX", "x0.1 V", "V DC", "Voltage", "Battery", "Volt", ""),
    (CC, 12, "daily_ah", "XXXX", "0000-2000 Ah; 9999 = not available (MX60)", "Ah", "ElectricCharge", "ChargeController", "AmpereHour", "Reset at midnight"),
    (CC, 13, "unused", "000", "always 000", "", "", "", "", ""),
    (CC, 14, "checksum", "XXX", "sum of all preceding digits, 000-999", "", "Checksum", "", "", ""),
    # ---------------- FLEXnet DC battery monitor (type 4), 52 chars
    (FN, 0, "port_address", "XX", "01-10", "", "Identifier", "BatteryMonitor", "", ""),
    (FN, 1, "device_type", "X", "4 = FLEXnet DC", "", "Identifier", "BatteryMonitor", "", ""),
    (FN, 2, "shunt_a_current", "XXXX", "x0.1 A; negative if status value 8", "A DC", "Current", "ShuntA", "Ampere", "Positive = into the battery"),
    (FN, 3, "shunt_b_current", "XXXX", "x0.1 A; negative if status value 16", "A DC", "Current", "ShuntB", "Ampere", ""),
    (FN, 4, "shunt_c_current", "XXXX", "x0.1 A; negative if status value 32", "A DC", "Current", "ShuntC", "Ampere", ""),
    (FN, 5, "extra_data_id", "XX", "FNDC_EXTRA type 0-13 (14-35 reserved); +64 = Extra Data is negative", "", "Identifier", "BatteryMonitor", "", "One slowly changing value per record, cycling through the types"),
    (FN, 6, "extra_data", "XXXXX", "scaled per FNDC_EXTRA", "", "", "", "", ""),
    (FN, 7, "battery_voltage", "XXX", "x0.1 V, from the FN-DC sense wires", "V DC", "Voltage", "Battery", "Volt", ""),
    (FN, 8, "state_of_charge", "XXX", "0-100 %", "%", "Ratio", "Battery", "stateOfCharge", ""),
    (FN, 9, "shunt_enable", "XXX", "three digits for shunts A, B, C: 0 = enabled, 1 = disabled", "", "Category", "BatteryMonitor", "DeviceStateAttribute", ""),
    (FN, 10, "status_flags", "XX", "FNDC_STATUS (additive bits)", "", "Category", "BatteryMonitor", "DeviceStateAttribute", ""),
    (FN, 11, "battery_temperature", "XX", "degC = value - 10 (00-70 = -10..60 C); 99 = no sensor", "degC", "Temperature", "Battery", "CelsiusDegree", "From the Remote Temperature Sensor"),
    (FN, 12, "checksum", "XXX", "sum of all preceding digits, 000-999", "", "Checksum", "", "", ""),
]

# Code tables.  sumo = the attribute in kif/EnergySystems.kif (or SUMO) that a
# reading asserts with (deviceState ?Device ?Attr); "" = not modelled yet.
CODES = OrderedDict([
    ("INV_MODE", [(0, "Inverter Off", "DeviceOff"), (1, "Search", "InverterSearchMode"),
                  (2, "Inverter On", "InvertingMode"), (3, "Charge", "BulkChargeStage|AbsorbChargeStage"),
                  (4, "Silent", "SilentChargeStage"), (5, "Float", "FloatChargeStage"),
                  (6, "Equalize", "EqualizeChargeStage"), (7, "Charger Off", ""),
                  (8, "Support", "InverterSupportMode"), (9, "Sell Enabled", "GridSellMode"),
                  (10, "Pass-through", "PassThroughMode"), (11, "Slave Inverter On (Radian)", ""),
                  (12, "Slave Inverter Off (Radian)", ""), (14, "Offset (Radian)", ""),
                  (90, "Inverter Error", "InternalInverterFault"), (91, "AGS Error", "GeneratorStartFault"),
                  (92, "Comm Error", "CommunicationErrorWarning")]),
    ("AC_MODE", [(0, "No AC", "ACInputDropped"), (1, "AC Drop", "ACInputDropped"), (2, "AC Use", "ACInputInUse")]),
    ("FX_ERROR", [(1, "Low Vac Output", "LowACOutputVoltageFault"), (2, "Stacking Error", "StackingFault"),
                  (4, "Over Temp", "OverTemperatureFault"), (8, "Low Battery", "LowBatteryVoltageFault"),
                  (16, "Phase Loss", "PhaseLossFault"), (32, "High Battery", "HighBatteryVoltageFault"),
                  (64, "Shorted Output", "ShortedOutputFault"), (128, "Backfeed", "ACBackfeedFault")]),
    ("RADIAN_ERROR", [(1, "Low Vac Output", "LowACOutputVoltageFault"), (2, "Stacking Error", "StackingFault"),
                      (4, "Over Temp", "OverTemperatureFault"), (8, "Low Battery", "LowBatteryVoltageFault"),
                      (16, "Comm Fault", "CommunicationErrorWarning"), (32, "High Battery", "HighBatteryVoltageFault"),
                      (64, "Shorted Output", "ShortedOutputFault"), (128, "Backfeed", "ACBackfeedFault")]),
    ("FX_WARNING", [(1, "AC Input Freq High", "ACInputFrequencyHighWarning"), (2, "AC Input Freq Low", "ACInputFrequencyLowWarning"),
                    (4, "Input Vac High", "ACInputVoltageHighWarning"), (8, "Input Vac Low", "ACInputVoltageLowWarning"),
                    (16, "Buy Amps > Input size", "InputCurrentLimitExceededWarning"),
                    (32, "Temp Sensor Failed", "TemperatureSensorFailureWarning"),
                    (64, "Comm Error (FX3048T fw 67: Shorted Relay Fault)", "CommunicationErrorWarning"),
                    (128, "Fan Failure", "FanFailureWarning")]),
    ("RADIAN_WARNING", [(1, "AC Input Freq High", "ACInputFrequencyHighWarning"), (2, "AC Input Freq Low", "ACInputFrequencyLowWarning"),
                        (4, "Input Vac High", "ACInputVoltageHighWarning"), (8, "Input Vac Low", "ACInputVoltageLowWarning"),
                        (16, "Buy Amps > Input size", "InputCurrentLimitExceededWarning"),
                        (32, "Temp Sensor Failed", "TemperatureSensorFailureWarning"),
                        (64, "Phase Loss", "PhaseLossFault"), (128, "Fan Failure", "FanFailureWarning")]),
    ("FX_MISC", [(1, "230 Vac unit: double voltages, halve currents", ""), (2, "reserved", ""), (4, "reserved", ""),
                 (8, "reserved", ""), (16, "reserved", ""), (32, "reserved", ""), (64, "reserved", ""),
                 (128, "AUX output ON", "")]),
    ("RADIAN_MISC", [(1, "reserved", ""), (2, "reserved", ""), (4, "reserved", ""), (8, "reserved", ""),
                     (16, "AUX output ON", ""), (32, "Relay output ON", ""),
                     (64, "1 = AC2 (GEN) selected, 0 = AC1 (GRID) selected", ""),
                     (128, "1 = 230 Vac inverter (double input voltages), 0 = 120 Vac", "")]),
    ("INPUT_MODE", [(-1, "Disabled (scheduled-mode registers only)", ""), (0, "Generator", "GeneratorInputMode"),
                    (1, "Support", "SupportInputMode"), (2, "Grid Tied", "GridTiedInputMode"),
                    (3, "UPS", "UPSInputMode"), (4, "Backup", "BackupInputMode"),
                    (5, "Mini Grid", "MiniGridInputMode"), (6, "GridZero", "GridZeroInputMode")]),
    ("CC_MODE", [(0, "Silent", "SilentChargeStage"), (1, "Float", "FloatChargeStage"), (2, "Bulk", "BulkChargeStage"),
                 (3, "Absorb", "AbsorbChargeStage"), (4, "Equalize", "EqualizeChargeStage")]),
    ("CC_AUX_MODE", [(0, "Disabled", ""), (1, "Diversion", ""), (2, "Remote", ""), (3, "Manual", ""), (4, "Vent Fan", ""),
                     (5, "PV Trigger", ""), (6, "Float", ""), (7, "Fault Output", ""), (8, "Night Light", ""),
                     (9, "PWM Diversion", ""), (10, "Low Battery", ""), (64, "+64: AUX output active", "")]),
    ("CC_FAULT", [(8, "Fault Input Active (FLEXmax 100 / Extreme)", "FaultInputActiveFault"),
                  (16, "Over Temperature (FLEXmax 100 / Extreme)", "OverTemperatureFault"),
                  (32, "Shorted battery sensor", "ShortedBatteryTemperatureSensorFault"),
                  (64, "Too hot", "OverTemperatureFault"), (128, "High VOC", "HighArrayVoltageFault")]),
    ("FNDC_STATUS", [(1, "Charge parameters met", ""),
                     (2, "Relay State (note: OutBack's text swaps the meanings of 2 and 4; parsers read 2 = relay closed)", ""),
                     (4, "Relay Mode (parsers read 4 = manual, else automatic)", ""),
                     (8, "Shunt A values negative", ""), (16, "Shunt B values negative", ""),
                     (32, "Shunt C values negative", "")]),
    ("FNDC_EXTRA", [(0, "Accumulated Ah, shunt A (x1, 0-65535)", ""), (1, "Accumulated kWh, shunt A (x0.01)", ""),
                    (2, "Accumulated Ah, shunt B (x1)", ""), (3, "Accumulated kWh, shunt B (x0.01)", ""),
                    (4, "Accumulated Ah, shunt C (x1)", ""), (5, "Accumulated kWh, shunt C (x0.01)", ""),
                    (6, "Days since full (x0.1, 0-999.9)", ""), (7, "Today's minimum SOC (%, 0-100)", ""),
                    (8, "Today's net input Ah (x1)", ""), (9, "Today's net output Ah (x1)", ""),
                    (10, "Today's net input kWh (x0.01)", ""), (11, "Today's net output kWh (x0.01)", ""),
                    (12, "Charge factor corrected net battery Ah (x1)", ""),
                    (13, "Charge factor corrected net battery kWh (x0.01)", ""), (64, "+64: value is negative", "")]),
])


def write_csv(path, rows, fields):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: (json.dumps(v) if isinstance(v, dict) else v) for k, v in r.items()})


def md_escape(s):
    return str(s).replace("|", "\\|")


def write_reference_md(rows, bits):
    by_block = defaultdict(list)
    for r in rows:
        by_block[(r["block"], r["did"] if r["block"] != "ups" else 1001, r["block_name"])].append(r)
    bits_by = defaultdict(list)
    for b in bits:
        bits_by[(b["did"], b["field_name"])].append(b)

    out = ["# MATE3 Modbus/SunSpec register reference", "",
           "Generated by `tools/build_dictionary.py` from `sources/OutBack.Power.SunSpec.Map.xlsx`. Do not edit by hand.",
           "", "Offsets are 1-based within each block. The absolute Modbus address is the block's base address plus the offset minus 1. "
           "The base addresses come from walking the SunSpec chain that starts at 40000 (see the main dictionary, section 4.2).",
           "", "SUMO unit terms marked `*` are not yet defined in SUMO.", ""]
    out.append("## Blocks\n")
    out.append("| DID | Block | Fields | Device family | SUMO device class |")
    out.append("|---|---|---|---|---|")
    for (blk, did, name), rs in by_block.items():
        out.append(f"| {did if blk != 'ups' else '1001-1433'} | [{name}](#{blk}) | {len(rs)} | {rs[0]['family']} | {rs[0]['sumo_device_class']} |")
    out.append("")
    for (blk, did, name), rs in by_block.items():
        out.append(f'<a id="{blk}"></a>\n\n## {name} (DID {did if blk != "ups" else "1001-1433"})\n')
        out.append("| Off | Size | R/W | Field | Type | Unit | SF | Role | Aggregation | Subject | SUMO unit | Description |")
        out.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for r in rs:
            desc = r["description"]
            if r["source_note"]:
                desc += f" **[{r['source_note']}]**"
            out.append("| " + " | ".join(md_escape(x) for x in [
                r["start"], r["size"], r["rw"], f"`{r['field_name']}`", r["type"], r["unit_canonical"],
                r["scale_factor"] if r["scale_factor"] != "N/A" else "", r["role"], r["aggregation"], r["subject"],
                r["sumo_unit"], desc]) + " |")
            for b in bits_by.get((r["did"], r["field_name"]), []):
                out.append(f"|  |  |  | &nbsp;&nbsp;↳ `{md_escape(b['bit_name'])}` |  | mask {b['mask']} |  | flag |  |  |  | {md_escape(b['description'])} (value {b['value']}) |")
        out.append("")
    (ROOT / "reference" / "modbus_registers.md").write_text("\n".join(out) + "\n")


def main():
    wb, rows = load_registers()
    bits = load_bitfields(wb)
    rows = enrich(rows, bits)

    fields = ["did", "block", "block_name", "family", "start", "end", "size", "rw", "field_name", "type",
              "units", "unit_canonical", "quantity", "scale_factor", "contents", "role", "aggregation", "subject",
              "sumo_device_class", "sumo_unit", "sumo_pattern", "enum_values", "bitfield", "description",
              "source_note"]
    write_csv(ROOT / "data" / "modbus_registers.csv", rows, fields)
    (ROOT / "data" / "modbus_registers.json").write_text(json.dumps(rows, indent=1) + "\n")
    write_csv(ROOT / "data" / "modbus_bitfields.csv", bits, ["did", "field_name", "bit_name", "mask", "value", "description"])

    ds_fields = ["device", "index", "name", "raw_format", "decoding", "unit", "quantity", "subject", "sumo_unit", "notes"]
    write_csv(ROOT / "data" / "datastream_fields.csv", [dict(zip(ds_fields, t)) for t in DATASTREAM], ds_fields)
    with open(ROOT / "data" / "datastream_codes.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["table", "code", "meaning", "sumo_attribute"])
        for t, items in CODES.items():
            for code, meaning, sumo in items:
                w.writerow([t, code, meaning, sumo])

    write_reference_md(rows, bits)

    # summary to stdout
    roles = defaultdict(int)
    for r in rows:
        roles[r["role"]] += 1
    missing = sorted({r["sumo_unit"] for r in rows if r["sumo_unit"].endswith("*")})
    print(f"{len(rows)} register fields, {len(bits)} bit definitions, {len(DATASTREAM)} data-stream fields")
    print("roles:", dict(sorted(roles.items())))
    print("enumerations parsed:", sum(1 for r in rows if r["enum_values"]))
    print("source inconsistencies:", sum(1 for r in rows if r["source_note"]))
    print("SUMO units still needed:", missing)


if __name__ == "__main__":
    main()
