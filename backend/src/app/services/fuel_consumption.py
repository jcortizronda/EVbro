"""The consumption figures of a period EVbro shows on every screen (owner's decision, 05-12-2026), out of its trips.

- **Consumo EV** (kWh/100 km, `ev_figure`): the battery spent on the fully electric trips (`stats.counts_for_ev_consumption`).
- **Consumo HEV**: litres per 100 km driven in hybrid mode, with the engine running and the battery helping, as a non-plug-in
  hybrid would (the owner, 05-12-2026); not a «petrol only» figure. Its km are those the car's EV odometer did not count: that
  odometer only moves with the engine off, also inside a trip where the engine ran part of the way (05-12-2026, the trips of 30
  days with the engine seen: 96–100 % had EV km, a median of 26–45 % of the trip). In those trips the battery mostly goes down
  (30 days on the server: −371 kWh net in the S700s' trips with the engine, 40 kWh gained in the ones where it rose): the battery
  helps much more than the engine charges it.
- **Consumo combinado**: litres per 100 km over all the km, electric ones included.

The two odometers count whole km and do not tick together: what they move while the car stands still after a trip is that
trip's (`stats.ev_split`), or a km the EV one caught up once parked would count as driven with the engine.

The litres are the tank gauge's (points × the tank of the car's sheet, `trip_detector.signed_fuel_litres`): a point either way
cancels out over a period, and the period's total is kept at 0 or more. Only the trips whose EV odometer is known at both ends
(`stats.ev_km`) enter the HEV figure, litres and km alike.

**How much a figure can be trusted is a matter of points, not km** (analysis of 05-12-2026 with the server's data; docs/stats.md, «Cuánto vale una cifra»):
the battery and the tank gauge are read in whole points, and the gauge also lags about half a point behind the engine, so each
trip carries up to a point of error either way. Below `MIN_POINTS` points behind it a period has no figure; below `EXACT_POINTS`
the figure is an estimate (`…_approx`, shown with «≈»); from there on the rounding weighs a few per cent and what changes from
week to week is the driving itself. On top, a petrol figure needs `MIN_KM`.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Optional

MIN_KM = 20.0
MIN_POINTS = 5.0        # fewer battery / tank points behind a period's figure: none (one point either way is 20 % or more)
EXACT_POINTS = 10.0     # fewer: the figure is an estimate («≈»)


def grade(points: float) -> Optional[bool]:
    """Whether a figure with these points behind it is shown and how: None = not shown, True = an estimate («≈»), False = a figure."""
    if points < MIN_POINTS:
        return None
    return points < EXACT_POINTS


DEFAULT_CAPACITY_KWH = 19.27      # the sheet's default (services/vehicle_profiles.py)


def ev_points(d: Any, capacity_kwh: Optional[float]) -> float:
    """Battery points a trip spent: its two readings, the stored figure (typed by hand; the column is 0 by default, so 0 says
    nothing), or its kWh (typed by hand) over the sheet's capacity."""
    if d.start_battery_pct is not None and d.end_battery_pct is not None:
        return max(0.0, d.start_battery_pct - d.end_battery_pct)
    if d.battery_used_pct:
        return max(0.0, d.battery_used_pct)
    if d.energy_consumed_kwh:
        return max(0.0, d.energy_consumed_kwh / (capacity_kwh or DEFAULT_CAPACITY_KWH) * 100.0)
    return 0.0


def ev_figure(drives: Iterable[Any], capacity_kwh: Optional[float]) -> Dict[str, Any]:
    """`{"kwh_per_100km", "kwh_per_100km_approx", "wh_per_km", "points", "km", "kwh"}` of the fully electric trips among these (closed) ones.
    A trip that did not move a battery point enters with its km and no energy (`stats.counts_for_ev_consumption`): leaving it out
    kept the trips whose rounding added a point and dropped the ones it took away, and the figure came out high."""
    from app.services.stats import MIN_DRIVE_KM, counts_for_ev_consumption

    km = kwh = points = 0.0
    for d in drives:
        if counts_for_ev_consumption(d):
            km += d.distance_km or 0.0
            kwh += d.energy_consumed_kwh or 0.0
            points += ev_points(d, capacity_kwh)
    shown = grade(points) if km >= MIN_DRIVE_KM else None
    return {
        "kwh_per_100km": round(kwh / km * 100.0, 1) if shown is not None else None,
        "kwh_per_100km_approx": bool(shown),
        "wh_per_km": round(kwh * 1000.0 / km, 1) if shown is not None else None,
        "points": round(points, 1), "km": round(km, 1), "kwh": round(kwh, 2),
    }


def petrol_figures(drives: Iterable[Any], tank_liters: Optional[float]) -> Dict[str, Any]:
    """`{"l_per_100km_hev", "l_per_100km_hev_approx", "l_per_100km_combined", "l_per_100km_combined_approx", "hev_km", "km",
    "points"}` of these (closed) trips. A figure is None below `MIN_KM` or `MIN_POINTS` tank points, an estimate below
    `EXACT_POINTS`."""
    from app.services.stats import ev_split
    from app.services.trip_detector import signed_fuel_litres

    drives = list(drives)
    split = ev_split(drives)                          # each trip's km and EV km, with what the counters moved after it, parked
    km = litres = known_km = known_ev_km = known_litres = 0.0
    for d in drives:
        trip_litres = signed_fuel_litres(d, tank_liters)
        km += d.distance_km or 0.0
        litres += trip_litres
        if id(d) in split:
            known_km += split[id(d)][0]
            known_ev_km += split[id(d)][1]
            known_litres += trip_litres
    hev_km = max(0.0, known_km - known_ev_km)
    per_point = (tank_liters or 50.0) / 100.0
    hev = grade(max(0.0, known_litres) / per_point) if hev_km >= MIN_KM else None
    combined = grade(max(0.0, litres) / per_point) if km >= MIN_KM else None
    return {
        "l_per_100km_hev": round(max(0.0, known_litres) / hev_km * 100.0, 1) if hev is not None else None,
        "l_per_100km_hev_approx": bool(hev),
        "l_per_100km_combined": round(max(0.0, litres) / km * 100.0, 1) if combined is not None else None,
        "l_per_100km_combined_approx": bool(combined),
        "hev_km": round(hev_km, 1),
        "km": round(km, 1),
        "points": round(max(0.0, litres) / per_point, 1),
    }


def grid_figure(drives: Iterable[Any], charges: Iterable[Any], since: Any, loss_pct: Optional[float]) -> Dict[str, Any]:
    """`{"kwh_per_100km_combined", "kwh_per_100km_combined_approx", "km", "kwh", "points"}`: the grid kWh charged ÷ every km driven, the
    electric twin of the combined petrol figure (owner's request, 07-12-2026). Only what EVbro followed counts: the trips and the
    charges from `since` (the car's first stored reading) on, never the km since it was bought nor charges imported from before it
    (their trips were never recorded). Charges EVbro did not see make it come out low; with fewer battery points charged than
    `MIN_POINTS` there is no figure, under `EXACT_POINTS` it is an estimate («≈»)."""
    from app.services.energy_recalc import grid_kwh
    from app.services.stats import MIN_DRIVE_KM

    km = sum((d.distance_km or 0.0) for d in drives if since is None or d.start_time >= since)
    kwh = points = 0.0
    for c in charges:
        if since is not None and (c.start_time is None or c.start_time < since) or getattr(c, "date_unknown", False):
            continue
        kwh += c.kwh_used or grid_kwh(c.kwh_added or 0.0, loss_pct)
        if c.start_battery_pct is not None and c.end_battery_pct is not None:
            points += max(0.0, c.end_battery_pct - c.start_battery_pct)
        elif getattr(c, "battery_gain_pct", None):
            points += max(0.0, c.battery_gain_pct)
    shown = grade(points) if km >= MIN_DRIVE_KM else None
    return {"kwh_per_100km_combined": round(kwh / km * 100.0, 1) if shown is not None and km > 0 else None,
            "kwh_per_100km_combined_approx": bool(shown), "km": round(km, 1), "kwh": round(kwh, 2), "points": round(points, 1)}
