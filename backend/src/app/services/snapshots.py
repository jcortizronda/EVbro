"""The columns of a stored reading (`telemetry_snapshots`) that come straight from the parsed telemetry, in one list.

Structure audit M1: the list was written field by field twice, besides the model: when the poller saves a reading and when the API
answers with the last stored one. A field added to one and not to the other was saved and never shown, or the other way round.
"""
from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

SNAPSHOT_FIELDS = (
    "online_status", "state", "battery_level", "electric_range_km", "total_range_km", "fuel_level", "odometer_km", "speed_kmh",
    "latitude", "longitude", "altitude", "heading", "outside_temp", "inside_temp", "climate_on", "target_temp", "battery_voltage",
    "battery_current", "charge_power_kw", "is_charging", "cable_connected", "fast_charging", "remaining_charge_time_min", "is_locked",
    "doors", "windows", "tyre_pressures", "tyre_temps", "raw_data",
)


def snapshot_fields(telemetry: Mapping[str, Any]) -> Dict[str, Any]:
    """The values of a parsed reading for a new `TelemetrySnapshot` (every field must be there: `parse_telemetry_data` sets them all)."""
    return {name: telemetry[name] for name in SNAPSHOT_FIELDS}


# A temperature the car could not measure does not arrive as a gap: the car sends one end of the sensor's range. On the owner's
# server (30 days to 13-12-2026) three S800 gave «−40 °C» inside the car and in the four tyres, a Tiggo 7 PHEV «−40 °C» in the tyres
# of 170 readings, and three S700 «87 °C» inside (127 − 40, the other end) for a single reading between 18 and 9 °C. None of them
# is a temperature: they went to the app, to Home Assistant and to the history as one.
CABIN_TEMP_FILLERS = (-40.0, 87.0)          # °C: at or beyond either end, no reading
TYRE_TEMP_FILLER = -40.0                    # °C: only this end has been seen in the tyres


def _cabin_temp(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and CABIN_TEMP_FILLERS[0] < value < CABIN_TEMP_FILLERS[1]:
        return value
    return None


def without_filler_temperatures(telemetry: Dict[str, Any]) -> Dict[str, Any]:
    """`telemetry` as is, or a copy without the cabin and tyre temperatures that are the sensor's «no reading» (`raw_data` keeps
    what the car sent). It lives here and not in `core/telemetry.py`, which mirrors the Home Assistant integration."""
    inside = telemetry.get("inside_temp")
    tyres = telemetry.get("tyre_temps") or {}
    bad_inside = inside is not None and _cabin_temp(inside) is None
    bad_tyres = [k for k, v in tyres.items() if isinstance(v, (int, float)) and v <= TYRE_TEMP_FILLER]
    if not bad_inside and not bad_tyres:
        return telemetry
    out = dict(telemetry)
    if bad_inside:
        out["inside_temp"] = None
    if bad_tyres:
        out["tyre_temps"] = {k: (None if k in bad_tyres else v) for k, v in tyres.items()}
    return out
