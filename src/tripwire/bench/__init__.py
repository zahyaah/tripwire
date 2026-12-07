"""Public-benchmark support (CAPABILITY-MAP.md § τ²-bench extension).

`protocol` is the only τ²-bench shape the rest of TripWire knows; `tau_binding` is the only file
that imports `tau2`, and nothing imports it at module load, so TripWire works without the `tau`
dependency group installed.
"""
