"""Charge control using ONLY the car's charging schedule.

**Why.** This car does not accept starting or stopping a charge (`chargeStartStopControl` → A00084). The only thing
the Ebro cloud lets us touch is the schedule (`chargeAppointControl`). Everything the interface offers is
built on top of that:

  * **Stop charging** → a schedule whose window has already ended (now−90 min, 60 min long). Being
    outside the window, the car does not charge. That window opens again the next day at the same time:
    the manager moves it on its own before it arrives (`hold_needs_refresh`), transparently.
  * **Start charging** → removes the pause and gives the car back what it had: its schedule (the one stored in
    EVbro or, if «Stop» replaced it, the one the car had set) or, if there was none, turns the main switch
    off and the car charges right away.
  * **Schedule** → a start/end (or start/duration) window written to the car.
  * **Battery target** (< 100 %) → when it is reached while charging, it switches to «paused at target». It releases
    itself when the car is plugged in and the battery drops `HYSTERESIS` points below the target, and when the
    target is raised to 100 %. At 100 % the manager does nothing.
  * **Battery by a time** («batería a una hora», `services/charge_ready.py`) → a schedule worked out to be done by the chosen time
    with the chosen battery (it stays open an hour longer, in case it runs late); it is worked out again each time the car is
    plugged in. Its battery and the target are one figure since 10-12-2026: changing either changes the other (and, while it is
    active, sends the new window).

**Safe by design.** With the defaults (target 100 %, no pause and no schedule) the manager is
inert: it only acts when the user asks or sets a target < 100 %. AUTOMATIC changes are spaced
`MIN_AUTO_GAP_MIN` minutes apart, also after a failure, so as not to hammer the Chery cloud with retries
(user commands do not count: after scheduling, a reached target is handled on the next reading).

**Verification.** The cloud accepts the command (`A00079`) before the car runs it. After `VERIFY_DELAY_S` the
real schedule is read and, if it does not match what was expected, it is resent ONCE (no further verification is chained).

**Known limits.** If the schedule is changed from the official app, the manager does not notice until it
reads it (`GET .../charge/plan?live=1`). A new plan may take a few seconds to show up in the car.
"""
from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import logging
import time
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import select

from app import entitlements
from app.config import get_timezone
from app.core import commands
from app.db.models import AppSetting, ChargePlan, Vehicle
from app.db.session import async_session_factory
from app.services import charge_ready, cloud_usage, vehicle_runtime, zones
from app.services.charge_detector import grid_charging
from app.services.cloud_pool import CLOUD_EXECUTOR
from app.services.command_actor import spawn
from app.services.notification_service import NotificationService
from app.vehicle import charging
from app.vehicle.constants import (
    CHARGE_STOP_DURATION_MIN,
    DEFAULT_CHARGE_DURATION_MIN,
    DEFAULT_CHARGE_START_MIN,
    MINUTES_PER_DAY,
)

_LOGGER = logging.getLogger("app.services.charge_manager")

HYSTERESIS = 5            # points below the target before charging is allowed again
MIN_AUTO_GAP_MIN = 10     # minimum gap between the manager's automatic actions
# Reads at these seconds after the user's schedule opens: the read the car's own wake-up brings comes too early (27-11-2026:
# 02:00:05, the car not yet charging and even reporting the cable out), and the next idle read came 30 min later. Two reads of the
# cloud per scheduled charge (they do not wake the car); the owner's idea, 27-11-2026.
SCHEDULE_OPEN_READS_S = (60, 180)
SCHEDULE_OPEN_READS_WINDOW_S = 600
TICK_EVERY_S = 300        # how often to check that the pause window is still «closed»
TARGET_CHOICES = tuple(range(50, 101, 5))     # in steps of 5; the target is NOT sent to the car: EVbro watches it
VERIFY_DELAY_S = 20        # wait before checking that the car applied the command
VERIFY_RECHECK_S = 30      # if it does not show yet, wait this much more before resending: the car may still be running it
PENDING_WINDOW_S = 90      # during this time a reading that does not match counts as «being applied»
# How long one reading of the car's real schedule serves every page that asks for it (`state(live=True)`): each reading is a
# question to the Ebro cloud, any account that sees the car can ask, and nothing held it back (security audit of 27-11-2026, E7;
# the alarm reading has had the same since before). An order that changes the plan drops it. While an order is still being
# applied, or the car could not be read, the reading is kept much less: the page asks again every few seconds to see it arrive.
CAR_SCHEDULE_CACHE_S = 30
CAR_SCHEDULE_UNSETTLED_CACHE_S = 6
# A check still pending when the server stopped is done after the start if its order is this recent (operations audit A7); the
# cars it concerns are kept under this key of `app_settings` between the stop and the start
PENDING_VERIFY_KEY = "charge_manager.pending_verify"
PENDING_VERIFY_MAX_AGE_S = 15 * 60
RESTARTING_TEXT = "EVbro se está actualizando, inténtalo en un momento."

MODE_FREE, MODE_SCHEDULED, MODE_HOLD = "free", "scheduled", "hold"
HOLD_USER, HOLD_TARGET = "user", "target"


# Reasons of a refused order that are the account's matter (an expired Ebro session, no stored PIN): the manager is told in the
# web; they are not faults of the code and stay out of the project's reports
ACCOUNT_REASONS = ("reauth", "pin", "restarting")       # restarting: the server was stopping (operations audit A7)


class ChargeError(Exception):
    """The change could not be applied. `reason` is stable (the web acts on it); `status` is the HTTP status."""

    def __init__(self, reason: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.reason, self.message, self.status = reason, message, status


@dataclasses.dataclass
class PlanState:
    target_pct: int = 100
    mode: str = MODE_FREE
    hold_reason: Optional[str] = None
    hold_start_utc: Optional[int] = None
    sched_enabled: bool = False
    sched_start_min: Optional[int] = None
    sched_duration_min: Optional[int] = None


def decide(state: PlanState, *, soc: Optional[float], plugged: bool, charging_now: bool,
           now: Optional[datetime.datetime] = None) -> Optional[str]:
    """What to do now: `release`, `refresh_hold`, `hold_target` or `None`. Pure function.

    `soc` ≤ 0 or `None` = the car has not reported (with high voltage off it sends 0): it never counts as
    «target reached» nor as «battery low»."""
    soc = soc if soc is not None and soc > 0 else None

    if state.mode == MODE_HOLD and state.hold_reason == HOLD_TARGET:
        if state.target_pct >= 100:
            return "release"                                   # the limit was removed
        if plugged and soc is not None and soc <= state.target_pct - HYSTERESIS:
            return "release"                                   # there is room: charging is allowed again
    if state.mode == MODE_HOLD and charging.hold_needs_refresh(state.hold_start_utc, now):
        return "refresh_hold"                                  # so the pause window does not reopen by itself
    if (state.mode in (MODE_FREE, MODE_SCHEDULED) and state.target_pct < 100
            and charging_now and soc is not None and soc >= state.target_pct):
        return "hold_target"
    return None


def _hhmm(minutes: Optional[int]) -> Optional[str]:
    return None if minutes is None else f"{minutes // 60:02d}:{minutes % 60:02d}"


def status_code(state: PlanState, charging_now: bool) -> str:
    """Stable label for the interface."""
    if state.mode == MODE_HOLD:
        return "hold_target" if state.hold_reason == HOLD_TARGET else "hold_user"
    if state.mode == MODE_SCHEDULED:
        return "charging_scheduled" if charging_now else "scheduled"
    return "charging" if charging_now else "free"


def _server_stopping() -> bool:
    from app.services.poller import VehiclePoller
    return VehiclePoller.stopping


class ChargeManager:
    _instance: Optional["ChargeManager"] = None

    @classmethod
    def get_instance(cls) -> "ChargeManager":
        if cls._instance is None:
            cls._instance = ChargeManager()
        return cls._instance

    def __init__(self, sender: Optional[Callable[..., Awaitable[dict]]] = None,
                 clock: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(datetime.timezone.utc),
                 reader: Optional[Callable[[str], Awaitable[Optional[dict]]]] = None,
                 verify_delay_s: Optional[float] = VERIFY_DELAY_S) -> None:
        self._sender = sender or self._send_via_poller
        self._reader = reader or self._read_car_schedule
        self._verify_delay = verify_delay_s          # None = do not verify (tests)
        self._tasks: set[asyncio.Task] = set()
        self._clock = clock
        self._last_tick = 0.0
        # What the manager remembers about each car (its lock, its orders and checks, its hold and schedule, the last automatic
        # action…) is the car's `plan` section of services/vehicle_runtime.py (structure audit A2, step 3)

    @classmethod
    def reset_state(cls) -> None:
        """Forgets everything the manager keeps, as a restart of the process does: the next `get_instance` builds a new one (the
        tests start each one from here; structure audit A2). What it remembers about each car goes with the car's memory
        (services/vehicle_runtime.py)."""
        cls._instance = None

    # ───────────────────────── infrastructure ─────────────────────────
    @staticmethod
    def _mem(vin: str) -> vehicle_runtime.PlanState:
        """What the manager remembers about the car: its section of the car's memory (services/vehicle_runtime.py)."""
        return vehicle_runtime.of(vin).plan

    def _lock(self, vin: str) -> asyncio.Lock:
        mem = self._mem(vin)
        if mem.lock is None:
            mem.lock = asyncio.Lock()
        return mem.lock

    @staticmethod
    async def _send_via_poller(vin: str, key: str, params: dict, origin: str) -> dict:
        from app.services.poller import VehiclePoller
        return await VehiclePoller.get_instance().execute_internal(vin, key, params, origin)

    async def warm_up(self) -> None:
        """At start-up: which vehicles are paused at the target (to poll them more closely), and the checks the last stop left
        pending (`shutdown`)."""
        now = self._clock()
        async with async_session_factory() as s:
            zone_of = await zones.by_vin(s)
            for row in (await s.execute(select(ChargePlan))).scalars():
                self._remember_hold(row, zone_of.get(row.vin))
                # The spacing between automatic actions survives a restart (operations audit A3): a server restarting in a loop
                # used to send the same change to the car on every start. The last order sent is taken as the last automatic
                # one, so for MIN_AUTO_GAP_MIN after a restart a user's own order spaces the automatic ones too.
                if row.last_action_at is not None and self._mem(row.vin).last_auto is None:
                    sent = row.last_action_at.replace(tzinfo=datetime.timezone.utc)
                    if now - sent < datetime.timedelta(minutes=MIN_AUTO_GAP_MIN):
                        self._mem(row.vin).last_auto = sent
            pending = await s.get(AppSetting, PENDING_VERIFY_KEY)
            noted = {}
            if pending is not None:
                try:
                    noted = {vin: datetime.datetime.fromisoformat(at) for vin, at in json.loads(pending.value or "{}").items()}
                except (TypeError, ValueError, AttributeError):
                    _LOGGER.warning("Charge manager: the checks left pending by the last stop could not be read")
                await s.delete(pending)
                await s.commit()
        for vin, at in noted.items():
            if at.tzinfo is None:
                at = at.replace(tzinfo=datetime.timezone.utc)
            if (now - at).total_seconds() <= PENDING_VERIFY_MAX_AGE_S:
                _LOGGER.info("Charge manager (%s): checking the order the last stop left unchecked", vin[-6:])
                self._schedule_verify(vin, at)

    def _schedule_verify(self, vin: str, sent_at: datetime.datetime) -> None:
        """Checks after VERIFY_DELAY_S that the car shows what the latest order asked for (`_verify_later`)."""
        self._mem(vin).orders = order = self._mem(vin).orders + 1
        if self._verify_delay is None:
            return
        self._mem(vin).verifying = (order, sent_at)
        task = spawn(self._verify_later(vin, order))      # an automatic resend is EVbro's, not the account's that asked (S5)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def shutdown(self) -> None:
        """The server is stopping: the pending checks are cancelled (they wait up to 50 s, more than a stop allows) and the cars
        they concern noted, so `warm_up` does them after the start (operations audit A7). Before, they were lost silently."""
        pending = {vin: car.plan.verifying[1].isoformat() for vin, car in vehicle_runtime.items() if car.plan.verifying is not None}
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for _vin, car in vehicle_runtime.items():
            car.plan.verifying = None
        if not pending:
            return
        async with async_session_factory() as s:
            row = await s.get(AppSetting, PENDING_VERIFY_KEY)
            if row is None:
                s.add(AppSetting(key=PENDING_VERIFY_KEY, value=json.dumps(pending)))
            else:
                row.value = json.dumps(pending)
            await s.commit()
        _LOGGER.info("Charge manager: %d check(s) left for after the start", len(pending))

    def _remember_hold(self, row: ChargePlan, tz: Any = None) -> None:
        """What the poll loop asks about a car without reading the database. `tz` is the zone of the car's owner, which the
        schedule's minute is in; without it the one already remembered stays (the server's, if none was)."""
        mem = self._mem(row.vin)
        mem.hold = (row.hold_reason or HOLD_USER) if row.mode == MODE_HOLD else None
        mem.opening = row.sched_start_min if row.mode == MODE_SCHEDULED and row.sched_enabled else None
        if tz is not None:
            mem.zone = tz

    def schedule_read_due(self, vin: str, last_poll: Optional[datetime.datetime], now: datetime.datetime) -> bool:
        """Is one of the reads after the opening of the car's schedule due? `last_poll` and `now` are naive UTC."""
        start = vehicle_runtime.peek(vin).plan.opening
        if start is None:
            return False
        tz = vehicle_runtime.peek(vin).plan.zone or get_timezone()
        local_now = now.replace(tzinfo=datetime.timezone.utc).astimezone(tz)
        midnight = datetime.datetime.combine(local_now.date(), datetime.time(), tzinfo=tz)
        opened = midnight + datetime.timedelta(minutes=start)
        if opened > local_now:
            opened -= datetime.timedelta(days=1)
        opened_utc = opened.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        if now >= opened_utc + datetime.timedelta(seconds=SCHEDULE_OPEN_READS_WINDOW_S):
            return False
        return any(opened_utc + datetime.timedelta(seconds=s) <= now and (last_poll is None or last_poll < opened_utc + datetime.timedelta(seconds=s))
                   for s in SCHEDULE_OPEN_READS_S)

    def wants_fast_poll(self, vin: str) -> bool:
        """Paused at the target we must learn early that the car is plugged in (the parked poll runs every hour)."""
        return vehicle_runtime.peek(vin).plan.hold == HOLD_TARGET

    def holds_charge(self, vin: str) -> bool:
        """EVbro itself stopped this car's charge (target reached or «Parar carga»): the stop is no interruption."""
        return vehicle_runtime.peek(vin).plan.hold is not None

    @staticmethod
    async def _row(session, vin: str) -> ChargePlan:
        row = await session.get(ChargePlan, vin)
        if row is None:
            row = ChargePlan(vin=vin, target_pct=100, mode=MODE_FREE, sched_enabled=False)
            session.add(row)
        return row

    @staticmethod
    def _to_state(row: ChargePlan) -> PlanState:
        return PlanState(ChargeManager._effective_target(row), row.mode or MODE_FREE, row.hold_reason, row.hold_start_utc,
                         bool(row.sched_enabled), row.sched_start_min, row.sched_duration_min)

    @staticmethod
    def _ready_active(row: Optional[ChargePlan]) -> bool:
        """Is the schedule a «batería a una hora» one?"""
        return bool(row is not None and row.sched_enabled and row.ready_by_min is not None and row.ready_pct)

    @classmethod
    async def target_for(cls, session, vin: str) -> int:
        """The battery this car's charge pauses at (the target, or the battery chosen for a time when lower); 100 without one."""
        row = await session.get(ChargePlan, vin)
        return cls._effective_target(row) if row is not None else 100

    @staticmethod
    def _effective_target(row: ChargePlan) -> int:
        """The battery the charge pauses at: the target, or the battery chosen for a time when that is lower."""
        target = row.target_pct or 100
        return min(target, row.ready_pct) if ChargeManager._ready_active(row) else target

    @staticmethod
    def _latest(vin: str) -> dict:
        from app.services.poller import VehiclePoller
        return VehiclePoller.get_instance().get_latest(vin) or {}

    async def _current_soc(self, session, vin: str) -> Optional[float]:
        """The battery now: the last reading, or the one stored on the car while there is none in memory (just after a restart the
        reading comes back with the next poll). None when unknown (0 = high voltage off, not an empty battery)."""
        soc = self._latest(vin).get("battery_level")
        if soc is None:
            soc = (await session.execute(select(Vehicle.battery_level).where(Vehicle.vin == vin))).scalar_one_or_none()
        return soc if soc is not None and soc > 0 else None

    async def _refit_ready(self, session, row: ChargePlan, soc: Optional[float], *, min_diff: int = 0) -> bool:
        """Works the window of «batería a una hora» out again with the battery `soc` has. Returns True when it changed by
        `min_diff` minutes or more (and then stores it); an unknown battery (None or 0, high voltage off) changes nothing. With
        the power automatic, the slowest of the car's last charges where it is now; the last one found when none is."""
        if not self._ready_active(row) or soc is None or soc <= 0:
            return False
        if row.ready_power_auto:
            hint = await charge_ready.power_hint(session, row.vin)
            if hint is not None and charge_ready.valid_power(hint["power_kw"]):
                row.ready_power_kw = hint["power_kw"]
        if not charge_ready.valid_power(row.ready_power_kw):
            return False
        needed = min(charge_ready.MAX_DURATION_MIN, charge_ready.needed_minutes(
            soc, row.ready_pct, await charge_ready.kwh_per_point(session, row.vin), row.ready_power_kw))
        duration = charge_ready.window_minutes(needed)
        start = charge_ready.window_start(row.ready_by_min, needed)
        moved = None if row.sched_start_min is None else abs(start - row.sched_start_min) % MINUTES_PER_DAY
        if (row.sched_duration_min is not None and abs(duration - row.sched_duration_min) < max(min_diff, 1)
                and moved is not None and min(moved, MINUTES_PER_DAY - moved) < max(min_diff, 1)):
            return False
        row.sched_start_min, row.sched_duration_min = start, duration
        return True

    # ───────────────────────── applying a plan to the car ─────────────────────────
    async def _apply(self, session, row: ChargePlan, kind: str, origin: str, reason: Optional[str] = None,
                     verify: bool = True) -> None:
        """Sends the `kind` plan (hold | schedule | clear) to the car and updates `row`. Raises ChargeError on failure."""
        tz, now = await zones.of_vin(session, row.vin), self._clock()
        if kind == "hold":
            plan = charging.build_stop_plan(now)
            key, params = "carga_prog_on", {"mainSwitch": 1, "chargeAppointPlans": [plan]}
        elif kind == "schedule":
            plan = charging.build_plan(row.sched_start_min, row.sched_duration_min, 1, tz, now)
            key, params = "carga_prog_on", {"mainSwitch": 1, "chargeAppointPlans": [plan]}
        else:  # clear: main switch off → the car charges right away
            plan = charging.build_plan(row.sched_start_min if row.sched_start_min is not None else DEFAULT_CHARGE_START_MIN,
                                       row.sched_duration_min or DEFAULT_CHARGE_DURATION_MIN, 0, tz, now)
            key, params = "carga_prog_off", {"mainSwitch": 0, "chargeAppointPlans": [plan]}

        if _server_stopping():
            # Sent now, its answer and its check would be cut off by the stop (operations audit A7)
            raise ChargeError("restarting", RESTARTING_TEXT, 503)
        result = await self._sender(row.vin, key, params, origin)
        self.forget_car_schedule(row.vin)            # whatever the pages had read is from before this order
        row.last_action, row.last_action_at = kind, now.replace(tzinfo=None)
        if not result.get("success"):
            row.last_error = result.get("message") or "El coche no aceptó la orden."
            await session.commit()
            raise ChargeError(result.get("reason") or "error", row.last_error,
                              424 if result.get("reason") == "reauth" else 422)
        row.last_error = None
        if kind == "hold":
            row.mode, row.hold_reason, row.hold_start_utc = MODE_HOLD, reason or HOLD_USER, plan["startTime"]
        else:
            row.mode = MODE_SCHEDULED if kind == "schedule" else MODE_FREE
            # `hold_start_utc` stays: outside a pause nothing reads it, and it tells EVbro's own last pause window from a
            # schedule of the user's when the car is read later (`_remember_car_schedule`)
            row.hold_reason = None
        self._remember_hold(row, tz)
        await session.commit()
        if verify:
            self._schedule_verify(row.vin, now)
        else:
            self._mem(row.vin).orders += 1

    @staticmethod
    def _expected_enabled(row: ChargePlan) -> bool:
        """Should the car have an active schedule? (the pause is an active window too)."""
        return row.mode in (MODE_HOLD, MODE_SCHEDULED)

    async def _verify_later(self, vin: str, order: int) -> None:
        # A newer order replaces this one and brings its own check: checking this one would read the car halfway through the
        # newer one and resend into a busy car (23-11-2026: eleven schedule changes in twelve minutes, two resends, one «busy»)
        superseded = lambda: self._mem(vin).orders != order          # noqa: E731
        try:
            await self._verify_steps(vin, superseded)
        finally:
            if (self._mem(vin).verifying or (None,))[0] == order:     # a resend of this check (no check of its own) still ends it
                self._mem(vin).verifying = None

    async def _verify_steps(self, vin: str, superseded: Callable[[], bool]) -> None:
        try:
            await asyncio.sleep(self._verify_delay or 0)
            # a car deleted meanwhile is neither read nor sent anything again (data review of 01-12-2026, D4)
            if superseded() or vehicle_runtime.forgotten(vin) or await self._car_matches(vin):
                return
            # Not there yet: the car runs one command at a time and may still be on this one. A resend now only gets «busy»
            # (A00082) and leaves that as the plan's error (14-11-2026: the manager pressed twice more for nothing)
            await asyncio.sleep(VERIFY_RECHECK_S)
            if not superseded() and not vehicle_runtime.forgotten(vin):
                await self.verify_applied(vin)
        except ChargeError as exc:                           # the car refused the resend: its answer, not a failure of EVbro
            _LOGGER.warning("Charge manager (%s): the resend was not accepted (%s)", vin[-6:], exc.reason,
                            extra={"telemetry": exc.reason not in ACCOUNT_REASONS})
        except Exception:                                    # noqa: BLE001 - must never break anything
            _LOGGER.exception("Charge manager (%s): error while verifying", vin[-6:])

    async def _car_matches(self, vin: str) -> bool:
        """Does the car show what it was asked for? True as well when it cannot be read (nothing to conclude)."""
        car = await self._reader(vin)
        if car is None:
            return True
        async with async_session_factory() as s:
            row = await s.get(ChargePlan, vin)
            return row is None or bool(car.get("enabled")) == self._expected_enabled(row)

    async def verify_applied(self, vin: str) -> bool:
        """Checks that the car has what it was asked for; otherwise resends ONCE. Returns True when it matches."""
        car = await self._reader(vin)
        if car is None:
            return True                                      # could not read it: nothing is touched
        async with self._lock(vin), async_session_factory() as s:
            row = await s.get(ChargePlan, vin)
            if row is None or bool(car.get("enabled")) == self._expected_enabled(row):
                return True
            kind = "hold" if row.mode == MODE_HOLD else ("schedule" if row.mode == MODE_SCHEDULED else "clear")
            # The car misses a first order now and then and takes the resend: normal, not a fault to report. A resend the car
            # refuses is still reported (_verify_steps)
            _LOGGER.warning("Charge manager (%s): the car does not show «%s»; resending once", vin[-6:], kind, extra={"telemetry": False})
            await self._apply(s, row, kind, "automático (verificación)", row.hold_reason, verify=False)
        return False

    async def _release(self, session, row: ChargePlan, origin: str, soc: Optional[float] = None) -> None:
        """Leaves the pause: back to the user's schedule if there is one; otherwise free charging. A «batería a una hora» window
        is worked out again first with the battery the car has now."""
        if self._ready_active(row):
            await self._refit_ready(session, row, soc if soc is not None else await self._current_soc(session, row.vin))
        await self._apply(session, row, "schedule" if row.sched_enabled else "clear", origin)

    # ───────────────────────── user actions ─────────────────────────
    def _refuse_on_fast_charging(self, vin: str) -> None:
        """Fast charging (the CCS2 gun in, `fast_charging`) takes no schedule, and stopping and starting are schedules
        (`vehicle/charging.py`): the order is refused instead of sent (the owner, 05-12-2026). A reading without it says nothing."""
        if self._latest(vin).get("fast_charging") is True:
            raise ChargeError("fast_charging", "Con la carga rápida el coche no admite programaciones: no se puede parar ni iniciar "
                                               "hasta que termine.", status=409)

    async def stop(self, vin: str, origin: str = "usuario") -> dict:
        """Stop charging: manual pause (kept until the user presses Start or sets a schedule)."""
        self._refuse_on_fast_charging(vin)
        async with self._lock(vin), async_session_factory() as s:
            row = await self._row(s, vin)
            if row.mode != MODE_HOLD and not row.sched_enabled:
                await self._remember_car_schedule(s, row)    # whatever the car has set, to give it back on start
            await self._apply(s, row, "hold", origin, HOLD_USER)
        return await self.state(vin)

    async def _remember_car_schedule(self, session, row: ChargePlan) -> None:
        """If the car has an active schedule EVbro does not know about, it is stored before the pause overwrites it."""
        try:
            car = await self._reader(row.vin)
        except Exception:                                    # noqa: BLE001 - an extra: stopping must not fail because of this
            return
        if car and car.get("enabled") and car.get("start") and car.get("duration_min"):
            h, m = car["start"].split(":")
            start_min, duration = int(h) * 60 + int(m), int(car["duration_min"])
            if self._is_own_pause(row, start_min, duration, await zones.of_vin(session, row.vin)):
                return
            row.sched_enabled, row.sched_start_min, row.sched_duration_min = True, start_min, duration
            row.ready_by_min = None                          # the car's own window: not worked out by EVbro

    def _is_own_pause(self, row: ChargePlan, start_min: int, duration_min: int, tz) -> bool:
        """Is that schedule read from the car EVbro's own last pause window (`build_stop_plan`: 60 min from `hold_start_utc`)?
        The cloud can still answer the plan from before the last order. On 27-11-2026 a car's pause window of two hours earlier
        was taken that way for «the user's schedule», and the next evening «Iniciar carga» sent it back instead of letting the
        car charge: 08:39–09:39 with the car just plugged in at 23:05 (the charge of 29-11 that stopped at 56 %)."""
        if duration_min != CHARGE_STOP_DURATION_MIN or row.hold_start_utc is None:
            return False
        start_utc = charging.local_minutes_to_utc(start_min, tz, self._clock())   # `tz`: the zone the reader gave that hour in
        gap = abs(start_utc - row.hold_start_utc) % MINUTES_PER_DAY
        return min(gap, MINUTES_PER_DAY - gap) <= 1

    async def start(self, vin: str, origin: str = "usuario") -> dict:
        """Start charging: removes the pause and goes back to what was there: its schedule if any; otherwise it charges now."""
        self._refuse_on_fast_charging(vin)
        async with self._lock(vin), async_session_factory() as s:
            row = await self._row(s, vin)
            await self._release(s, row, origin)
        return await self.state(vin)

    async def set_schedule(self, vin: str, start_min: int, duration_min: int, origin: str = "usuario") -> dict:
        """Schedules the charge: a start/duration window in the car (days: all)."""
        if duration_min < charging.CHARGE_MIN_DURATION_MIN:
            raise ChargeError("duration_too_short", "El coche exige al menos 1 hora de carga programada.")
        if duration_min >= MINUTES_PER_DAY:
            raise ChargeError("duration_too_long", "La duración debe ser menor de 24 horas.")
        async with self._lock(vin), async_session_factory() as s:
            row = await self._row(s, vin)
            row.sched_enabled, row.sched_start_min, row.sched_duration_min = True, int(start_min) % MINUTES_PER_DAY, int(duration_min)
            row.ready_by_min = None                          # an ordinary schedule ends «batería a una hora» (its figures stay for the form)
            await self._apply(s, row, "schedule", origin)
        return await self.state(vin)

    async def set_ready(self, vin: str, ready_by_min: int, pct: int, power_kw: Optional[float],
                        origin: str = "usuario") -> dict:
        """«Batería a una hora»: the car at `pct` % by `ready_by_min` (local), charging at `power_kw`, or, when None, at the
        slowest of its last charges where it is (looked up again each time it is plugged in). Sent as a schedule open an hour past
        that time; the chosen battery pauses the charge as the target does."""
        if pct not in TARGET_CHOICES:
            raise ChargeError("target_invalid", f"La batería debe ser uno de {', '.join(map(str, TARGET_CHOICES))} %.")
        if power_kw is not None and not charge_ready.valid_power(power_kw):
            raise ChargeError("power_invalid", "La potencia debe estar entre 0,5 y 22 kW.")   # charge_ready.POWER_MIN_KW/MAX_KW
        async with self._lock(vin), async_session_factory() as s:
            soc = await self._current_soc(s, vin)
            if soc is None:
                raise ChargeError("soc_unknown", "Aún no se sabe la batería del coche: espera a la próxima lectura.")
            auto = power_kw is None
            if auto:
                power_kw = (await charge_ready.power_hint(s, vin) or {}).get("power_kw")
                if not charge_ready.valid_power(power_kw):
                    raise ChargeError("power_missing", "No hay cargas guardadas aquí: escribe la potencia a la que carga el coche.")
            needed = charge_ready.needed_minutes(soc, pct, await charge_ready.kwh_per_point(s, vin), power_kw)
            if needed > charge_ready.MAX_DURATION_MIN:
                raise ChargeError("ready_too_long", "Con esa potencia no da tiempo: harían falta más de 24 horas de carga.")
            row = await self._row(s, vin)
            row.ready_by_min, row.ready_pct, row.ready_power_kw = int(ready_by_min) % MINUTES_PER_DAY, int(pct), round(float(power_kw), 2)
            row.ready_power_auto = auto
            row.target_pct = int(pct)                        # one battery for both: the slider and this form move together (10-12-2026)
            row.sched_enabled, row.sched_duration_min = True, charge_ready.window_minutes(needed)
            row.sched_start_min = charge_ready.window_start(row.ready_by_min, needed)
            await self._apply(s, row, "schedule", origin)
        await self._evaluate_latest(vin)
        return await self.state(vin)

    async def ready_preview(self, vin: str, ready_by_min: int, pct: int, power_kw: Optional[float]) -> dict:
        """What «batería a una hora» would send, without sending anything: the power suggested for where the car is, and the
        window worked out with the given power (or with the suggested one when none is given)."""
        async with async_session_factory() as s:
            soc = await self._current_soc(s, vin)
            hint = await charge_ready.power_hint(s, vin)
            per_point = await charge_ready.kwh_per_point(s, vin)
        power = power_kw if power_kw is not None else (hint or {}).get("power_kw")
        out: dict[str, Any] = {"soc": soc, "kwh_per_point": round(per_point, 3), "hint": hint, "power_kw": power, "pct": pct,
                               "ready_by": _hhmm(ready_by_min % MINUTES_PER_DAY), "start": None, "until": None, "duration_min": None,
                               "reached": soc is not None and soc >= pct, "problem": None}
        if soc is None:
            out["problem"] = "soc_unknown"
        elif not charge_ready.valid_power(power):
            out["problem"] = "power_missing" if power is None else "power_invalid"
        else:
            needed = charge_ready.needed_minutes(soc, pct, per_point, power)
            if needed > charge_ready.MAX_DURATION_MIN:
                out["problem"] = "ready_too_long"
            else:
                start = charge_ready.window_start(ready_by_min, needed)
                out["duration_min"], out["start"] = needed, _hhmm(start)
                out["until"] = _hhmm((start + charge_ready.window_minutes(needed)) % MINUTES_PER_DAY)
        return out

    async def clear_schedule(self, vin: str, origin: str = "usuario") -> dict:
        """Removes the schedule (also one created outside EVbro). If paused, the pause stays (no charging)."""
        async with self._lock(vin), async_session_factory() as s:
            row = await self._row(s, vin)
            if row.mode != MODE_HOLD:
                # The car first: if it refuses (busy, no PIN, no session) the schedule is still the car's, and EVbro must not
                # forget it (27-11-2026: a «busy» left EVbro without the user's 22:00–06:00 while the car kept it)
                await self._apply(s, row, "clear", origin)
            row.sched_enabled = False
            await s.commit()
        return await self.state(vin)

    async def set_target(self, vin: str, pct: int, origin: str = "usuario") -> dict:
        """Sets the battery target (stored in EVbro only; the car has no such feature). 100 = no limit.

        The car is only contacted to lift a pause at the target (when raised to 100 %) or, when evaluating
        the latest reading, if the new target is already reached and it is time to pause."""
        if pct not in TARGET_CHOICES:
            raise ChargeError("target_invalid", f"El objetivo debe ser uno de {', '.join(map(str, TARGET_CHOICES))} %.")
        async with self._lock(vin), async_session_factory() as s:
            row = await self._row(s, vin)
            row.target_pct = pct
            if row.ready_pct is not None:
                row.ready_pct = pct                          # one battery for both: the slider and «batería a una hora» (10-12-2026)
            if self._effective_target(row) >= 100 and row.mode == MODE_HOLD and row.hold_reason == HOLD_TARGET:
                await self._release(s, row, origin)
            elif (row.mode != MODE_HOLD and self._ready_active(row)
                  and await self._refit_ready(s, row, await self._current_soc(s, vin))):
                await self._apply(s, row, "schedule", origin)    # the window of the new battery (a pause keeps it for its release)
            else:
                await s.commit()
        await self._evaluate_latest(vin)
        return await self.state(vin)

    # ───────────────────────── automatic ─────────────────────────
    async def _evaluate_latest(self, vin: str) -> None:
        from app.services.poller import VehiclePoller
        latest = VehiclePoller.get_instance().get_latest(vin)
        if latest:
            await self.on_snapshot(vin, latest)

    async def on_snapshot(self, vin: str, telemetry: dict) -> None:
        """Called after each reading of the car. Never raises: a failure here must not break the polling."""
        try:
            await self._auto(vin, telemetry)
        except ChargeError as err:
            _LOGGER.warning("Charge manager (%s): %s", vin[-6:], err.message, extra={"telemetry": err.reason not in ACCOUNT_REASONS})
        except Exception:                                    # noqa: BLE001
            _LOGGER.exception("Charge manager (%s): unexpected error", vin[-6:])

    async def _auto(self, vin: str, telemetry: dict) -> None:
        async with self._lock(vin), async_session_factory() as s:
            row = await s.get(ChargePlan, vin)
            if row is None:                                   # never touched: the manager does not exist for this car
                return
            state = self._to_state(row)
            plugged_in = False                               # the cable has just gone in (a reading without it says nothing)
            if "cable_connected" in telemetry:
                was, self._mem(vin).plugged = self._mem(vin).plugged, bool(telemetry.get("cable_connected"))
                plugged_in = self._mem(vin).plugged and was is not True
            if telemetry.get("fast_charging") is True:
                return                                       # fast charging takes no schedule: nothing automatic is sent meanwhile
            if (state.target_pct < 100 or state.hold_reason == HOLD_TARGET) and not await entitlements.vin_allowed(vin, "automation"):
                # This installation has switched the charge target off for the car's account: it counts as no target (a pause
                # the target had set is released; one the user asked for stays). The stored figure is not touched.
                state.target_pct = 100
            action = decide(state, soc=telemetry.get("battery_level"), plugged=bool(telemetry.get("cable_connected")),
                            charging_now=grid_charging(telemetry), now=self._clock())
            sent_window = (row.sched_start_min, row.sched_duration_min)
            if (action is None and plugged_in and row.mode == MODE_SCHEDULED and self._ready_active(row)
                    and await entitlements.vin_allowed(vin, "automation")
                    and await self._refit_ready(s, row, telemetry.get("battery_level"), min_diff=charge_ready.REFIT_MIN_DIFF)):
                action = "refit_ready"
            if action is None:
                return
            now = self._clock()
            last = self._mem(vin).last_auto
            if last and (now - last) < datetime.timedelta(minutes=MIN_AUTO_GAP_MIN):
                await s.rollback()           # a refitted window not sent is not kept: the next plugging in works it out again
                return                       # only between automatic actions (also after a failure): do not hammer the cloud
            self._mem(vin).last_auto = now
            _LOGGER.info("Charge manager (%s): %s (target %s%%, battery %s%%)", vin[-6:], action, state.target_pct,
                         telemetry.get("battery_level"))
            if action == "release":
                await self._release(s, row, "automático", telemetry.get("battery_level"))
            elif action == "refit_ready":
                try:
                    await self._apply(s, row, "schedule", "automático (batería a una hora)")
                except ChargeError:
                    # the car kept the window it had: so does EVbro, or the next plugging in would think it already sent
                    row.sched_start_min, row.sched_duration_min = sent_window
                    await s.commit()
                    raise
            elif action == "refresh_hold":
                await self._apply(s, row, "hold", "automático", row.hold_reason)
            elif action == "hold_target":
                try:
                    await self._apply(s, row, "hold", "automático", HOLD_TARGET)
                except ChargeError as err:
                    await self._tell_hold_failed(s, vin, state.target_pct, err.message)
                    raise
                self._mem(vin).hold_failed_told = False

    async def _tell_hold_failed(self, session, vin: str, target_pct: int, detail: str) -> None:
        """The target was reached but the pause did not get to the car (no stored PIN, a dead session, the car said no): it keeps
        charging and whoever set the target must know. Once per failure streak: a retry comes every few minutes (09-11-2026: a
        car charged past its target for lack of a stored PIN and nobody was told)."""
        if self._mem(vin).hold_failed_told:
            return
        self._mem(vin).hold_failed_told = True
        name = (await session.execute(select(Vehicle.name).where(Vehicle.vin == vin))).scalar_one_or_none() or vin[-6:]
        try:
            await NotificationService.notify_charge_hold_failed(name, target_pct, detail, vin=vin)
        except Exception:                                    # noqa: BLE001 — telling is secondary to the charge control itself
            _LOGGER.exception("Charge manager (%s): the hold failure could not be notified", vin[-6:])

    async def tick(self) -> None:
        """Periodically checks that the pause window is not about to reopen. Cheap: it reads the DB."""
        # 0.0 is «never»: monotonic() counts from boot, so on a machine up for less than TICK_EVERY_S the first tick used to be
        # skipped (a fresh CI runner failed two tests on 27-11-2026; after a reboot, the first check came up to 5 min late)
        if self._last_tick and time.monotonic() - self._last_tick < TICK_EVERY_S:
            return
        self._last_tick = time.monotonic()
        async with async_session_factory() as s:
            vins = [r.vin for r in (await s.execute(select(ChargePlan).where(ChargePlan.mode == MODE_HOLD))).scalars()]
            scheduled = list((await s.execute(select(ChargePlan).where(ChargePlan.mode == MODE_SCHEDULED))).scalars())
            zone_of = await zones.by_vin(s, [r.vin for r in scheduled]) if scheduled else {}
            shifted = [r.vin for r in scheduled if self._clock_changed_since_sent(r, zone_of.get(r.vin))]
        for vin in vins:
            try:
                await self._auto(vin, {})                    # no telemetry: only `refresh_hold` can come out
            except ChargeError as err:
                _LOGGER.warning("Charge manager (%s): %s", vin[-6:], err.message, extra={"telemetry": err.reason not in ACCOUNT_REASONS})
            except Exception:                                # noqa: BLE001
                _LOGGER.exception("Charge manager (%s): unexpected error", vin[-6:])
        for vin in shifted:
            try:
                await self._resend_after_clock_change(vin)
            except ChargeError as err:
                _LOGGER.warning("Charge manager (%s): %s", vin[-6:], err.message, extra={"telemetry": err.reason not in ACCOUNT_REASONS})
            except Exception:                                # noqa: BLE001
                _LOGGER.exception("Charge manager (%s): unexpected error", vin[-6:])
        # The scheduled departure lives only in the car, in UTC too: the one EVbro set is sent again after the change
        # (services/departure.py). Not to a car whose charge schedule was just sent again: the car takes one order at a time,
        # so its departure goes on a later check; and spaced like every automatic action of the car.
        from app.services import departure
        try:
            await departure.resend_after_clock_change(self._clock(), self._sender,
                                                      may_send=lambda vin: vin not in shifted and self._take_auto_turn(vin))
        except Exception:                                    # noqa: BLE001
            _LOGGER.exception("Charge manager: unexpected error sending the departures again after the clock change")

    def _take_auto_turn(self, vin: str) -> bool:
        """Takes the car's turn for an automatic action if MIN_AUTO_GAP_MIN have passed since the last one (noting it as taken);
        False when it is too soon."""
        now, last = self._clock(), self._mem(vin).last_auto
        if last and (now - last) < datetime.timedelta(minutes=MIN_AUTO_GAP_MIN):
            return False
        self._mem(vin).last_auto = now
        return True

    def _clock_changed_since_sent(self, row: ChargePlan, tz: Any = None) -> bool:
        """True when the local time has moved (summer ↔ winter) since the user's schedule was sent. The car keeps the start in
        UTC, so a 03:00 sent in summer starts at 02:00 in winter; the schedule EVbro keeps is in local time and is sent again.
        `tz` is the zone of the car's owner (the server's when not given)."""
        if row.mode != MODE_SCHEDULED or row.last_action != "schedule" or row.last_action_at is None or row.sched_start_min is None:
            return False
        tz = tz or get_timezone()
        sent = row.last_action_at.replace(tzinfo=datetime.timezone.utc).astimezone(tz).utcoffset()
        return sent != self._clock().astimezone(tz).utcoffset()

    async def _resend_after_clock_change(self, vin: str) -> None:
        """Sends the schedule again with the new offset: once per change (a failed send also stamps `last_action_at`)."""
        async with self._lock(vin), async_session_factory() as s:
            row = await s.get(ChargePlan, vin)
            if row is None or not self._clock_changed_since_sent(row, await zones.of_vin(s, vin)):
                return
            _LOGGER.info("Charge manager (%s): the clock changed (summer/winter time), sending the schedule again", vin[-6:])
            await self._apply(s, row, "schedule", "automático (cambio de hora)")

    async def rezone(self, vin: str, before: Any, after: Any) -> Optional[tuple[str, str]]:
        """The car's owner changed its time zone (Ajustes → Sistema). The schedule EVbro keeps is in local time and the car keeps
        its start in UTC: nothing is sent, so the hour kept here moves to the one that same instant is in the new zone (02:00 in
        Madrid is shown as 01:00 in the Canary Islands), which is when the car really starts. Returns (old, new) as HH:MM when
        the hour of a schedule changed, else None."""
        async with self._lock(vin), async_session_factory() as s:
            row = await s.get(ChargePlan, vin)
            self._mem(vin).zone = after
            self.forget_car_schedule(vin)                # read with the old zone
            if row is None or row.sched_start_min is None:
                return None
            now = self._clock()
            moved = lambda m: charging.utc_minutes_to_local(charging.local_minutes_to_utc(m, before, now), after, now)  # noqa: E731
            old = row.sched_start_min
            new = moved(old)
            if new == old:
                return None
            row.sched_start_min = new
            if row.ready_by_min is not None:
                row.ready_by_min = moved(row.ready_by_min)   # the same instant, like the window's start
            self._remember_hold(row, after)
            await s.commit()
            _LOGGER.info("Charge manager (%s): time zone %s → %s, the schedule kept is now %s (it was %s; nothing sent to the car)",
                         vin[-6:], before, after, _hhmm(new), _hhmm(old))
            return _hhmm(old), _hhmm(new)

    # ───────────────────────── query ─────────────────────────
    async def state(self, vin: str, live: bool = False) -> dict[str, Any]:
        """State for the interface. `live=True` also reads the car's REAL schedule (network)."""
        async with async_session_factory() as s:
            row = await s.get(ChargePlan, vin)
            tz = await zones.of_vin(s, vin)
        st = self._to_state(row) if row else PlanState()
        from app.services.poller import VehiclePoller
        latest = VehiclePoller.get_instance().get_latest(vin) or {}
        out: dict[str, Any] = {
            "target_pct": (row.target_pct or 100) if row else 100, "target_choices": list(TARGET_CHOICES),
            "effective_target_pct": st.target_pct,
            "ready": ({"active": self._ready_active(row), "by": _hhmm(row.ready_by_min), "pct": row.ready_pct,
                       "power_kw": row.ready_power_kw, "power_auto": row.ready_power_auto is not False} if row is not None and (row.ready_pct or row.ready_power_kw) else None),
            "mode": st.mode, "hold_reason": st.hold_reason,
            "status": status_code(st, grid_charging(latest)),
            "schedule": {"enabled": st.sched_enabled, "start": _hhmm(st.sched_start_min),
                         "duration_min": st.sched_duration_min,
                         "end": _hhmm(None if st.sched_start_min is None or st.sched_duration_min is None
                                      else (st.sched_start_min + st.sched_duration_min) % MINUTES_PER_DAY)},
            "soc": latest.get("battery_level"), "plugged": latest.get("cable_connected"),
            "charging": grid_charging(latest) if latest else None,
            "last_action": row.last_action if row else None,
            "last_action_at": row.last_action_at.isoformat() if row and row.last_action_at else None,
            "last_error": row.last_error if row else None,
            "hold_refresh_in_min": (max(0, charging.minutes_until_start(st.hold_start_utc, self._clock())
                                        - charging.HOLD_REFRESH_MARGIN_MIN)
                                    if st.mode == MODE_HOLD and st.hold_start_utc is not None else None),
            "timezone": str(tz),
            "car_schedule": None,
        }
        out["car_pending"] = False
        if live:
            def pending(car: Optional[dict]) -> bool:
                if car is None or row is None or row.last_action_at is None:
                    return False
                age = (self._clock().replace(tzinfo=None) - row.last_action_at).total_seconds()
                return age < PENDING_WINDOW_S and bool(car.get("enabled")) != self._expected_enabled(row)

            car = await self._car_schedule_for_pages(vin, pending)
            out["car_schedule"] = dict(car) if car is not None else None
            out["car_pending"] = pending(car)
        return out

    async def _car_schedule_for_pages(self, vin: str, pending: Callable[[Optional[dict]], bool]) -> Optional[dict]:
        """The car's real schedule for a page: the last reading while it is fresh, otherwise one question to the cloud. Requests
        that arrive together wait for the same reading instead of asking one each."""
        def fresh() -> Optional[tuple]:
            cached = self._mem(vin).car_schedule
            if cached is None:
                return None
            keep = CAR_SCHEDULE_UNSETTLED_CACHE_S if cached[1] is None or pending(cached[1]) else CAR_SCHEDULE_CACHE_S
            return cached if 0 <= (self._clock() - cached[0]).total_seconds() < keep else None

        cached = fresh()
        if cached is None:
            async with self._schedule_read_lock(vin):
                cached = fresh()                             # another request read it while this one waited
                if cached is None:
                    cached = (self._clock(), await self._reader(vin))
                    self._mem(vin).car_schedule = cached
        return cached[1]

    def _schedule_read_lock(self, vin: str) -> asyncio.Lock:
        """Requests for the car's schedule that arrive together wait for one reading."""
        mem = self._mem(vin)
        if mem.schedule_read_lock is None:
            mem.schedule_read_lock = asyncio.Lock()
        return mem.schedule_read_lock

    def forget_car_schedule(self, vin: str) -> None:
        """The next page that asks for the car's schedule reads it from the cloud again: an order has just changed it (or tried)."""
        self._mem(vin).car_schedule = None

    async def _read_car_schedule(self, vin: str) -> Optional[dict]:
        from app.services.poller import VehiclePoller
        poller = VehiclePoller.get_instance()
        ctx = poller.context(vin)
        loop = asyncio.get_running_loop()
        cloud_usage.count(cloud_usage.QUERY)
        try:
            async with poller.cloud_lock(vin):               # one conversation with the cloud per account at a time
                payload = await loop.run_in_executor(CLOUD_EXECUTOR, commands.query_charge_schedule, ctx)
        except OSError as exc:
            # No Ebro session stored for this car (its account was never connected) or no network: «not read», as every caller
            # already takes None. It used to reach the page as a 500 on Carga (the demo car, 26-11-2026), like the alarm before it.
            _LOGGER.info("Charge schedule of %s not read: %s", vin[-6:], type(exc).__name__)
            return None
        async with async_session_factory() as s:
            tz = await zones.of_vin(s, vin)
        sched = charging.parse_schedule(payload, tz, self._clock())
        if sched is None:
            return None
        return {"enabled": sched.enabled, "start": _hhmm(sched.start_minutes), "end": _hhmm(sched.end_minutes),
                "duration_min": sched.duration_minutes}
