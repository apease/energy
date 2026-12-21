"""A browser-based monitor for an OutBack solar-plus-battery system.

It reads the MATE3 Data Stream (or replays SD-card logs, or simulates a
system), shows battery state of charge and the power flowing from the solar
array, generator or grid, battery and loads, lists the devices that loadid
estimates are drawing power, and raises alerts for faults, voltage limits and
other anomalies.  Run: python -m monitor --config examples/site.json --demo
"""
