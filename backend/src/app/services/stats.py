"""Statistics of a car's history, ready to draw (Más → Estadísticas).

Everything comes from what EVbro already stores: drives, charging sessions, refuels, expenses and workshop logs. Nothing is read
from the car here. Months follow the server's time zone. Only drives of at least `MIN_DRIVE_KM` enter the consumption figures, and the
battery capacity is MEASURED from each charge's curve (services/battery_capacity.py): the energy the pack took ÷ the points gained,
only for charges of at least 20 points with a complete curve.
"""
from __future__ import annotations

import bisect
import datetime
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    ChargePoint,
    ChargingSession,
    Drive,
    Expense,
    MaintenanceItem,
    MaintenanceLog,
    Refuel,
    TelemetrySnapshot,
    Vehicle,
)
from app.i18n import _
from app.services import battery_capacity, energy_recalc, fuel_consumption, odometer, periods, zones
from app.services.manual_charges import energy_kwh
from app.services.trip_detector import signed_fuel_litres

MIN_DRIVE_KM = 2.0     # below this, one battery point and the odometer's whole-km rounding give meaningless figures (measured 2026-11-01: 1–2 km drives averaged 52 kWh/100 km, 2–3 km ones 17.5)
IDLE_GAP_H = 6.0
IDLE_NOISE_PTS = 2.0          # a parked car's shown battery can rise this much without a charge (it wobbles a point or two)
# A trip «with petrol» went down this many tank points (or the engine was seen): the gauge wobbles a point either way, and one
# point (0.6-0.7 l) took electric trips out of the electric consumption (calculations audit A10)
PETROL_MIN_POINTS = 2.0
PERIODS = {"12m": 365, "all": None}


def ev_km(d: Drive) -> Optional[float]:
    """Difference of the car's electric-only odometer («Cuentakilómetros EV») between the trip's ends. ONLY for sums over many
    trips (months, periods): the EV counter and the total one both count whole km and tick about half a km apart (readings of
    11/12-11-2026), so one trip can come out a km over or under even when all of it was electric. In a sum those errors cancel
    out; per trip they are noise, so this is never shown nor used to judge a single trip. None when a reading is missing or
    the pair does not fit the trip."""
    start, end = d.start_ev_odometer, d.end_ev_odometer
    if not start or not end or end < start:
        return None
    km = end - start
    if km > (d.distance_km or 0.0) + 1:   # more than the phase between the counters: not a pair of the same trip
        return None
    return km


CATCH_UP_KM, CATCH_UP_EV_KM = 1.0, 2.0     # what the counters may still move after a trip with the car standing still


def ev_split(drives) -> Dict[int, Tuple[float, float]]:
    """`(km, EV km)` of each trip whose EV odometer is known (`ev_km`), keyed by `id(trip)`, with what the two counters moved
    while the car stood still before the car's next trip added to it. Both count whole km and do not tick together: after a
    short electric trip the total one may have moved and the EV one not yet, and the EV one catches up once the car is parked
    (the owner saw it on short trips; 05-12-2026, 30 days on the server: 108 times +1 EV km with the total one still, 142 km in
    all). Left out, those km counted as driven with the engine. A gap bigger than `CATCH_UP_KM` / `CATCH_UP_EV_KM` is a drive
    EVbro did not see: nothing is added. For sums over a period only, like `ev_km`."""
    out: Dict[int, Tuple[float, float]] = {}
    ordered = sorted(drives, key=lambda d: (d.vin or "", d.start_time))
    for i, d in enumerate(ordered):
        electric = ev_km(d)
        if electric is None:
            continue
        km = d.distance_km or 0.0
        nxt = ordered[i + 1] if i + 1 < len(ordered) else None
        if (nxt is not None and nxt.vin == d.vin and nxt.start_ev_odometer and d.end_ev_odometer
                and nxt.start_odometer is not None and d.end_odometer is not None):
            moved, moved_ev = nxt.start_odometer - d.end_odometer, nxt.start_ev_odometer - d.end_ev_odometer
            if 0 <= moved <= CATCH_UP_KM and 0 <= moved_ev <= CATCH_UP_EV_KM:
                km, electric = km + moved, electric + moved_ev
        out[id(d)] = (km, electric)
    return out


def electric_only(d: Drive) -> Optional[bool]:
    """Whether the trip was driven without petrol: the engine was not seen and the tank went down less than PETROL_MIN_POINTS
    (calculations audit A10: «2 points or the engine seen»; one point is the gauge wobbling). The EV odometer is too coarse to judge
    one trip (`ev_km`). None when the tank was not read. Example: 30 % → 29 % with no engine seen is electric; 30 % → 28 % is not."""
    if getattr(d, "engine_seen", None):
        return False                                     # the engine ran: a point of petrol may not show on the gauge (A5)
    if d.start_fuel is not None and d.end_fuel is not None:
        return d.start_fuel + (d.fuel_refuelled_pct or 0.0) - d.end_fuel < PETROL_MIN_POINTS
    if d.fuel_used_l is not None:
        return d.fuel_used_l <= 0
    return None


def counts_for_ev_consumption(d: Drive) -> bool:
    """Drives that enter the electric consumption (kWh/100 km): long enough, with the battery read and fully electric. When the
    petrol engine runs it also charges the battery, so the battery points spent understate what driving cost and the
    consumption would come out lower than real (owner's observation, 10-11-2026).

    A trip that did not move a battery point counts, with its km and no energy (05-12-2026): the battery is read in whole
    points, so a short trip that spent 0.7 of a point shows 1 or 0 depending on where the rounding fell. Keeping only the ones
    that showed a point kept the trips the rounding made dearer and dropped the cheaper ones (11 S700 / S800 / S900 trips of 90
    days, 41 km: the figure was 0.1–0.2 kWh/100 km high). A rise stays out: on an electric trip it is a charge EVbro did not
    see or an odd reading (+30, +68, +91 points seen). Without the battery read, a trip counts with its kWh typed by hand."""
    if (d.distance_km or 0) < MIN_DRIVE_KM or electric_only(d) is False:
        return False
    if d.start_battery_pct is not None and d.end_battery_pct is not None:
        return d.end_battery_pct <= d.start_battery_pct
    return bool(d.energy_consumed_kwh)


def _month(dt: datetime.datetime, tz) -> str:
    return dt.replace(tzinfo=datetime.timezone.utc).astimezone(tz).strftime("%Y-%m")


def _r(v: Optional[float], d: int = 1) -> Optional[float]:
    return None if v is None else round(v, d)


def _bucket(value: float, size: float) -> float:
    return (value // size) * size


_CAPACITY_CACHE: Dict[tuple, Optional[battery_capacity.Measure]] = {}
_CAPACITY_CACHE_MAX = 20_000


def reset_state() -> None:
    """Forgets the measured capacities, as a restart of the process does (tests: charge ids repeat from one test database to the
    next; structure audit A2)."""
    _CAPACITY_CACHE.clear()
# «Compared with its first months» needs two stretches of this length that do not overlap, with this many charges in each
HEALTH_WINDOW = datetime.timedelta(days=90)
HEALTH_MIN_CHARGES = 3
# A measured capacity this far from the sheet's says the sheet is wrong (on 28-11-2026 a car with 18.3 kWh on its sheet measured 32)
SHEET_SUSPECT_RANGE = (80.0, 130.0)


def _cap_key(c: ChargingSession) -> tuple:
    """A closed charge with the same id, end and battery points has the same curve (an edit changes one of them)."""
    return (c.id, c.vin, c.end_time, c.start_battery_pct, c.end_battery_pct)


async def _measures(session: AsyncSession, charges: List[ChargingSession]) -> List[tuple]:
    """(charge, Measure) of each big charge whose curve can be measured, oldest first. A closed charge's measure does not change: it is
    kept, and only the curves of the charges not seen yet are read (reading every curve of the period took ~0.4 s with a year of
    charges; performance audit of 27-11-2026, B2)."""
    big = [c for c in sorted(charges, key=lambda c: c.start_time) if c.start_battery_pct is not None and c.end_battery_pct is not None
           and c.end_battery_pct - c.start_battery_pct >= battery_capacity.MIN_POINTS_GAINED]
    missing = [c for c in big if _cap_key(c) not in _CAPACITY_CACHE]
    points: Dict[int, List[Any]] = defaultdict(list)
    if missing:
        for p in (await session.execute(select(ChargePoint).where(ChargePoint.charging_session_id.in_([c.id for c in missing])))).scalars():
            points[p.charging_session_id].append(p)
    out = []
    for c in big:
        key = _cap_key(c)
        if key in _CAPACITY_CACHE:
            m = _CAPACITY_CACHE[key]
        else:
            m = battery_capacity.measure(points[c.id])
            if c.end_time is not None:                   # a charge still going on gets new points: measured again next time
                _CAPACITY_CACHE[key] = m
                if len(_CAPACITY_CACHE) > _CAPACITY_CACHE_MAX:
                    _CAPACITY_CACHE.pop(next(iter(_CAPACITY_CACHE)))
        if m is not None:
            out.append((c, m))
    return out


def _fast(c: ChargingSession, m: battery_capacity.Measure) -> bool:
    """A fast (DC) charge: marked so (the car's fast-charging gun, or by hand) or with a DC power. The gun alone is not enough to tell
    by power: on 28-11-2026 the only car seen on it charged at 9.9 kW on average (21.5 at most), within reach of an AC charger's figure."""
    return (c.charge_type or "").lower() == "dc" or m.is_fast


def _against_first_months(measured: List[tuple]) -> Optional[Dict[str, Any]]:
    """The last 90 days of charges against the car's own first 90 (calculations audit A8). The sheet is the energy the battery gives
    out; a charge measures what it takes in, a few percent more: a new car showed 103-105 % of its sheet and one that had lost 5 %
    looked healthy at 98-100. Against itself that offset cancels out. None until there are two separate stretches."""
    if not measured:
        return None
    first_at, last_at = measured[0][0].start_time, measured[-1][0].start_time
    if last_at - first_at < 2 * HEALTH_WINDOW:
        return None
    first = [m for c, m in measured if c.start_time < first_at + HEALTH_WINDOW]
    last = [m for c, m in measured if c.start_time > last_at - HEALTH_WINDOW]
    if len(first) < HEALTH_MIN_CHARGES or len(last) < HEALTH_MIN_CHARGES:
        return None
    then, now = battery_capacity.fitted_capacity_kwh(first), battery_capacity.fitted_capacity_kwh(last)
    return {"first_kwh": _r(then, 1), "first_charges": len(first), "since": first_at.date().isoformat(),
            "pct": _r(now / then * 100) if then else None}


async def measured_battery_health(session: AsyncSession, vin: str, charges: List[ChargingSession], tz) -> tuple:
    """Usable capacity MEASURED from the curve of each big charge (services/battery_capacity.py): per month for the charges given,
    and, from the whole history, how the battery is now: against its own first months and, as a reference, against the sheet.
    Fast (DC) charges stay out: they take more energy per point. Shared by Estadísticas and the car book (services/car_book.py)."""
    cap_months: Dict[str, List[float]] = defaultdict(list)
    for c, m in await _measures(session, charges):
        if not _fast(c, m):
            cap_months[_month(c.start_time, tz)].append(m.capacity_kwh)
    health = [{"month": k, "capacity_kwh": _r(sum(v) / len(v), 2), "charges": len(v)} for k, v in sorted(cap_months.items())]

    every = list((await session.execute(select(ChargingSession).where(ChargingSession.vin == vin))).scalars())
    measured = [(c, m) for c, m in await _measures(session, every) if not _fast(c, m)]
    nominal = (await session.execute(select(Vehicle.battery_capacity_kwh).where(Vehicle.vin == vin))).scalar_one_or_none()
    # how the battery is now: the AC charges of its last 90 days (from its latest measured charge), by the line E = a + b × points
    # with 6 or more, else by the ratio of sums (calculations audit A8; it was the last 5 charges whatever their age)
    recent = [m for c, m in measured if c.start_time > measured[-1][0].start_time - HEALTH_WINDOW] if measured else []
    now_kwh = battery_capacity.fitted_capacity_kwh(recent)
    pct = _r(now_kwh / nominal * 100) if now_kwh and nominal else None
    summary = {"nominal_kwh": nominal, "measured_kwh": _r(now_kwh, 1), "charges": len(recent), "pct_of_nominal": pct,
               "vs_first_months": _against_first_months(measured),
               # two charges or more that agree far from the sheet: the sheet's capacity is probably not this car's, and the kWh of
               # every trip and charge come from it
               "sheet_suspect": bool(pct is not None and len(recent) >= 2 and not SHEET_SUSPECT_RANGE[0] <= pct <= SHEET_SUSPECT_RANGE[1])}
    return health, summary


# Periods of days are the home page's and Energía's figures (totals only): no battery health unless asked for (performance audit B2)
_NO_HEALTH_BY_DEFAULT = ("7d", "30d", "90d")


async def compute(session: AsyncSession, vin: str, period: str = "12m", frm: Optional[str] = None, to: Optional[str] = None,
                  with_health: Optional[bool] = None) -> Dict[str, Any]:
    """`period` is a preset of services/periods.py (`12m` by default) or `custom` with `frm`/`to` (`YYYY-MM`). `with_health` says
    whether to measure the battery health (it reads every charge of the car and its curves); by default yes, except for the periods
    of days (`7d`, `30d`, `90d`) that the home page and the Energía tab ask for, which only use the totals (performance audit B2)."""
    if with_health is None:
        with_health = period not in _NO_HEALTH_BY_DEFAULT
    tz = await zones.of_vin(session, vin)                  # months are those of the owner's clock (services/zones.py)
    bounds = periods.resolve(period, frm, to, tz=tz)

    def recent(column):
        return periods.condition(column, bounds)

    # closed trips only, as Viajes counts them: an open one has no final km yet (calculations E22)
    drives = list((await session.execute(select(Drive).where(Drive.vin == vin, recent(Drive.start_time), Drive.end_time.isnot(None))
                                         .order_by(Drive.start_time))).scalars())
    charges = list((await session.execute(select(ChargingSession).where(ChargingSession.vin == vin, recent(ChargingSession.start_time))
                                          .order_by(ChargingSession.start_time))).scalars())
    refuels = list((await session.execute(select(Refuel).where(Refuel.vin == vin, recent(Refuel.timestamp)))).scalars())
    expenses = list((await session.execute(select(Expense).where(Expense.vin == vin, recent(Expense.date)))).scalars())
    logs = list((await session.execute(select(MaintenanceLog).join(MaintenanceItem, MaintenanceLog.item_id == MaintenanceItem.id)
                                       .where(MaintenanceItem.vin == vin, recent(MaintenanceLog.service_date)))).scalars())

    # ── per month ──
    tank, capacity = (await session.execute(select(Vehicle.fuel_tank_liters, Vehicle.battery_capacity_kwh)
                                            .where(Vehicle.vin == vin))).first() or (None, None)
    months: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    split = ev_split(drives)
    for d in drives:
        m = months[_month(d.start_time, tz)]
        m["km"] += d.distance_km or 0.0
        m["kwh_used"] += d.energy_consumed_kwh or 0.0
        m["liters_used"] += signed_fuel_litres(d, tank)
        if counts_for_ev_consumption(d):
            m["eff_km"] += d.distance_km
            m["eff_kwh"] += d.energy_consumed_kwh or 0.0
            m["eff_pts"] += fuel_consumption.ev_points(d, capacity)
        if id(d) in split:                              # with what the counters moved after it, parked (`ev_split`)
            known, km_ev = split[id(d)]
            m["ev_km"] += km_ev
            m["ev_known_km"] += known
    for c in charges:
        m = months[_month(c.start_time, tz)]
        m["kwh_charged"] += energy_kwh(c)
        m["cost_charges"] += c.charge_cost or 0.0
    for r in refuels:
        m = months[_month(r.timestamp, tz)]
        m["liters"] += r.liters or 0.0
        m["cost_fuel"] += r.total_cost or 0.0
    for e in expenses:
        months[_month(e.date, tz)]["cost_other"] += e.amount or 0.0
    for log in logs:
        months[_month(log.service_date, tz)]["cost_maintenance"] += log.cost or 0.0

    monthly: List[Dict[str, Any]] = []
    for key in sorted(months):
        m = months[key]
        total = m["cost_charges"] + m["cost_fuel"] + m["cost_other"] + m["cost_maintenance"]
        monthly.append({"month": key, "km": _r(m["km"]), "kwh_used": _r(m["kwh_used"]), "liters_used": _r(max(0.0, m["liters_used"])),
                        "kwh_charged": _r(m["kwh_charged"]), "liters": _r(m["liters"]),
                        "cost_charges": _r(m["cost_charges"], 2), "cost_fuel": _r(m["cost_fuel"], 2), "cost_other": _r(m["cost_other"], 2),
                        "cost_maintenance": _r(m["cost_maintenance"], 2), "cost_total": _r(total, 2),
                        "cost_per_km": _r(total / m["km"], 3) if m["km"] >= 20 else None,
                        # a month's bar needs the same battery points as any period's figure (services/fuel_consumption.py)
                        "kwh_per_100km": (_r(m["eff_kwh"] / m["eff_km"] * 100)
                                          if m["eff_km"] >= MIN_DRIVE_KM and fuel_consumption.grade(m["eff_pts"]) is not None else None),
                        # electric and petrol km of the trips with the EV odometer at both ends; the rest of `km` is unknown
                        "ev_km": _r(m["ev_km"]), "fuel_km": _r(max(0.0, m["ev_known_km"] - m["ev_km"])),
                        "ev_pct": _r(min(100.0, m["ev_km"] / m["ev_known_km"] * 100), 0) if m["ev_known_km"] > 0 else None})

    # ── consumption by average speed (a by-temperature chart was dropped on 2026-10-31: the car never reports the outside temperature) ──
    def buckets(key_fn, size: int, label_fn) -> List[Dict[str, Any]]:
        acc: Dict[float, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for d in drives:
            value = key_fn(d)
            if value is None or not counts_for_ev_consumption(d):
                continue
            b = acc[_bucket(value, size)]
            b["km"] += d.distance_km
            b["kwh"] += d.energy_consumed_kwh or 0.0
            b["pts"] += fuel_consumption.ev_points(d, capacity)
            b["n"] += 1
        # a speed band's bar needs the same battery points as any period's figure
        return [{"label": label_fn(k, size), "from": k, "kwh_per_100km": _r(v["kwh"] / v["km"] * 100), "drives": int(v["n"])}
                for k, v in sorted(acc.items()) if v["km"] > 0 and fuel_consumption.grade(v["pts"]) is not None]

    by_speed = buckets(lambda d: d.speed_avg_kmh if (d.speed_avg_kmh or 0) > 0 else None, 10, lambda k, s: f"{int(k)}–{int(k + s)} km/h")

    # ── usable capacity measured in big charges (their curve), per month, and against the sheet's capacity ──
    battery_health, battery_capacity_summary = (await measured_battery_health(session, vin, charges, tz) if with_health else ([], None))

    # ── charges by place ──
    places: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for c in charges:
        p = places[c.address or "Sin dirección"]
        p["kwh"] += energy_kwh(c)
        p["cost"] += c.charge_cost or 0.0
        p["count"] += 1
    charges_by_place = sorted(({"address": k, "kwh": _r(v["kwh"]), "cost": _r(v["cost"], 2), "count": int(v["count"])} for k, v in places.items()),
                              key=lambda p: -(p["kwh"] or 0))[:8]

    # ── idle drain: battery lost between the end of a drive and the start of the next, with no charge in between ──
    charge_starts = sorted(c.start_time for c in charges)
    # Per month, the points lost over the hours parked (Σ points ÷ Σ hours), a small rise counted as what it is: the shown battery
    # wobbles a point either way, and the mean of each stop's rate without the rises read about 30 % high (calculations A7)
    drain_months: Dict[str, List[float]] = defaultdict(lambda: [0.0, 0.0, 0])
    for prev, nxt in zip(drives, drives[1:], strict=False):
        if prev.end_time is None or prev.end_battery_pct is None or nxt.start_battery_pct is None:
            continue
        hours = (nxt.start_time - prev.end_time).total_seconds() / 3600.0
        if hours < IDLE_GAP_H:
            continue
        # a charge started in the stop: the first start at or after its beginning, found by bisection instead of a walk through
        # every charge for every stop (performance audit B1)
        first = bisect.bisect_left(charge_starts, prev.end_time)
        if first < len(charge_starts) and charge_starts[first] <= nxt.start_time:
            continue
        drop = prev.end_battery_pct - nxt.start_battery_pct
        if drop < -IDLE_NOISE_PTS or drop > 40:          # a bigger rise is a charge EVbro did not see, not drain
            continue
        month = drain_months[_month(prev.end_time, tz)]
        month[0] += drop
        month[1] += hours
        month[2] += 1
    idle_drain = [{"month": k, "pct_per_day": _r(max(0.0, pts / hours * 24.0), 2), "stops": int(n)}
                  for k, (pts, hours, n) in sorted(drain_months.items()) if hours > 0]

    km = sum(m["km"] or 0 for m in monthly)
    cost_total = sum(m["cost_total"] or 0 for m in monthly)
    # The cost per km of the whole period divides by the km the odometer moved while those costs were spent, the same as Costes
    # (services/odometer.py): the km of the trips EVbro saw left out the costs imported from before them (239.9 €/100 km on the demo)
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    dated = [d.start_time for d in drives] + [c.start_time for c in charges] + [r.timestamp for r in refuels] + [e.date for e in expenses] \
        + [log.service_date for log in logs]
    cost_km = (await odometer.km_between(session, vehicle, min(dated) if bounds[0] is None else bounds[0], bounds[1])
               if vehicle is not None and dated else None) or km            # no odometer readings: the trips' km, as before
    ev_total = sum(months[k]["ev_km"] for k in months)
    ev_known = sum(months[k]["ev_known_km"] for k in months)
    # electric consumption of the whole period: fully electric drives (the Energía tab shows the 30-day value), with the points
    # rule of services/fuel_consumption.py
    ev = fuel_consumption.ev_figure(drives, capacity)
    totals = {"km": _r(km), "kwh_charged": _r(sum(m["kwh_charged"] or 0 for m in monthly)), "liters": _r(sum(m["liters"] or 0 for m in monthly)),
              "cost_total": _r(cost_total, 2), "cost_per_km": _r(cost_total / cost_km, 3) if cost_km and cost_km >= 20 else None, "drives": len(drives), "charges": len(charges),
              "kwh_per_100km": ev["kwh_per_100km"], "kwh_per_100km_approx": ev["kwh_per_100km_approx"],
              "ev_km": _r(ev_total), "ev_pct": _r(min(100.0, ev_total / ev_known * 100), 0) if ev_known > 0 else None}
    # petrol: Consumo HEV (per km in hybrid mode) and combinado (per km of all), services/fuel_consumption.py. An electric car has no
    # tank: no petrol figure at all (None, never a 0 the screens would show), whatever stray fuel level its trips may hold
    electric = vehicle is not None and not vehicle.has_tank
    petrol = fuel_consumption.petrol_figures(drives, tank)
    if electric:
        petrol = {k: (False if k.endswith("_approx") else None) for k in petrol}
    # electricity combined: grid kWh charged ÷ every km, only from the car's first stored reading on (charges imported from before it
    # had no recorded trips), with what it cost per 100 km of energy together with the petrol (07-12-2026)
    first_seen = (await session.execute(select(func.min(TelemetrySnapshot.timestamp)).where(TelemetrySnapshot.vin == vin))).scalar()
    grid = fuel_consumption.grid_figure(drives, charges, first_seen, vehicle.charge_loss_pct if vehicle else None)
    totals.update({"kwh_per_100km_combined": grid["kwh_per_100km_combined"],
                   "kwh_per_100km_combined_approx": grid["kwh_per_100km_combined_approx"]})
    priced = [r for r in refuels if r.price_per_liter]
    litre_price = (sum(r.price_per_liter * (r.liters or 0) for r in priced) / sum(r.liters or 0 for r in priced)) if priced and sum(r.liters or 0 for r in priced) else None
    paid = [c for c in charges if c.charge_cost is not None and not (c.cost_mode == "default" and not c.cost_typed)
            and (first_seen is None or (c.start_time and c.start_time >= first_seen))]
    paid_kwh = sum(c.kwh_used or energy_recalc.grid_kwh(c.kwh_added or 0.0, vehicle.charge_loss_pct if vehicle else None) for c in paid)
    kwh_price = sum(c.charge_cost for c in paid) / paid_kwh if paid_kwh else None
    if electric:                                  # only the electricity of those km
        totals["energy_cost_per_100km"] = (round(grid["kwh_per_100km_combined"] * kwh_price, 2)
                                           if None not in (grid["kwh_per_100km_combined"], kwh_price) else None)
        totals["liters"] = None
    else:
        totals["energy_cost_per_100km"] = (round(petrol["l_per_100km_combined"] * litre_price + grid["kwh_per_100km_combined"] * kwh_price, 2)
                                           if None not in (petrol["l_per_100km_combined"], grid["kwh_per_100km_combined"], litre_price, kwh_price) else None)
    totals.update({"l_per_100km_hev": petrol["l_per_100km_hev"], "l_per_100km_hev_approx": petrol["l_per_100km_hev_approx"],
                   "l_per_100km_combined": petrol["l_per_100km_combined"],
                   "l_per_100km_combined_approx": petrol["l_per_100km_combined_approx"], "hev_km": petrol["hev_km"]})
    # one literal: tools/i18n_extract.py takes each string literal as a key
    notes = _("Los kWh de viajes y cargas se estiman a partir del porcentaje de batería y la capacidad de la ficha; la capacidad de la batería se mide con la curva de las cargas de al menos {p0} puntos y el gasto en reposo de paradas de más de {p1} horas sin carga.",
              p0=int(battery_capacity.MIN_POINTS_GAINED), p1=int(IDLE_GAP_H))
    return {"period": period, "from": frm, "to": to, "monthly": monthly, "consumption_by_speed": by_speed, "battery_health": battery_health, "battery_capacity": battery_capacity_summary,
            "charges_by_place": charges_by_place, "idle_drain": idle_drain, "totals": totals, "notes": notes}
