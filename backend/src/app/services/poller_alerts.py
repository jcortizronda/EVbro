"""Alerts of the poller: geofences, charging, fuel and battery, windows and locks, and tyre pressure, from each reading.

Part of `VehiclePoller` (services/poller.py), split out on 2026-11-09 without changing behaviour.
"""
from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import entitlements
from app.db.models import AlertState, ChargingSession, Drive, Geofence, GeofenceEvent, Vehicle
from app.db.session import async_session_factory
from app.i18n import M, Message, Num
from app.services import zones
from app.services.charge_detector import ChargeDetector, grid_charging
from app.services.charge_manager import ChargeManager
from app.services.geofence import find_geofence, haversine_distance_meters
from app.services.notification_service import NotificationService
from app.services.vehicle_runtime import UNKNOWN
from app.timeutil import utcnow

_LOGGER = logging.getLogger("app.services.poller")

# The position of a parked car, as the cloud gives it, wanders: one charging in a 50 m geofence was placed 6, 58, 28, 101, 6
# and 88 m from its centre within half an hour (23-11-2026), and every swing was an exit and an entry. Without a sign that the
# car moved, only a position this far beyond the edge counts as leaving.
GEOFENCE_EXIT_MARGIN_METERS = 300
# How long «car left with doors/windows open» or unlocked must last before alerting
SECURITY_CONFIRM_SECONDS = 5 * 60
# Tyre pressure: it must stay out of range this long (when starting off or with a warm tyre it rises 10 % without being a problem);
# the alert is sent once per tyre until every pressure has been back in range for as long
TYRE_CONFIRM_SECONDS = 10 * 60
# A LOW pressure only has to hold this long: the cold reading is the one that matters and it lasts a few minutes, because rolling
# warms the tyre and raises it (03 and 04-11-2026: 2.31 bar for 2-4 minutes, never 10). A lone reading of one sensor is not enough.
TYRE_LOW_CONFIRM_SECONDS = 2 * 60
# An episode only ends once every tyre is back inside the range by this many points of the reference (never more than half the
# tolerance): a pressure that sits on the limit sways in and out of it with the sensor's step (0.02 bar, about 1 %) and with each
# degree, and every return «in range» for ten minutes used to arm the next alert (owner's request, 30-11-2026)
TYRE_CLEAR_MARGIN_PCT = 2.0
# Low fuel alerts again only after the level has been this many points above the threshold (a refuel, not the gauge swaying)
FUEL_REARM_MARGIN = 5
# Low battery alerts again only after the level has been this many points above the threshold, or after a charge from the grid
# (a hybrid holds its battery around one level on the road, and the reading sways a point or two)
BATTERY_REARM_MARGIN = 5
# alert_states key (group «battery») left by the first look at a car, which is silent: a car that was already low when the notice
# was introduced, or when it was added to EVbro, has not gone down to the threshold. Same idea as `maintenance_advice.SEEN_MARK`.
BATTERY_SEEN_MARK = "_seen"
# «Tu mes» of the month before is announced in the first days of a month: a car that is not read on the 1st still gets it
MONTH_NOTICE_DAYS = 3

# Window and sunroof positions the car reports (`frontLeftWindowState`…), measured on a car on 18-11-2026: 0 closed; 1 and 2 the
# gap «Ventilar ventanillas» leaves (1, 2, 2, 2; on 28-10-2026 it was 1, 1, 1, 1); fully open with «Abrir ventanillas», 3 on the
# driver's window and 10 on the other three (in the whole server the driver's never reads 2 or 10, and the others hardly ever 3).
# Any other value that is not 0 counts as open too: better one alert too many than a window left open unnoticed.
WINDOW_AJAR, WINDOW_OPEN = "ajar", "open"
WINDOW_AJAR_VALUES = (1, 2)
# What the notice says for each window (and the sunroof) left ajar or open: whole sentences, like the doors below
WINDOW_TEXT = {
    "fl": {WINDOW_AJAR: M("Ventanilla delantera izquierda entreabierta."), WINDOW_OPEN: M("Ventanilla delantera izquierda abierta.")},
    "fr": {WINDOW_AJAR: M("Ventanilla delantera derecha entreabierta."), WINDOW_OPEN: M("Ventanilla delantera derecha abierta.")},
    "rl": {WINDOW_AJAR: M("Ventanilla trasera izquierda entreabierta."), WINDOW_OPEN: M("Ventanilla trasera izquierda abierta.")},
    "rr": {WINDOW_AJAR: M("Ventanilla trasera derecha entreabierta."), WINDOW_OPEN: M("Ventanilla trasera derecha abierta.")},
    "sunroof": {WINDOW_AJAR: M("Techo solar entreabierto."), WINDOW_OPEN: M("Techo solar abierto.")},
}
# What the notice says for each thing left open (the keys of `doors` in core/telemetry.py). Until 2026-11-22 the notice
# printed the keys themselves: «Puertas abiertas: fl».
DOOR_OPEN = {"fl": M("Puerta delantera izquierda abierta."), "fr": M("Puerta delantera derecha abierta."),
             "rl": M("Puerta trasera izquierda abierta."), "rr": M("Puerta trasera derecha abierta."),
             "trunk": M("Maletero abierto."), "hood": M("Capó abierto.")}


def open_windows(telemetry: Dict) -> Dict[str, str]:
    """Windows (and sunroof) the reading shows ajar or open: {"fl": "ajar", "sunroof": "open"}. The sunshade is not an opening."""
    out: Dict[str, str] = {}
    for key, value in (telemetry.get("windows") or {}).items():
        try:
            position = int(value) if value is not None else 0
        except (TypeError, ValueError):
            position = 0                                   # no data is not an opening
        if key in WINDOW_TEXT and position:
            out[key] = WINDOW_AJAR if position in WINDOW_AJAR_VALUES else WINDOW_OPEN
    return out


ATMOSPHERE_BAR = 1.013


def pressure_at_20c(bar: float, temp_c: Optional[float]) -> float:
    """A tyre's gauge pressure taken to 20 °C (the reference pressures are cold ones): absolute pressure goes with absolute
    temperature. The car sends the air temperature inside each tyre: on 24 cars of the owner's server (November 2026) the pressure
    rose a median 1.15 kPa per °C with it, what the gas law gives for 2.5 bar (calculations audit A12). Without a believable
    temperature the reading stays as it is.

    Only a tyre warmer than 20 °C is corrected (owner's decision, 09-12-2026). A reference pressure is a cold one at whatever the
    weather is, and no car sends the outside temperature: taking a tyre at 8 °C up to 20 °C added 0.15 bar, so four tyres pumped
    to 2.57 bar on a winter morning read +8-10 % and one of them alerted «high» (an S900, 07-12-2026)."""
    if temp_c is None or not 20.0 < temp_c <= 120.0:
        return bar
    return round((bar + ATMOSPHERE_BAR) * 293.15 / (temp_c + 273.15) - ATMOSPHERE_BAR, 2)


# A trip that started in (or ended at) a geofence this recently dates the exit from (or the entry into) it (calculations audit A24)
GEOFENCE_TRIP_WINDOW = datetime.timedelta(hours=6)


class AlertsMixin:
    """Methods of `VehiclePoller`; the state they use is declared there."""

    async def _check_and_dispatch_alerts(
        self, session: AsyncSession, vehicle: Vehicle, telemetry: Dict, closed_charge: Optional[ChargingSession] = None
    ) -> None:
        """Checks state transitions and sends alerts to Android and iOS. One method per alert, in this order (structure audit M1:
        the eight of them were one function of 168 lines). `closed_charge`: the charging session this same reading ended, as the
        charge detector returned it (it runs first, in the same transaction)."""
        vin = vehicle.vin

        # What each account wants to receive is decided when sending (per account); here only the car's own settings matter.
        # Every alert about a situation that lasts (windows, locking, fuel, tyres, services, renewals) is sent ONCE per
        # episode: `sent` holds the ones already notified and still going on (table `alert_states`).
        sent = await self._alert_keys(session, vin)

        await self._alert_geofences(session, vehicle, telemetry)                 # 1
        await self._alert_charging(session, vehicle, telemetry, closed_charge)   # 2
        await self._alert_fuel(session, vehicle, telemetry, sent)                # 3
        await self._alert_battery(session, vehicle, telemetry, sent)             # 3b
        await self._alert_maintenance(session, vehicle, telemetry, sent)         # 4
        await self._alert_renewals(session, vehicle, sent)                       # 4b
        await self._alert_month_review(session, vehicle, sent)                   # 4c
        await self._alert_windows(session, vehicle, telemetry, sent)             # 5
        # 6. (the car's own messages — alarm, 12 V battery, people inside — come from the cloud's inbox: services/car_messages.py)
        await self._alert_security(session, vehicle, telemetry, sent)            # 7
        # 8. Tyre pressure outside the range set on the vehicle
        await self._check_tyre_pressure(session, vehicle, telemetry, sent)

    @staticmethod
    def _car_left(telemetry: Dict) -> bool:
        """«The car has been left»: stopped AND switched off (high voltage at 0; without that signal, just stopped). With the car on
        (traffic light, you just arrived and are getting out) there is no alert about doors or locking."""
        return telemetry.get("state") == "parked" and telemetry.get("high_voltage_on") is not True

    async def _alert_geofences(self, session: AsyncSession, vehicle: Vehicle, telemetry: Dict) -> None:
        vin = vehicle.vin
        lat = telemetry.get("latitude")
        lon = telemetry.get("longitude")
        battery = telemetry.get("battery_level")
        odo = telemetry.get("odometer_km")
        # 1. Geofence alerts (enter / exit - configurable per user)
        if lat is not None and lon is not None:
            current_gf = await find_geofence(session, lat, lon, owner_id=vehicle.owner_id)
            current_gf_id = current_gf.id if current_gf else None

            if self._mem(vin).geofence is UNKNOWN:
                # Initialise the state without a spurious alert on the first start
                self._mem(vin).geofence = current_gf_id
            else:
                last_gf_id = self._mem(vin).geofence
                if current_gf_id != last_gf_id:
                    if last_gf_id is not None and not await self._left_geofence(session, vin, last_gf_id, telemetry, lat, lon):
                        current_gf_id = last_gf_id                # the position wandered, the car did not: it is still inside
                    else:
                        await self._geofence_transition(session, vehicle, current_gf, last_gf_id, lat, lon, battery, odo)
                        self._mem(vin).geofence = current_gf_id
            if current_gf_id is not None and odo is not None:
                self._mem(vin).geofence_odometer = odo


    async def _alert_charging(self, session: AsyncSession, vehicle: Vehicle, telemetry: Dict,
                              closed_charge: Optional[ChargingSession] = None) -> None:
        """2. Charging alerts (start / end / interruption); from the grid only, the engine charging on the road is not news.
        WHEN each one goes out depends only on the readings (`grid_charging` now against the reading before). What they add comes
        from the session the charge detector has just opened or closed in this same pass, read from memory or from EVbro's own
        database, never from the cloud: the place of a charge that starts (its zone's name, or its address) and the duration and
        the energy of one that ends. Without that session (the detector saw it differently, a restart in between) the notice
        goes out as it always did, without them."""
        vin = vehicle.vin
        battery = telemetry.get("battery_level")
        is_charging = grid_charging(telemetry)
        if self._mem(vin).charging is not None:
            was_charging = self._mem(vin).charging
            if not was_charging and is_charging:
                opened = await ChargeDetector.active_charge(session, vin)
                await NotificationService.notify_charging_started(
                    vehicle.name, battery, telemetry.get("electric_range_km"), location=opened.address if opened else None, vin=vin
                )
            elif was_charging and not is_charging:
                # If it stopped before completing (< 95%) and EVbro did not stop it itself (target reached, «Parar carga»)
                if battery is not None and battery < 95 and not ChargeManager.get_instance().holds_charge(vin):
                    # No reason: the car only says it stopped. «Suministro eléctrico cortado o manguera desconectada» was a guess
                    # stated as a fact (texts audit 4.1.6, rule 7 of AGENTS.md).
                    await NotificationService.notify_charge_interrupted(vehicle.name, battery, vin=vin)
                    end_flag = "notify_charge_interrupted"
                else:
                    duration_min, energy_kwh = self._charge_figures(closed_charge)
                    await NotificationService.notify_charging_completed(
                        vehicle.name, battery, telemetry.get("electric_range_km"), duration_min=duration_min, energy_kwh=energy_kwh,
                        vin=vin
                    )
                    end_flag = "notify_charge_completed"
                # the end notice replaces the progress bar on the phone (same tag); an account without it gets a last, silent update
                if battery is not None and self._mem(vin).charge_step is not None:
                    await NotificationService.notify_charge_progress(vin, vehicle.name, battery, done=True, only_without=end_flag)
        if is_charging:
            await self._charge_progress(session, vehicle, telemetry)
        else:
            self._mem(vin).charge_step = None
        self._mem(vin).charging = is_charging

    async def _charge_progress(self, session: AsyncSession, vehicle: Vehicle, telemetry: Dict) -> None:
        """The charge's progress notice (`NotificationService.notify_charge_progress`) each time the battery passes another step of
        `PROGRESS_STEP` points. The first reading of a charge only marks where it starts: the start notice is on the phone already."""
        battery = telemetry.get("battery_level")
        if battery is None:
            return
        mem = self._mem(vehicle.vin)
        step = int(battery // NotificationService.PROGRESS_STEP)
        if mem.charge_step is None or step <= mem.charge_step:
            mem.charge_step = step if mem.charge_step is None else mem.charge_step
            return
        mem.charge_step = step
        target = await ChargeManager.target_for(session, vehicle.vin)
        ready = await self._ready_at(session, vehicle, telemetry, battery, target)
        await NotificationService.notify_charge_progress(vehicle.vin, vehicle.name, battery, target, ready)

    @staticmethod
    async def _ready_at(session: AsyncSession, vehicle: Vehicle, telemetry: Dict, battery: float, target: int) -> Optional[str]:
        """«14:21» in the car's zone: when the charge reaches 100 % by the car's own time, or the target at the power of now (never
        later than the car's time to 100 %). None without the data."""
        to_full = telemetry.get("remaining_charge_time_min")
        to_full = to_full if to_full and to_full > 0 else None
        if target >= 100:
            minutes = to_full
        else:
            power, capacity = telemetry.get("charge_power_kw"), vehicle.battery_capacity_kwh
            minutes = max(0.0, target - battery) / 100.0 * capacity / power * 60.0 if power and power > 0.3 and capacity else None
            if minutes is not None and to_full is not None:
                minutes = min(minutes, to_full)
        if minutes is None:
            return None
        tz = await zones.of_vin(session, vehicle.vin)
        at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=minutes)
        return at.astimezone(tz).strftime("%H:%M")

    @staticmethod
    def _charge_figures(charge: Optional[ChargingSession]) -> tuple:
        """(minutes, kWh added) of a session that has just ended, each one None when it is not worth saying: no session, under a
        minute («0 min») or no energy gained (the battery level was missing, or it did not move)."""
        if charge is None or charge.end_time is None:
            return None, None
        seconds = charge.duration_seconds or 0
        return (seconds / 60.0 if seconds >= 60 else None), (charge.kwh_added or None)


    async def _alert_fuel(self, session: AsyncSession, vehicle: Vehicle, telemetry: Dict, sent: Set[str]) -> None:
        vin = vehicle.vin
        fuel = telemetry.get("fuel_level")
        fuel_range = telemetry.get("fuel_range_km")
        # 3. Low fuel / reserve alert. Not for an electric car: it has no tank, and a 0 its cloud may send is not «empty»
        if fuel is not None and vehicle.has_tank:
            threshold = vehicle.fuel_low_threshold or 15            # the car's own threshold (a car setting, not an account one)
            if fuel <= threshold:
                if await self._fresh_alerts(session, vin, sent, "fuel", ["low"]):
                    await NotificationService.notify_fuel_low(vehicle.name, fuel, fuel_range, vin=vin)
            elif fuel > threshold + FUEL_REARM_MARGIN:
                await self._fresh_alerts(session, vin, sent, "fuel", [])


    async def _alert_battery(self, session: AsyncSession, vehicle: Vehicle, telemetry: Dict, sent: Set[str]) -> None:
        """3b. Low battery: one notice per descent to the car's threshold (`low_battery_threshold`, a car setting like the fuel one).
        Never with the cable in: a car that is charging, or waiting plugged in for its schedule, is being taken care of. The
        descent ends, and the next one alerts again, when the battery is BATTERY_REARM_MARGIN points above the threshold or the
        car charges from the grid (the engine charging the battery on the road is not a charge). Kept in `alert_states` like
        the others, so a restart does not repeat it. A reading without battery level says nothing: «no data» is not «empty»;
        neither does the level of a car set as petrol or diesel only in its profile, which has no battery to charge."""
        vin = vehicle.vin
        battery = telemetry.get("battery_level")
        if battery is None or vehicle.fuel_type in ("gasoline", "diesel"):
            return
        threshold = vehicle.low_battery_threshold or 20
        first_look = f"battery:{BATTERY_SEEN_MARK}" not in sent
        if grid_charging(telemetry) or battery > threshold + BATTERY_REARM_MARGIN:
            await self._fresh_alerts(session, vin, sent, "battery", [BATTERY_SEEN_MARK])            # the descent is over
        elif battery <= threshold and not telemetry.get("cable_connected"):
            fresh = await self._fresh_alerts(session, vin, sent, "battery", [BATTERY_SEEN_MARK, "low"])
            if "low" in fresh and not first_look:
                await NotificationService.notify_low_battery(vehicle.name, battery, telemetry.get("electric_range_km"), vin=vin)
        else:
            # between the threshold and the margin, or low but plugged in: neither a new descent nor the end of this one
            await self._fresh_alerts(session, vin, sent, "battery", [BATTERY_SEEN_MARK], forget_stale=False)


    async def _alert_maintenance(self, session: AsyncSession, vehicle: Vehicle, telemetry: Dict, sent: Set[str]) -> None:
        vin = vehicle.vin
        odo = telemetry.get("odometer_km")
        # 4. Maintenance alerts (the brand's official plan or custom tasks, depending on the car's mode).
        #    Checked every 200 km or every 6 h (month-based deadlines expire without the car moving). Each alert is sent once
        #    when it comes close and once when it is due (the status is part of its key).
        if odo is not None:
            now = utcnow()
            last_km = self._mem(vin).maint_check_km
            last_at = self._mem(vin).maint_check_at
            if abs(odo - last_km) >= 200 or not last_at or (now - last_at).total_seconds() >= 6 * 3600:
                self._mem(vin).maint_check_km = odo
                self._mem(vin).maint_check_at = now
                # An installation may have switched maintenance off for the car's account: then nothing is looked at, and the
                # alerts already told are kept as they were (they pick up where they left if the area comes back)
                if await entitlements.vin_allowed(vin, "maintenance"):
                    try:
                        from app.services.maintenance_alerts import collect_alerts
                        async with async_session_factory() as m_session:
                            pending = await collect_alerts(m_session, vin, odo, now)
                        fresh = await self._fresh_alerts(session, vin, sent, "maintenance", [a["key"] for a in pending])
                        for alert in pending:
                            if alert["key"] not in fresh:
                                continue
                            await NotificationService.notify_maintenance_alert(
                                vehicle.name, alert["label"], alert["remaining_km"], alert["is_overdue"],
                                alert["items"], alert["labor_hours"], remaining_days=alert["remaining_days"], vin=vin,
                            )
                    except Exception as ex:  # noqa: BLE001 — logged; the rest goes on
                        _LOGGER.warning(f"Failure while checking maintenance alerts: {type(ex).__name__}: {ex}")
                    # EVbro's own recommendations (brakes, old petrol, tyres, 12 V battery, wipers: services/maintenance_advice.py):
                    # one notice when one comes due, and a single notice for all when several do at once. The first look at a car is
                    # silent (SEEN_MARK): what was already due that day is listed in Mantenimiento, only what comes due later notifies
                    try:
                        from app.services import maintenance_advice
                        async with async_session_factory() as a_session:
                            due = await maintenance_advice.due_alerts(a_session, vin, now, odo)
                        first_look = f"advice:{maintenance_advice.SEEN_MARK}" not in sent
                        names = [maintenance_advice.SEEN_MARK] + [a["alert"] for a in due]
                        fresh = set(await self._fresh_alerts(session, vin, sent, "advice", names))
                        new = [] if first_look else [a for a in due if a["alert"] in fresh]
                        if new:
                            await NotificationService.notify_maintenance_advice(vehicle.name, maintenance_advice.notice(new), len(new), vin=vin)
                    except Exception as ex:  # noqa: BLE001 — logged; the rest goes on
                        _LOGGER.warning(f"Failure while checking maintenance recommendations: {type(ex).__name__}: {ex}")


    async def _alert_renewals(self, session: AsyncSession, vehicle: Vehicle, sent: Set[str]) -> None:
        vin = vehicle.vin
        # 4b. Dated renewals (insurance, taxes…): checked every 6 h; one alert 30 days before, one in the last week and one once
        #     overdue (the band is part of its key)
        now = utcnow()
        last_r = self._mem(vin).renewal_check_at
        if not last_r or (now - last_r).total_seconds() >= 6 * 3600:
            self._mem(vin).renewal_check_at = now
            try:
                from app.services.renewal_alerts import collect_renewals
                async with async_session_factory() as r_session:
                    # the ones that come from an expense belong to the costs area, which an installation may switch off
                    due = await collect_renewals(r_session, vin, now, expenses=await entitlements.vin_allowed(vin, "costs"))
                fresh = await self._fresh_alerts(session, vin, sent, "renewal", [a["key"] for a in due])
                for alert in due:
                    if alert["key"] in fresh:
                        await NotificationService.notify_renewal(vehicle.name, alert["label"], alert["remaining_days"], vin=vin)
            except Exception as ex:  # noqa: BLE001 — logged; the rest goes on
                _LOGGER.warning(f"Failure while checking renewals: {type(ex).__name__}: {ex}")


    async def _alert_month_review(self, session: AsyncSession, vehicle: Vehicle, sent: Set[str]) -> None:
        """4c. «Tu mes» (services/month_review.py): in the first MONTH_NOTICE_DAYS days of a month, in the owner's zone, one notice
        that the month before is ready, when the car drove in it. Looked at with the renewals' rhythm (every 6 h)."""
        vin = vehicle.vin
        now = utcnow()
        last = self._mem(vin).month_check_at
        if last and (now - last).total_seconds() < 6 * 3600:
            return
        self._mem(vin).month_check_at = now
        try:
            from app.services import month_review
            async with async_session_factory() as m_session:
                tz = await zones.of_vin(m_session, vin)
                today = now.replace(tzinfo=datetime.timezone.utc).astimezone(tz)
                if today.day > MONTH_NOTICE_DAYS:
                    return
                year, month = month_review.previous(today.year, today.month)
                review = await month_review.review(m_session, vin, year, month)
            if review["km"] < 1:
                return
            if await self._fresh_alerts(session, vin, sent, "month", [f"{year}-{month:02d}"]):
                await NotificationService.notify_month_review(vehicle.name, review["km"], vin=vin)
        except Exception as ex:  # noqa: BLE001 — logged; the rest goes on
            _LOGGER.warning(f"Failure while checking the month's summary: {type(ex).__name__}: {ex}")

    async def _alert_windows(self, session: AsyncSession, vehicle: Vehicle, telemetry: Dict, sent: Set[str]) -> None:
        vin = vehicle.vin
        left_car = self._car_left(telemetry)
        # 5. Windows / sunroof left open when parking (the situation must last SECURITY_CONFIRM_SECONDS). One alert per episode:
        #    it ends when they are closed or the car drives off. Up to 18-11-2026 it repeated every 30 minutes for as long as the
        #    car reported it (15 alerts in one night for a front window the car read as ajar).
        driving = telemetry.get("state") == "driving"
        opened = open_windows(telemetry)
        # Off as well as locked: the car locks itself on the road, and a window lowered while driving is no forgotten window
        # (every alert up to 05-11-2026 came with the car moving). The car may also raise them when locked: hence the wait.
        is_parked = telemetry.get("high_voltage_on") is not True and (left_car or telemetry.get("is_locked") is True)
        windows_confirmed = self._confirmed(vin, "windows", is_parked and bool(opened), utcnow())
        if not opened or driving:
            await self._fresh_alerts(session, vin, sent, "windows", [])
        elif windows_confirmed and await self._fresh_alerts(session, vin, sent, "windows", list(opened)):
            desc = [WINDOW_TEXT[key][position] for key, position in opened.items()]
            await NotificationService.notify_windows_open_alert(vehicle.name, desc, vin=vin)


    async def _alert_security(self, session: AsyncSession, vehicle: Vehicle, telemetry: Dict, sent: Set[str]) -> None:
        vin = vehicle.vin
        left_car = self._car_left(telemetry)
        driving = telemetry.get("state") == "driving"
        # 7. Security alerts when parked (doors open or not locked). They used to fire on the first «parked» reading
        #    (you arrive, open the door and get out: false alarm); now the car must be off and the situation must last
        #    SECURITY_CONFIRM_SECONDS. One alert per episode: it ends when the car is locked and closed, or drives off.
        issues: Dict[str, List[Any]] = {}                 # kind of problem → the lines of the notice (one per door)
        if left_car:
            if telemetry.get("is_locked") is False:
                issues["unlocked"] = [M("Coche sin cerrar.")]
            open_doors = [k for k, v in (telemetry.get("doors") or {}).items() if v]
            if open_doors:
                issues["doors"] = [DOOR_OPEN.get(k) or M("Puerta abierta: {p0}", p0=k) for k in open_doors]
        security_confirmed = self._confirmed(vin, "security", bool(issues), utcnow())
        if driving or (left_car and not issues):
            await self._fresh_alerts(session, vin, sent, "security", [])
        elif security_confirmed and await self._fresh_alerts(session, vin, sent, "security", list(issues)):
            await NotificationService.notify_security_alert(vehicle.name, [line for lines in issues.values() for line in lines], vin=vin)


    @staticmethod
    def tyre_pressure_deviations(vehicle: Vehicle, telemetry: Dict) -> Dict[str, Message]:
        """Tyres whose pressure, taken to 20 °C with the tyre's own temperature, differs from the vehicle's reference (a cold
        pressure, front/rear) by more than the configured %: {"fr:low": "Delantero derecho: 2.30 bar a 45 °C (…)"}. Calculations
        audit A12: a warm tyre 0.46 bar short read only −8 % and did not alert; a cold morning sat on the limit."""
        ref = {"fl": vehicle.tyre_front_pressure_bar, "fr": vehicle.tyre_front_pressure_bar,
               "rl": vehicle.tyre_rear_pressure_bar, "rr": vehicle.tyre_rear_pressure_bar}
        # Messages, not f-strings: the tyre names stayed in Spanish and the decimals had a point in every language (texts audit,
        # notifications row 7)
        names = {"fl": M("Delantero izquierdo"), "fr": M("Delantero derecho"), "rl": M("Trasero izquierdo"), "rr": M("Trasero derecho")}
        tol = vehicle.tyre_pressure_tolerance_pct or 10.0
        out: Dict[str, Message] = {}
        temps = telemetry.get("tyre_temps") or {}
        for key, pressure in (telemetry.get("tyre_pressures") or {}).items():
            target = ref.get(key)
            if not target or not pressure or pressure <= 0:
                continue
            temp = temps.get(key)
            cold = pressure_at_20c(pressure, temp)
            dev = (cold - target) / target * 100.0
            if abs(dev) > tol:
                read = (M("{p0} bar a {p1} °C, {p2} en frío", p0=Num(pressure, 2), p1=round(temp), p2=Num(cold, 2)) if cold != pressure
                        else M("{p0} bar", p0=Num(pressure, 2)))
                out[f"{key}:{'low' if dev < 0 else 'high'}"] = M("{p0}: {p1} ({p2} % sobre los {p3} bar de referencia)",
                                                                 p0=names.get(key, key), p1=read, p2=f"{dev:+.0f}", p3=Num(target, 2))
        return out

    @staticmethod
    def tyres_clearly_in_range(vehicle: Vehicle, telemetry: Dict) -> bool:
        """Every tyre with a reading and a reference is inside the range by TYRE_CLEAR_MARGIN_PCT: what ends an alert episode
        (`_check_tyre_pressure`). With 10 % of tolerance an alert comes beyond ±10 % and the episode ends within ±8 %."""
        ref = {"fl": vehicle.tyre_front_pressure_bar, "fr": vehicle.tyre_front_pressure_bar,
               "rl": vehicle.tyre_rear_pressure_bar, "rr": vehicle.tyre_rear_pressure_bar}
        tol = vehicle.tyre_pressure_tolerance_pct or 10.0
        limit = tol - min(TYRE_CLEAR_MARGIN_PCT, tol / 2.0)
        temps = telemetry.get("tyre_temps") or {}
        seen = False
        for key, pressure in (telemetry.get("tyre_pressures") or {}).items():
            target = ref.get(key)
            if not target or not pressure or pressure <= 0:
                continue
            seen = True
            if abs((pressure_at_20c(pressure, temps.get(key)) - target) / target * 100.0) > limit:
                return False
        return seen

    @classmethod
    def tyre_pressure_issues(cls, vehicle: Vehicle, telemetry: Dict) -> list:
        """The texts of `tyre_pressure_deviations`."""
        return list(cls.tyre_pressure_deviations(vehicle, telemetry).values())

    async def _restore_last_geofences(self, session: AsyncSession, vins) -> None:
        """At start-up: the geofence each car was last seen in, from its newest stored event (operations audit A3). Without it the
        first reading after a restart only took note of where the car was: a parked car whose position wandered just outside
        its geofence at that moment was taken as outside, and the next reading inside sent a false «enter». A car with no
        event keeps that first-reading behaviour. The odometer seen inside is not restored: the event's is the one of the
        entry, and a car that moved inside a large geofence would look as if it had left."""
        for vin in vins:
            if self._mem(vin).geofence is not UNKNOWN:
                continue
            last = (await session.execute(
                select(GeofenceEvent.kind, GeofenceEvent.geofence_id).where(GeofenceEvent.vin == vin)
                .order_by(GeofenceEvent.timestamp.desc(), GeofenceEvent.id.desc()).limit(1))).first()
            if last is not None:
                # an exit, or an entry into a geofence deleted since (`geofence_id` NULL): outside
                self._mem(vin).geofence = last.geofence_id if last.kind == "enter" else None

    async def _left_geofence(self, session, vin: str, last_gf_id: int, telemetry: Dict, lat: float, lon: float) -> bool:
        """Whether a reading outside the geofence the car was in is a real exit. Needs a sign that the car moved: it is on the
        road, its odometer went up since it was last seen inside, or the position is well beyond the edge. Never while plugged
        in (it cannot be driving), unless the odometer went up: the cloud can keep the cable «connected» on the road
        (18-11-2026)."""
        odo, odo_inside = telemetry.get("odometer_km"), self._mem(vin).geofence_odometer
        if odo is not None and odo_inside is not None and odo > odo_inside:
            return True
        if telemetry.get("cable_connected"):
            return False
        if (telemetry.get("speed_kmh") or 0.0) > 2.0 or telemetry.get("state") == "driving":
            return True
        prev_gf = await session.get(Geofence, last_gf_id)
        if prev_gf is None:
            return True
        return haversine_distance_meters(lat, lon, prev_gf.latitude, prev_gf.longitude) > prev_gf.radius_meters + GEOFENCE_EXIT_MARGIN_METERS

    @staticmethod
    async def _transition_time(session, vin: str, kind: str, geofence_id: int, now: datetime.datetime) -> datetime.datetime:
        """When the car left or entered a geofence (calculations audit A24): the start of the trip that left it, or the end of the
        trip that ended in it, when there is one from the last GEOFENCE_TRIP_WINDOW; otherwise the time of this reading. The reading
        that shows the change can come long after it (a parked car is read hourly): «left Casa at 09:00» when it left at 08:10."""
        if kind == "exit":
            when = Drive.start_time
            query = select(Drive.start_time).where(Drive.vin == vin, Drive.start_geofence_id == geofence_id)
        else:
            when = Drive.end_time
            query = select(Drive.end_time).where(Drive.vin == vin, Drive.end_geofence_id == geofence_id, Drive.end_time.is_not(None))
        found = (await session.execute(query.where(when > now - GEOFENCE_TRIP_WINDOW, when <= now).order_by(when.desc()).limit(1))).scalar()
        return found or now

    async def _geofence_transition(self, session, vehicle: Vehicle, current_gf, last_gf_id, lat, lon, battery, odo) -> None:
        """The car changed geofence: record the exit and/or entry (always) and notify (per geofence switch)."""
        now = utcnow()
        vin = vehicle.vin
        if last_gf_id is not None:
            # It just left the previous geofence (also when it went straight into another one)
            prev_gf = await session.get(Geofence, last_gf_id)
            if prev_gf is not None:
                session.add(GeofenceEvent(vin=vin, geofence_id=prev_gf.id, geofence_name=prev_gf.name, kind="exit",
                                          timestamp=await self._transition_time(session, vin, "exit", prev_gf.id, now),
                                          latitude=lat, longitude=lon, battery_pct=battery, odometer_km=odo))
                if prev_gf.notify_exit is not False:
                    await NotificationService.notify_geofence_exit(vehicle.name, prev_gf.name, battery, odo, vin=vin)
        if current_gf is not None:
            session.add(GeofenceEvent(vin=vin, geofence_id=current_gf.id, geofence_name=current_gf.name, kind="enter",
                                      timestamp=await self._transition_time(session, vin, "enter", current_gf.id, now),
                                      latitude=lat, longitude=lon, battery_pct=battery, odometer_km=odo))
            # Each geofence says whether it wants the alert (the account's own switches filter again when sending)
            if current_gf.notify_enter is not False:
                await NotificationService.notify_geofence_enter(vehicle.name, current_gf.name, battery, odo, vin=vin)
        await session.commit()

    async def _check_tyre_pressure(self, session: AsyncSession, vehicle: Vehicle, telemetry: Dict, sent: Optional[Set[str]] = None) -> None:
        """Alerts when a tyre stays out of the configured range TYRE_CONFIRM_SECONDS, or below it TYRE_LOW_CONFIRM_SECONDS. One alert
        per tyre and episode: the episode ends when every pressure has been back in range, with TYRE_CLEAR_MARGIN_PCT to spare,
        for TYRE_CONFIRM_SECONDS (a pressure that sways around the limit does not alert again and again)."""
        vin = vehicle.vin
        if sent is None:
            sent = await self._alert_keys(session, vin)
        deviations = self.tyre_pressure_deviations(vehicle, telemetry)
        low = any(key.endswith(":low") for key in deviations)
        has_data = any(p and p > 0 for p in (telemetry.get("tyre_pressures") or {}).values())
        episode = any(k.startswith("tyres:") for k in sent)
        now = utcnow()
        low_confirmed = self._confirmed(vin, "tyres_low", low, now, TYRE_LOW_CONFIRM_SECONDS)
        out_confirmed = self._confirmed(vin, "tyres", bool(deviations), now, TYRE_CONFIRM_SECONDS)
        clear = episode and has_data and not deviations and self.tyres_clearly_in_range(vehicle, telemetry)
        if self._confirmed(vin, "tyres_ok", clear, now, TYRE_CONFIRM_SECONDS):
            await self._fresh_alerts(session, vin, sent, "tyres", [])
        elif (out_confirmed or low_confirmed) and await self._fresh_alerts(session, vin, sent, "tyres", list(deviations), forget_stale=False):
            await NotificationService.notify_tyre_pressure(vehicle.name, list(deviations.values()), vin=vin)

    @staticmethod
    async def _alert_keys(session: AsyncSession, vin: str) -> Set[str]:
        """The alerts already sent for this car whose situation is still going on, the ones this session has recorded and not
        written yet included: the session does not autoflush, so two readings handled in one transaction would record the same
        alert twice (the poller commits each reading; the low battery mark of the first look made it show in tests)."""
        written = set((await session.execute(select(AlertState.key).where(AlertState.vin == vin))).scalars().all())
        return written | {row.key for row in session.new if isinstance(row, AlertState) and row.vin == vin}

    @staticmethod
    async def _fresh_alerts(session: AsyncSession, vin: str, sent: Set[str], group: str, active: Iterable[str],
                            forget_stale: bool = True) -> List[str]:
        """Which of the `active` situations of `group` have not been notified yet. They are recorded as notified (in `sent` and in
        the table, with the caller's transaction) and, unless `forget_stale` is off, the recorded ones that are no longer active
        are forgotten, so they alert again the next time they happen. An empty `active` closes the whole group."""
        prefix = f"{group}:"
        names = list(dict.fromkeys(str(name)[:120] for name in active))
        wanted = {prefix + name for name in names}
        stale = {key for key in sent if key.startswith(prefix)} - wanted if forget_stale else set()
        if stale:
            await session.execute(delete(AlertState).where(AlertState.vin == vin, AlertState.key.in_(stale)))
            for row in [r for r in session.new if isinstance(r, AlertState) and r.vin == vin and r.key in stale]:
                session.expunge(row)                       # recorded in this same transaction and not written yet
            sent -= stale
        fresh = [name for name in names if prefix + name not in sent]
        for name in fresh:
            session.add(AlertState(vin=vin, key=prefix + name, sent_at=utcnow()))
            sent.add(prefix + name)
        return fresh

    def _confirmed(self, vin: str, key: str, active: bool, now: datetime.datetime, confirm_s: int = SECURITY_CONFIRM_SECONDS) -> bool:
        """True when `active` has held for SECURITY_CONFIRM_SECONDS in a row. On the first sighting a read is scheduled for when the
        delay expires (with the car parked the poll is every 60 min, so otherwise the alert would arrive late)."""
        pending = self._mem(vin).pending_since
        if not active:
            pending.pop(key, None)
            return False
        since = pending.get(key)
        if since is None:
            pending[key] = now
            try:
                asyncio.get_running_loop().call_later(confirm_s + 5, lambda: self.request_poll(vin, force=True))
            except RuntimeError:
                pass                       # no event loop (synchronous tests)
            return False
        return (now - since).total_seconds() >= confirm_s
