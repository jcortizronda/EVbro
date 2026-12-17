"""Usable battery capacity measured from the charging curve, not from the sheet.

The kWh stored on a charge are an estimate (points gained × the sheet's capacity), so dividing them by the points gained gives the
sheet's capacity back: useless to follow the battery's health. The curve is a measurement: every point of a charge (every ~2 min)
carries the pack's power (`power_kw`, or voltage × current). Integrating it gives the energy that went into the battery, and
dividing by the points gained gives the usable capacity the car really showed (checked 2026-11-01 on real charges: 36.3 and 35.6 kWh
on an S900 whose sheet says 34.5; 19.5 kWh on a car with 19.27).

Limits, said plainly: the state of charge comes in whole points, so a charge of 20 points has a ±5 % error; the energy is measured at
the pack, so it includes a little loss inside the battery (a few percent above the sheet is normal). It follows a trend over months;
it is not a laboratory test.
"""
from __future__ import annotations

import statistics
from typing import Iterable, NamedTuple, Optional

MIN_POINTS_GAINED = 20.0          # fewer points: the whole-point rounding of the state of charge weighs too much
_TRAPEZOID_SIDES = 2                # the two readings that bound each slice of the curve
MAX_GAP_SECONDS = 10 * 60         # a hole in the curve longer than this and the energy can no longer be trusted
# Above this typical power the charge is a fast (DC) one: more energy per point than at home, so it is not mixed into the trend
# (calculations audit A8; none on the owner's server in November 2026, every curve under 11 kW)
DC_POWER_KW = 22.0


class Measure(NamedTuple):
    energy_kwh: float             # what the pack took over the stretch measured
    points: float                 # the points gained over it
    median_power_kw: float

    @property
    def capacity_kwh(self) -> float:
        return self.energy_kwh / self.points * 100.0

    @property
    def is_fast(self) -> bool:
        return self.median_power_kw > DC_POWER_KW


def _power_kw(p) -> Optional[float]:
    if p.power_kw is not None and p.power_kw > 0:
        return p.power_kw
    if p.voltage is not None and p.current is not None:
        return abs(p.voltage * p.current) / 1000.0
    return None


def measure(points: Iterable) -> Optional[Measure]:
    """Energy and points of one charge's curve (`ChargePoint`s in any order), or None when the curve is not good enough: too few
    points gained, a hole longer than 10 min or a point without power. The curve is cut at its first reading at 100 %: the car
    keeps taking a little energy once full, with no point to show for it, and that tail inflated the charges that end full."""
    pts = sorted((p for p in points if p.battery_pct is not None), key=lambda p: p.timestamp)
    for i, p in enumerate(pts):
        if p.battery_pct >= 100:
            pts = pts[:i + 1]
            break
    if len(pts) < 3:
        return None
    gained = pts[-1].battery_pct - pts[0].battery_pct
    if gained < MIN_POINTS_GAINED:
        return None
    energy, powers = 0.0, []
    for a, b in zip(pts, pts[1:], strict=False):         # consecutive pairs: the second list is one shorter on purpose
        dt = (b.timestamp - a.timestamp).total_seconds()
        pa, pb = _power_kw(a), _power_kw(b)
        if dt > MAX_GAP_SECONDS or pa is None or pb is None:
            return None
        energy += (pa + pb) / _TRAPEZOID_SIDES * dt / 3600.0
        powers.append(pa)
    return Measure(energy, gained, statistics.median(powers)) if energy > 0 else None


def measured_capacity_kwh(points: Iterable) -> Optional[float]:
    """Usable capacity shown by one charge's curve, or None (see `measure`)."""
    m = measure(points)
    return m.capacity_kwh if m else None


def pooled_capacity_kwh(measures: Iterable[Measure]) -> Optional[float]:
    """Capacity of several charges together: their energy over their points, so a long charge weighs more than a short one."""
    ms = list(measures)
    points = sum(m.points for m in ms)
    return sum(m.energy_kwh for m in ms) / points * 100.0 if points else None


# The line E = a + b × points needs this many charges and this spread of points between the shortest and the longest; with less, the
# slope is not better defined than the ratio of sums (calculations audit A8: «con menos de 6 cargas, cociente de sumas»)
LINE_MIN_CHARGES = 6
LINE_MIN_SPREAD = 20.0


def fitted_capacity_kwh(measures: Iterable[Measure]) -> Optional[float]:
    """Capacity of several charges from the least-squares line E = a + b × points (calculations audit A8): b × 100 is the capacity,
    and `a` takes what every charge carries whatever its size (the edges of the curve, a tail once full), which the ratio of sums
    spreads over the points. With fewer than LINE_MIN_CHARGES charges, their points spread less than LINE_MIN_SPREAD or a line that
    does not rise, the ratio of sums (`pooled_capacity_kwh`). Example: 20, 40, 60, 20, 40 and 60 points with 0.35 kWh each plus a
    0.5 kWh tail: the line gives 35.0 kWh, the ratio of sums 36.25."""
    ms = list(measures)
    if len(ms) < LINE_MIN_CHARGES or max(m.points for m in ms) - min(m.points for m in ms) < LINE_MIN_SPREAD:
        return pooled_capacity_kwh(ms)
    mean_x = sum(m.points for m in ms) / len(ms)
    mean_y = sum(m.energy_kwh for m in ms) / len(ms)
    spread = sum((m.points - mean_x) ** 2 for m in ms)
    slope = sum((m.points - mean_x) * (m.energy_kwh - mean_y) for m in ms) / spread
    return slope * 100.0 if slope > 0 else pooled_capacity_kwh(ms)
