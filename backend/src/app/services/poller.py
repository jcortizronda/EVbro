"""Smart polling engine and state machine."""
from __future__ import annotations

import asyncio
import datetime
import logging
import os
import weakref
from typing import Any, Callable, Dict, List, Optional, Set

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.config import settings
from app.core import codes, ebro_login  # noqa: F401  (ebro_login: the tests patch the login through here)
from app.core.context import CoreCtx
from app.core.probe import probe_once
from app.core.telemetry import parse_telemetry_data
from app.db.models import AppSetting, EbroAccount, TelemetrySnapshot, Vehicle
from app.db.session import async_session_factory
from app.security.access import first_manager_id, foreign_vins
from app.services import (
    car_messages,
    charge_repair,
    cloud_brand,
    cloud_health,
    cloud_usage,
    energy_recalc,
    startup_pieces,
    usage_reports,
    vehicle_permissions,
    vehicle_profiles,
    vehicle_registration,
    vehicle_runtime,
)
from app.services.accounts import ensure_account_env, fetch_account_vehicles, valid_vin, vehicle_data_dir
from app.services.car_events import CarEventHub
from app.services.charge_detector import ChargeDetector, lacks_charge_data
from app.services.charge_manager import ChargeManager
from app.services.cloud_pool import CLOUD_EXECUTOR
from app.services.command_actor import spawn
from app.services.ebro_sessions import account_session_path, car_session_path, materialize_account_session
from app.services.mqtt_hub import MqttHub
from app.services.mqtt_publisher import MqttPublisher
from app.services.poller_alerts import AlertsMixin
from app.services.poller_commands import CommandsMixin
from app.services.poller_jobs import PeriodicJobs
from app.services.poller_position import PositionWatchMixin

# SESSION_RELOGIN_* are re-exported: the tests read them from here
from app.services.poller_session import (  # noqa: F401
    SESSION_RELOGIN_INTERVAL,
    SESSION_RELOGIN_NETWORK_RETRY,
    LoginFailed,
    SessionMixin,
    connected_owner_ids,
    pollable,
    without_secrets,
)
from app.services.refuel_detector import RefuelDetector
from app.services.snapshots import snapshot_fields, without_filler_temperatures
from app.services.trip_detector import TripDetector
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

# Longest poll interval while a trip is open (it only asks the cloud: it does not wake the car)
OPEN_TRIP_POLL_SECONDS = 150
# Cars polled at the same time in one pass of the loop: a manager whose cloud answers slowly must not delay everybody else's reads,
# but the Chery cloud is shared, so the fan-out stays small.
POLL_CONCURRENCY = 4
# Two reads of the same car at once, or one right after the other, bring nothing newer from the cloud and ran the detectors
# twice over the same snapshot (04-11-2026: a push from the car 2 s after the scheduled read duplicated trips and charges).
# A read requested while one is running joins it; one requested this soon after an answer gets that answer.
POLL_COALESCE_SECONDS = 5
# Raw keys remembered per car (`vehicles.reported_keys`); the cloud sends about a hundred
MAX_REPORTED_KEYS = 300


# Causes of a read without data that are not faults of the code and stay out of the project's reports: the account's session
# (its owner signed in elsewhere) and the network between this server and the cloud (DNS, connection, timeout)
UNREPORTED_READ_GROUPS = ("session", "network")
_NETWORK_MARKERS = ("NameResolutionError", "Max retries exceeded", "ConnectionError", "ConnectTimeout", "ReadTimeout", "timed out")
# Failures in which the question never left this server (the name did not resolve, the connection was not made): asking once
# more costs the cloud nothing. A read timeout is not one of them: the cloud may have received that one.
_UNSENT_MARKERS = ("NameResolutionError", "Temporary failure in name resolution", "Failed to establish a new connection", "ConnectTimeout")
UNSENT_RETRY_SECONDS = 3.0
# Paused at the charge target, the car is read often to learn early that it gets plugged in. With its live channel listening
# the cable arrives on its own (and forces a read), so the frequent read is only a safety net.
HOLD_POLL_SECONDS = 300
HOLD_POLL_LIVE_SECONDS = 1800
# A scheduled charge wakes the car, EVbro reads it within seconds and the cloud does not say «charging» yet (26-11-2026: a read
# at 02:00:12 had no charge flag; the next read of a plugged car came 30 min later, and with it the notice and the start of the
# recorded charge). What that early read does bring is the time left to charge (`remainChargeTime`), which an idle plugged car
# does not send: in 14 days of reads of every car, 25 of 30 such reads were followed by a charge, against 4 of 52 reads with
# power but no time left (`charge_power_kw` is an absolute value: the climate drawing from the battery looks the same). With
# the cable in, a time left and no charge flag, the car is read again shortly, a few times at most per episode.
CHARGE_START_RECHECK_SECONDS = 120
CHARGE_START_RECHECKS = 3


class _SkipPass(Exception):
    """This pass of the loop reads no car (the start-up's reading of the cars has not worked yet); its periodic jobs still run."""


def read_failure_group(res: Dict) -> str:
    """The cause of a read without data, to keep each one in its own group of the project's reports: `session` (the cloud no
    longer accepts the session), `network` (DNS, connection or timeout before reaching the cloud) or the probe's own reason."""
    reason = str(res.get("reason") or "unknown")
    if reason == "no_usertoken":
        return "session"
    if reason == "exception" and any(m in str(res.get("error") or "") for m in _NETWORK_MARKERS):
        return "network"
    return reason


# The start-up's own reading of the cars (`initialize`) is tried again sooner than the other pieces: until it works the loop runs
# its periodic jobs but reads no car, because without the stored times of the last readings every car would be «due» at once
INITIALIZE_RETRY_S = 60.0
# What an order gets while the server is stopping (operations audit A7)
RESTARTING_TEXT = "EVbro se está actualizando, inténtalo en un momento."


# A car that loses its connection (a garage without coverage) leaves in the cloud its last realtime answer, which the cloud keeps
# giving back: on 07-12-2026 the owner's car read «driving at 6 km/h» for more than an hour and a half after parking, with
# `onlineStatus = 0`, the car's own clock (`time`) stopped at 12:13 and the odometer still; it was read every minute (the driving
# pace) and the app said «En marcha». Data that old from a car that says it is not connected is not motion: it is a car asleep.
FROZEN_OFFLINE = datetime.timedelta(minutes=10)            # the trip detector's STALE_DATA_MINUTES: a short tunnel is not this


def frozen_offline(telemetry: Dict, now: datetime.datetime) -> Dict:
    """`telemetry` as is, or, when the car is not connected and its last data is FROZEN_OFFLINE old, a copy that says «asleep» and
    stopped (the rest of the reading — battery, odometer, position — stays: it is still the last thing the car said)."""
    if telemetry.get("online_status") or telemetry.get("state") not in ("driving", "ready"):
        return telemetry
    try:
        clock = datetime.datetime.fromtimestamp(int((telemetry.get("raw_data") or {}).get("time")) / 1000, datetime.timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError, OSError):
        return telemetry
    if now - clock < FROZEN_OFFLINE:
        return telemetry
    return dict(telemetry, state="asleep", speed_kmh=0.0)


class VehiclePoller(SessionMixin, CommandsMixin, AlertsMixin, PositionWatchMixin):
    _instance: Optional["VehiclePoller"] = None
    # Process-wide flags, read on the class without building the poller (`/health/ready`, the signal handler, the routes):
    # When the loop last finished a pass (naive UTC): `/health/ready` says the reads have stopped when it gets old
    loop_heartbeat: Optional[datetime.datetime] = None
    pollable_vins: set = set()           # cars of the last pass that can be read (an account connected): readiness looks at these
    # The server is stopping (from the signal on, `begin_stopping`): new orders are refused with «EVbro se está actualizando»
    # instead of being sent and cut off halfway, their answer lost (operations audit A7)
    stopping: bool = False

    def __init__(self) -> None:
        # Everything else lives on the instance (structure audit A2, step 2): as class attributes the stores were shared by every
        # instance and outlived each test. The singleton (`get_instance`) keeps them for the life of the process, as before.
        # What it remembers about each car (its protocol context, its latest reading, the marks of the loop and of the alerts) is
        # the car's `poll` section of services/vehicle_runtime.py (structure audit A2, step 3); what is left here is the poller's
        # own and that of the Ebro ACCOUNTS, which their cars share.
        self._running: bool = False
        self._task: Optional[asyncio.Task] = None
        self._ws_subscribers: Set[Callable[[Dict], None]] = set()
        # The jobs the loop runs after reading the cars, with the time each one last ran (services/poller_jobs.py)
        self.periodic = PeriodicJobs(self)
        self._poll_semaphore: Optional[asyncio.Semaphore] = None
        # One conversation with the Ebro cloud at a time per ACCOUNT (see `cloud_lock`); kept per event loop (the tests use several)
        self._cloud_locks: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
        # Sessions reopened with the stored password: the last attempt per Ebro account, and the accounts whose password the cloud
        # rejected (the value is the account's `last_login` at that moment: reconnecting the account changes it and lifts the stop)
        self._relogin_attempt_at: Dict[int, datetime.datetime] = {}
        self._session_lost: Dict[int, Optional[datetime.datetime]] = {}

    @staticmethod
    def _mem(vin: str) -> vehicle_runtime.PollState:
        """What the poller remembers about the car: its section of the car's memory (services/vehicle_runtime.py)."""
        return vehicle_runtime.of(vin).poll

    @staticmethod
    def _cars_with(attribute: str) -> List[str]:
        """The cars whose `poll` section has something in `attribute` (not None), in the order they were first seen."""
        return [vin for vin, car in vehicle_runtime.items() if getattr(car.poll, attribute) is not None]

    @classmethod
    def get_instance(cls) -> "VehiclePoller":
        if cls._instance is None:
            cls._instance = VehiclePoller()
        return cls._instance

    @classmethod
    def reset_state(cls) -> None:
        """Forgets everything the poller keeps, as a restart of the process does: the tests start each one from here (structure
        audit A2). The singleton goes, and with it every store: the next `get_instance` builds a new one."""
        cls._instance = None
        cls.pollable_vins = set()
        cls.loop_heartbeat = None
        cls.stopping = False

    def register_ws_subscriber(self, callback: Callable[[Dict], None]) -> None:
        self._ws_subscribers.add(callback)

    def unregister_ws_subscriber(self, callback: Callable[[Dict], None]) -> None:
        self._ws_subscribers.discard(callback)

    def broadcast_telemetry(self, vin: str, data: Dict) -> None:
        """Sends updates to the connected WebSocket clients."""
        self.broadcast_event({"type": "telemetry", "vin": vin, "data": data})

    def broadcast_event(self, payload: Dict) -> None:
        """Sends any event (`type`, …) to the connected WebSocket clients."""
        for sub in list(self._ws_subscribers):
            try:
                sub(payload)
            except Exception as e:  # noqa: BLE001 — logged; the rest goes on
                _LOGGER.debug(f"Error notifying WS subscriber: {e}")

    def _cloud_changed(self, change: Optional[str]) -> None:
        """Tells every connected page when the Ebro cloud stops answering and when it answers again (services/cloud_health.py)."""
        if change is None:
            return
        if change == "down":
            _LOGGER.warning("The Ebro cloud does not answer: every read has failed for %d minutes.", cloud_health.DOWN_AFTER_S // 60,
                            extra={"telemetry": False})              # Ebro's cloud or this server's network, not the code
        else:
            _LOGGER.info("The Ebro cloud answers again.")
        self.broadcast_event(cloud_health.event())

    def get_latest(self, vin: str) -> Optional[Dict]:
        return vehicle_runtime.peek(vin).poll.latest

    def apply_car_fields(self, vin: str, fields: Dict, geo: Optional[Dict] = None) -> Dict:
        """Merges an MQTT push from the car (doors, lock, cable, engine…) over the latest reading.

        It only touches the in-memory copy and notifies over WebSocket: it does not write to the DB. The
        snapshot that feeds the trip and charge detectors is still saved by the poll, which the
        `car_events` triggers bring forward when needed. The push wins over the poll. The petrol range kept from an earlier read
        (`_with_last_ranges`) is kept here too: the channel never carries it, and rebuilding the reading from the last read's raw
        data dropped it at the first push (data review of 01-12-2026, D6)."""
        base_raw = (self.get_latest(vin) or {}).get("raw_data") or {}
        telemetry = self._with_last_ranges(vin, without_filler_temperatures(parse_telemetry_data(base_raw, geo, fields)))
        self._mem(vin).latest = telemetry
        self.broadcast_telemetry(vin, telemetry)
        return telemetry

    def cloud_lock(self, vin: str) -> asyncio.Lock:
        """The lock of the Ebro ACCOUNT this car is read with. Every conversation with the cloud (a read, an order, a question
        about the charge plan or the alarm) starts by signing in, and each sign-in of an account makes the token of the previous
        one worthless: two at once and one of them gets `A00000` «token caducado». Seen on 21/22-11-2026: the read that follows
        an order came back empty while the charge manager asked for the plan (seven times in two days), and an order sent
        seconds after another was refused. Held only around the talk with the cloud, never around what is done with the answer."""
        return self.session_cloud_lock(getattr(self._get_or_create_ctx(vin), "token_path", None) or vin)

    def session_cloud_lock(self, session_path: str) -> asyncio.Lock:
        """`cloud_lock` by the account's session file, for the conversations that belong to the account and not to one car
        (changing its password, the SMS resets, listing its cars)."""
        locks = self._cloud_locks.setdefault(asyncio.get_running_loop(), {})
        if session_path not in locks:
            locks[session_path] = asyncio.Lock()
        return locks[session_path]

    def hold_poll_seconds(self, vin: str) -> int:
        """How often a car paused at its charge target is read: seldom when its live channel would tell of the cable anyway."""
        return HOLD_POLL_LIVE_SECONDS if CarEventHub.get_instance().listening(vin) else HOLD_POLL_SECONDS

    def request_poll(self, vin: str, force: bool = False) -> None:
        """Requests a poll now, without waiting for the loop. Does nothing if one is already running for that vehicle, nor for a car
        deleted a moment ago (a notice's confirmation read, a recheck or a push of its channel that came late: D4)."""
        if vehicle_runtime.forgotten(vin):
            return
        task = self._mem(vin).poll_request
        if task is not None and not task.done():
            return
        self._mem(vin).poll_request = spawn(self.poll_vehicle(vin, force=force))      # never «as» the account of a request (S5)

    def _poll_later(self, vin: str, seconds: float) -> None:
        """Asks for a read of the car in `seconds`."""
        try:
            asyncio.get_running_loop().call_later(seconds, lambda: self.request_poll(vin, force=True))
        except RuntimeError:
            pass                       # no event loop (synchronous tests)

    def _watch_charge_start(self, vin: str, telemetry: Dict) -> bool:
        """After each read: a plugged car that announces a time left to charge but that the cloud does not report as charging
        yet is read again in two minutes instead of at the next plugged read (30 min). At most CHARGE_START_RECHECKS times in a
        row; the count starts again once the car charges, is unplugged or stops announcing it. Returns whether a read was
        asked for."""
        starting = (bool(telemetry.get("cable_connected")) and not telemetry.get("is_charging")
                    and (telemetry.get("remaining_charge_time_min") or 0) > 0)
        if not starting:
            self._mem(vin).charge_start_rechecks = 0
            return False
        asked = self._mem(vin).charge_start_rechecks
        if asked >= CHARGE_START_RECHECKS:
            return False
        self._mem(vin).charge_start_rechecks = asked + 1
        self._poll_later(vin, CHARGE_START_RECHECK_SECONDS)
        return True

    # ── what other modules may use (structure audit of 27-11-2026, M3: they reached into the private members) ──
    def context(self, vin: str) -> CoreCtx:
        """The car's protocol context, created on first use."""
        return self._get_or_create_ctx(vin)

    def known_context(self, vin: str) -> Optional[CoreCtx]:
        """The car's context if this process already has one."""
        return vehicle_runtime.peek(vin).poll.ctx

    def contexts(self) -> Dict[str, CoreCtx]:
        """A copy of vin → context of every car this process knows."""
        return {vin: car.poll.ctx for vin, car in vehicle_runtime.items() if car.poll.ctx is not None}

    @property
    def running(self) -> bool:
        return self._running

    async def audit_command(self, *args, **kwargs) -> None:
        """Records an order (or an account change made on the car's behalf) in the command audit."""
        await self._audit_command(*args, **kwargs)

    def cached_alarm(self, vin: str):
        return vehicle_runtime.peek(vin).poll.alarm

    def remember_alarm(self, vin: str, entry) -> None:
        self._mem(vin).alarm = entry

    def health_counts(self) -> Dict[str, Any]:
        """For the admin console: last read time of each car and how many accounts lost or paused their session."""
        return {"last_poll_times": {vin: car.poll.last_poll_at for vin, car in vehicle_runtime.items() if car.poll.last_poll_at is not None},
                "session_lost": len(self._session_lost), "session_paused": len(self._cars_with("session_paused"))}

    def _get_or_create_ctx(self, vin: str) -> CoreCtx:
        """Creates or returns the CoreCtx for a given VIN. A car deleted a moment ago gets one that is not kept, without a PIN and
        without making its data folder again (data review of 01-12-2026, D4)."""
        known = vehicle_runtime.known(vin)
        if known is not None and known.poll.ctx is not None:
            return known.poll.ctx
        if vehicle_runtime.forgotten(vin):
            if not valid_vin(vin):
                raise ValueError("invalid VIN")
            return self._new_ctx(vin)
        vehicle_data_dir(vin)                 # checks the VIN (it names folders) and makes the car's folder of the data volume
        ctx = self._new_ctx(vin)
        self._mem(vin).ctx = ctx
        return ctx

    @staticmethod
    def _new_ctx(vin: str) -> CoreCtx:
        # Ebro's cloud until bind_sessions knows the car's account and points it at that account's brand (services/cloud_brand.py)
        return cloud_brand.new_ctx(
            None,
            vin=vin,
            pin="",                           # the PIN comes from the car owner's Ebro account (see `_stored_pin`), never a shared one
            token_path=car_session_path(vin),  # until bind_sessions points it at its account's session
            # EVbro never takes a taskId from a file: one copied there would skip Chery's check of a typed PIN
            taskid_file=os.devnull,
        )

    async def initialize(self) -> None:
        """Loads the vehicles from the database or by logging in to the Ebro cloud."""
        async with async_session_factory() as session:
            # 1. Load the vehicles already in the DB
            stmt = select(Vehicle).where(Vehicle.is_manual.is_(False))        # manual cars have nothing to poll
            result = await session.execute(stmt)
            vehicles = result.scalars().all()

            usable = []
            for v in vehicles:
                # A car whose VIN cannot name its data folder (an old row, a hand edit) is left out with an error, not the whole
                # start-up with it (structure audit of 27-11-2026, M11: this call was outside the guard below)
                try:
                    self._get_or_create_ctx(v.vin)
                except Exception:                                   # noqa: BLE001
                    _LOGGER.exception("Car with an unusable VIN left out of the poll: %r", (v.vin or "")[-6:])
                    continue
                usable.append(v)
                # One car's broken data must not stop the start-up of the others (operations audit of 27-11-2026, A4): its repairs
                # are skipped with an error in the log and it is polled like the rest
                try:
                    async with session.begin_nested():
                        await self._backfill_reported_keys(session, v)
                        # A sheet nobody filled in gets the figures of its model (services/vehicle_profiles.py); a new capacity
                        # re-estimates the energy of its drives and charges, as saving the sheet by hand does
                        changed = vehicle_profiles.fill_defaults(v)
                        if changed:
                            if "battery_capacity_kwh" in changed:
                                await energy_recalc.recalculate_for_capacity(session, v)
                            if "fuel_tank_liters" in changed:
                                await energy_recalc.recalculate_for_tank(session, v)
                            _LOGGER.info("Sheet of %s filled in from its model %s: %s", v.vin[-6:], v.model, ", ".join(changed))
                except Exception:                                   # noqa: BLE001
                    _LOGGER.exception("Start-up repairs of %s failed; the car is polled all the same", v.vin[-6:])
            if vehicles:
                await session.commit()
            vehicles = usable

            # Each manager's PIN goes to that manager's cars only
            accounts = (await session.execute(select(EbroAccount).where(EbroAccount.is_active == True).order_by(EbroAccount.id))).scalars().all()
            by_owner = {a.user_id: a for a in accounts if a.user_id is not None}
            for v in vehicles:
                acc = by_owner.get(v.owner_id)
                ctx = self._mem(v.vin).ctx
                if acc and acc.pin and acc.pin.strip() and not (ctx.pin or "").strip():
                    ctx.pin = acc.pin.strip()

            # What the last stored reading of each car says, so a restart does not start from nothing (operations audit A3): the
            # time of that reading (without it every car was «due» and the 41 were read at once on each deploy, ~164 requests to
            # the Ebro cloud) and whether it was charging (without it a charge that began or ended across the restart sent no
            # notice). The polling intervals are the usual ones: a car whose turn has come is read at once as before.
            for v in vehicles:
                last = (await session.execute(
                    select(TelemetrySnapshot.timestamp, TelemetrySnapshot.is_charging, TelemetrySnapshot.cable_connected,
                           TelemetrySnapshot.fast_charging).where(TelemetrySnapshot.vin == v.vin)
                    .order_by(TelemetrySnapshot.timestamp.desc()).limit(1))).first()
                if last is None:
                    continue
                mem = self._mem(v.vin)
                if mem.last_poll_at is None:
                    mem.last_poll_at = last.timestamp
                # only a recent one: a «charging» of days ago would send a «charge finished» days late on the first read. And the same
                # «charging» the notices compare with (`grid_charging`: a cable in and charging), not the bare `is_charging`: restored
                # from that, a fast charge (cable stored as «not connected» before 07-12-2026) or the engine charging on the road read
                # as «it was charging» and the first reading after the restart sent «Carga interrumpida» (07-12-2026, at 72 %)
                if last.is_charging is not None and utcnow() - last.timestamp <= datetime.timedelta(hours=3) and mem.charging is None:
                    mem.charging = bool(last.is_charging and (last.cable_connected or last.fast_charging))
            # and the geofence each car was in, so a restart does not send a false «enter» or «leave» (operations audit A3)
            await self._restore_last_geofences(session, [v.vin for v in vehicles])

        # One Ebro session per account, shared by its cars (services/ebro_sessions.py)
        await self.bind_sessions()

        async with async_session_factory() as session:
            accounts = (await session.execute(select(EbroAccount).where(EbroAccount.is_active == True).order_by(EbroAccount.id))).scalars().all()
            # 2. Auto-discover the cars of every account whose manager has none yet (or the .env account if there is nothing else)
            owners_with_cars = {v.owner_id for v in vehicles}
            for acc in accounts:
                if acc.user_id not in owners_with_cars:
                    _LOGGER.info("Auto-discovering vehicles of the Ebro account of user %s...", acc.user_id)
                    try:                                            # one account the cloud refuses must not stop the start-up
                        await self.discover_vehicles(account=acc)
                    except Exception:                               # noqa: BLE001
                        _LOGGER.exception("Discovering the cars of user %s at start-up failed", acc.user_id)
            if not accounts and not vehicles and settings.EBRO_PHONE and settings.EBRO_PASSWORD:
                _LOGGER.info("Auto-discovering vehicles from the environment's Ebro account...")
                await self.discover_vehicles(account=None)

    @staticmethod
    async def _backfill_reported_keys(session: AsyncSession, vehicle: Vehicle, days: int = 30, limit: int = 3000) -> None:
        """Adds to `reported_keys` the raw keys found in the car's stored readings. The list is built read by read, and some keys
        only come in some states (`remainChargeTime` only while charging): a car that has not charged since the list began looked
        like one that never sends it (09-11-2026, an S900 charged every day). The history already knows better."""
        # Once per car: since 09-11-2026 each reading adds its keys, so this repair only fills the gap of cars from before. Run on
        # every start it read up to 3,000 readings (~5 MB) per car, ~200 MB for 41 cars, each restart (operations audit A4)
        mark = f"reported_keys_backfilled.{vehicle.vin}"[:64]
        if await session.get(AppSetting, mark) is not None:
            return
        session.add(AppSetting(key=mark, value=utcnow().isoformat()))
        since = utcnow() - datetime.timedelta(days=days)
        rows = (await session.execute(select(TelemetrySnapshot.raw_data).where(TelemetrySnapshot.vin == vehicle.vin, TelemetrySnapshot.timestamp >= since)
                                      .order_by(TelemetrySnapshot.timestamp.desc()).limit(limit))).scalars().all()
        seen = set(vehicle.reported_keys or [])
        fresh = {k for raw in rows if isinstance(raw, dict) for k in raw if isinstance(k, str)} - seen
        if fresh and len(seen) < MAX_REPORTED_KEYS:
            vehicle.reported_keys = sorted(seen | fresh)[:MAX_REPORTED_KEYS]
            _LOGGER.info("Reported keys of %s completed from its readings: %d added", vehicle.vin[-6:], len(fresh))

    async def discover_vehicles(self, account: Optional[EbroAccount] = None, strict: bool = False) -> List[Vehicle]:
        """Discovers the vehicles linked to the account. With the session the account already holds when it still works (Chery
        may keep one session per account, unverified: a password login could throw the official app out, so it is the last resort); otherwise it
        logs in with the stored password. `strict` raises `LoginFailed` instead of returning an empty list, so a request made
        by the manager can tell «no new car» from «the cloud refuses the password» (09-11-2026: a manager whose password the
        cloud rejected pressed «Sincronizar» twice and was told there were none)."""
        # In steps (structure audit M1: this was one function of 120 lines): whose credentials, the cars listed with the stored
        # session or else with the password, and their registration
        creds = await self._discovery_credentials(account)
        if creds is None:
            return []
        account, phone, password, area_code, acc_user_id, session_path = creds

        owner_for_skip = acc_user_id
        if owner_for_skip is None:
            async with async_session_factory() as session:
                owner_for_skip = await first_manager_id(session)

        skip = await foreign_vins(owner_for_skip)
        v_list: Optional[List[dict]] = None
        if account is not None:
            # A brand that takes its channel and country from its cloud (Chery): read them again if the account has none stored
            try:
                await ensure_account_env(account)
            except cloud_brand.DefaultEnvError as e:
                _LOGGER.warning("The cloud of the account of user %s gave no channel and country: %s", acc_user_id, str(e)[:120])
                if strict:
                    raise LoginFailed("defaultEnv", rejected=False) from e
                return []
            v_list = await self._list_with_stored_session(account, session_path, skip, acc_user_id)
        if v_list is None:
            v_list = await self._list_with_password(account, phone, password, area_code, acc_user_id, session_path, skip, strict)
            if v_list is None:
                return []

        discovered = await self._register_discovered(v_list, acc_user_id, getattr(account, "brand", None))
        await self.bind_sessions()                              # the new cars read the account's session from the start
        # what each car may do, as its cloud says: read now, beside the request (services/vehicle_permissions.py)
        vehicle_permissions.refresh_soon(self, [v.vin for v in discovered])
        return discovered

    @staticmethod
    async def _discovery_credentials(account: Optional[EbroAccount]) -> Optional[tuple]:
        """(account, phone, password, area code, its manager, its session file): the account given, or the first active one, or
        the environment's; None when there is nothing to sign in with."""
        phone = None
        password = None
        area_code = "34"

        acc_user_id = None
        if account is None:
            async with async_session_factory() as session:
                acc_stmt = select(EbroAccount).where(EbroAccount.is_active == True)
                account = (await session.execute(acc_stmt)).scalars().first()
        session_path: Optional[str] = None                   # the account's session, shared by its cars (ebro_sessions.py)
        if account is not None:
            phone = account.login_id                     # the phone, or the e-mail of an account that signs in by e-mail
            password = account.password
            area_code = account.area_code or "34"
            acc_user_id = account.user_id
            session_path = account_session_path(account.id)

        if not phone or not password:
            phone = settings.EBRO_PHONE
            password = settings.EBRO_PASSWORD
            area_code = settings.EBRO_AREA_CODE

        if not phone or not password:
            _LOGGER.info("No Ebro account linked yet. Waiting for a login in the web interface.")
            return None
        return account, phone, password, area_code, acc_user_id, session_path

    async def _list_with_stored_session(self, account: EbroAccount, session_path: str, skip, acc_user_id: Optional[int]) -> Optional[List[dict]]:
        """The account's cars with the session they already share, when it still opens (no password login: it might close the
        official app's). None when it does not."""
        loop = asyncio.get_running_loop()
        v_list: Optional[List[dict]] = None
        # The session the account's cars already share, when it still opens: no password login (it might close the official app's)
        await loop.run_in_executor(None, materialize_account_session, account.id, account.token_data, account.token_saved_at,
                                   account.last_login)
        if os.path.exists(session_path) and not self.session_lost(account.id, account.last_login):
            try:
                async with self.session_cloud_lock(session_path):
                    v_list = await loop.run_in_executor(CLOUD_EXECUTOR, cloud_brand.with_account_env(fetch_account_vehicles, account),
                                                       None, skip, session_path, account.brand, account.area_code)
            except Exception as e:                        # noqa: BLE001 — a dead session: the password decides below
                _LOGGER.info("The stored Ebro session of user %s could not list the cars (%s): logging in again", acc_user_id, type(e).__name__)
                v_list = None
        return v_list

    async def _list_with_password(self, account: Optional[EbroAccount], phone: str, password: str, area_code: str,
                                  acc_user_id: Optional[int], session_path: Optional[str], skip, strict: bool) -> Optional[List[dict]]:
        """The account's cars after a password login (its new session kept). None when the login failed and the discovery stops
        there; with `strict`, `LoginFailed` instead."""
        brand = account.brand if account is not None else None          # the server's own `.env` account is an Ebro one
        # by e-mail only when these are the account's own credentials (not the `.env` ones it fell back to)
        login_type = account.login_type if account is not None and phone == account.login_id else "phone"

        def _do_login():
            token_resp = cloud_brand.login_with_password(brand, phone, password, area_code, login_type)
            return token_resp

        loop = asyncio.get_running_loop()
        try:
            token_data = await loop.run_in_executor(CLOUD_EXECUTOR, _do_login)
        except RuntimeError as e:
            # The cloud answered and said no: a manager's wrong or changed password, not a failure of EVbro
            who = f"of user {acc_user_id}" if acc_user_id is not None else "of the environment"
            _LOGGER.warning("The Ebro cloud rejected the password of the account %s: %s", who, without_secrets(str(e)),
                            extra={"telemetry": False})
            if strict and account is not None:
                self._session_lost[account.id] = account.last_login
            if strict:
                raise LoginFailed(without_secrets(str(e)), rejected=True) from e
            return None
        except Exception as e:                            # noqa: BLE001 — network or cryptography: the text may name hosts, it stays in the log
            _LOGGER.warning("Could not log in to Ebro: %s", type(e).__name__)
            if strict:
                raise LoginFailed(type(e).__name__, rejected=False) from e
            return None

        if not token_data or "access_token" not in token_data:
            # Only the shape of the answer: it may carry partial tokens or account details that do not belong in the log.
            _LOGGER.error("Invalid login answer (keys: %s)", sorted(token_data) if isinstance(token_data, dict) else type(token_data).__name__)
            if strict:
                raise LoginFailed("invalid answer", rejected=True)
            return None

        try:
            async with self.session_cloud_lock(session_path):
                v_list = await loop.run_in_executor(CLOUD_EXECUTOR, cloud_brand.with_account_env(fetch_account_vehicles, account),
                                                    token_data, skip, session_path, brand, area_code)
        except Exception as e:                            # noqa: BLE001
            _LOGGER.error(f"Error fetching the vehicle list: {e}")
            v_list = []
        if account is not None:
            # The copy kept in the account: it only seeds the session file if that file is ever lost
            async with async_session_factory() as session:
                acc = await session.get(EbroAccount, account.id)
                if acc is not None:
                    acc.token_data = token_data
                    acc.last_login = utcnow()
                    await session.commit()
            self._session_lost.pop(account.id, None)

        return v_list

    async def _register_discovered(self, v_list: List[dict], acc_user_id: Optional[int], account_brand: Optional[str] = None) -> List[Vehicle]:
        """Registers the listed cars for the account's manager (or the server's first one) and prepares their contexts."""
        async with async_session_factory() as session:
            owner_id = acc_user_id or await first_manager_id(session)          # the manager that connected the account owns its cars
            registered = await vehicle_registration.register_account_vehicles(session, v_list, owner_id, account_brand)
            await session.commit()
        discovered = [r.vehicle for r in registered]
        for vehicle in discovered:
            # The rows are already committed: one car whose context cannot be built (its data folder, say) must not leave the
            # others without theirs nor the caller with an error (structure audit M11); the poll builds it again on first use
            try:
                self._get_or_create_ctx(vehicle.vin)
            except Exception:                               # noqa: BLE001
                _LOGGER.exception("Could not prepare the context of %s", vehicle.vin[-6:])

        return discovered

    async def poll_vehicle(self, vin: str, force: bool = False) -> Optional[Dict]:
        """One telemetry read of a vehicle: it joins a read already running, reuses one answered less than
        POLL_COALESCE_SECONDS ago, and otherwise asks the cloud (`_poll_vehicle`). Whatever the outcome, the time of the
        attempt is kept: a car whose reads fail is retried at its adaptive interval, not at every turn of the loop. A car deleted a
        moment ago is not read (D4)."""
        if vehicle_runtime.forgotten(vin):
            return None
        car = vehicle_runtime.of(vin)
        mem = car.poll
        running = mem.inflight
        if running is not None:
            return self._unless_forgotten(vin, car, await asyncio.shield(running))
        last = mem.last_poll_at
        if last is not None and (utcnow() - last).total_seconds() < POLL_COALESCE_SECONDS:
            return mem.latest
        task = spawn(self._poll_vehicle(vin, force))    # its automatic orders are EVbro's, whoever asked for the read (S5)
        mem.inflight = task
        try:
            result = await task
        finally:
            # on the car's memory as it was when the read began: a car deleted meanwhile is not brought back by its last read
            mem.inflight = None
            mem.last_poll_at = utcnow()
        return self._unless_forgotten(vin, car, result)

    @staticmethod
    def _unless_forgotten(vin: str, car: vehicle_runtime.VehicleRuntime, result: Optional[Dict]) -> Optional[Dict]:
        """The answer of a read, or None when the car was deleted while it ran (its object is no longer the car's): whoever waited
        for it gets «nothing», never the reading of a car that is gone nor an error (data review of 01-12-2026, D1)."""
        return result if vehicle_runtime.known(vin) is car else None

    async def _poll_vehicle(self, vin: str, force: bool = False, _retry: bool = True,
                            _car: Optional[vehicle_runtime.VehicleRuntime] = None) -> Optional[Dict]:
        """Asks the cloud, saves the snapshot and runs the detectors. Always through `poll_vehicle`. Each step is a method of its own
        (structure audit M1: this was one function of 190 lines): ask the cloud, judge its answer, normalise, store, tell.

        The read belongs to the car's object as it is when the read starts (`_car`: the same one when the read asks again). A car
        deleted while the cloud answers and registered again before it does (a «Sincronizar», or another manager's account that
        lists it) is another car with the same VIN: the answer, made with the previous owner's session, was stored on the new car
        and went through its detectors, next to the new car's own first read (audit of 01-12-2026, N8). The answer of a read whose
        car is no longer that object is dropped."""
        if vehicle_runtime.forgotten(vin):
            return None                                       # deleted between the request and this start (D4)
        car = _car
        if car is None:
            car = vehicle_runtime.of(vin)
        elif vehicle_runtime.known(vin) is not car:
            return None                                       # ...and registered again while this read waited to ask again (N8)
        asked = await self._ask_cloud(vin, force)
        if vehicle_runtime.known(vin) is not car:
            return None                                       # deleted while the cloud answered: nothing of it is kept
        if asked is None:
            return None
        res, raw_data = asked
        if isinstance(res, dict) and res.get("ok") is False and res.get("reason") == "exception":
            token_path = str(self._get_or_create_ctx(vin).token_path)
            if token_path in str(res.get("error") or "") and not os.path.exists(token_path):
                # The car has no session file at all (its account's session was removed: 12-12-2026, a manager pressed
                # «Actualizar» between two refused passwords while reconnecting the account). The probe fails opening it, before
                # asking the cloud anything: that is a car without a session, not a failure of the code nor a cloud that does not
                # answer. It went to the log as «exception ([Errno 2] No such file…)», to the project's console as a fault and to
                # the browser as a 502. Only that failure: any other one with the file missing stays what it is.
                res = dict(res, reason="no_usertoken")
        self._note_cloud_health(vin, res)

        failed = isinstance(res, dict) and res.get("ok") is False and res.get("reason") != "cooldown"
        if failed and _retry and res.get("reason") == "exception" and any(m in str(res.get("error") or "") for m in _UNSENT_MARKERS):
            # The question never left (no DNS, no connection: every restart of the server left one or two of these): once more
            cloud_usage.count(cloud_usage.READ_FAILED)
            _LOGGER.info("Read of %s could not reach the cloud (%s): trying once more", vin[-6:], read_failure_group(res))
            await asyncio.sleep(UNSENT_RETRY_SECONDS)
            return await self._poll_vehicle(vin, force=True, _retry=False, _car=car)

        if isinstance(res, dict) and res.get("ok") is False and res.get("reason") == "no_usertoken" and _retry:
            # The session is dead and the refresh token did not bring it back: sign in again with the stored password and retry once
            if await self._recover_session(vin):
                cloud_usage.count(cloud_usage.READ_FAILED)
                return await self._poll_vehicle(vin, force=True, _retry=False, _car=car)
        if failed:
            self._log_failed_read(vin, res)
        if not (isinstance(res, dict) and res.get("reason") in ("no_usertoken", "cooldown")):
            if self._mem(vin).session_paused is not None:
                self._mem(vin).session_paused = None
                _LOGGER.info("Reads of %s resumed: the Ebro session works again", vin[-6:])

        # With no real-time data (e.g. the car is asleep), use the probe's "rich" summary.
        # Coordinates do NOT travel in the result of `probe_once` (see core/probe.py):
        # raw data only arrives through the `on_data` callback of `_ask_cloud`.
        if not raw_data and isinstance(res, dict):
            raw_data = res.get("rich", {})

        cloud_codes = res.get("codes") if isinstance(res, dict) else None
        if not raw_data:
            self._count_empty_read(vin, res, failed, cloud_codes)
            return None
        usage_reports.count_poll("ok")
        cloud_usage.count(cloud_usage.READ_OK)

        # Normalise the telemetry
        # The MQTT push wins over the poll when both carry the same key: the poll sometimes returns
        # a cloud snapshot older than the car's last event.
        telemetry = parse_telemetry_data(raw_data, None, CarEventHub.get_instance().fields_for(vin))
        # Mid-charge, a read without the realtime answer would look like «plugged, not charging»: it would raise a false alert and
        # stretch the next read to the plugged interval, splitting the charge. It is dropped and the next read comes on time.
        if lacks_charge_data(telemetry):
            _LOGGER.info("Read of %s without charge data, cloud codes (realtime, location, trips): %s", vin[-6:], cloud_codes)
            if ChargeDetector.has_active_charge(vin):
                return self._mem(vin).latest
        self._note_missing_position(vin, telemetry, res)
        telemetry = without_filler_temperatures(frozen_offline(telemetry, utcnow()))
        shown = self._with_last_ranges(vin, telemetry)
        self._mem(vin).latest = shown

        stored = await self._store_reading(vin, telemetry)     # the snapshot keeps what this read brought, gaps included
        if stored is None:
            return shown                                      # a car no longer in the database: the reading stays in memory only
        vehicle, publish_mqtt = stored
        await self._fan_out(vin, shown, vehicle, publish_mqtt)
        return shown

    def _with_last_ranges(self, vin: str, telemetry: Dict) -> Dict:
        """A read that came without the petrol range (`mileageSurplus`) keeps the last one known while the tank has not changed, for
        the screens and Home Assistant. On 30-11-2026 one read without it, followed by an hour with the account's Ebro session
        expired, left a car's Inicio without its petrol kilometres and its total range. The same dict when there is nothing to fill."""
        if telemetry.get("fuel_range_km") is not None:
            return telemetry
        previous = self._mem(vin).latest or {}
        last = previous.get("fuel_range_km")
        if last is None or (telemetry.get("fuel_level") is not None and previous.get("fuel_level") is not None
                            and telemetry.get("fuel_level") != previous.get("fuel_level")):
            return telemetry
        shown = dict(telemetry, fuel_range_km=last)
        electric = telemetry.get("electric_range_km")
        shown["total_range_km"] = round(electric + last, 1) if electric is not None else previous.get("total_range_km")
        return shown

    async def _ask_cloud(self, vin: str, force: bool) -> Optional[tuple]:
        """One probe of the car in the cloud, under the account's lock: (the probe's result, the raw data it brought). None when the
        probe itself raised (counted and logged here)."""
        ctx = self._get_or_create_ctx(vin)
        loop = asyncio.get_running_loop()

        def _probe():
            captured_data = {}
            def _on_data(d):
                captured_data.update(d)

            res = probe_once(ctx, lambda m: None, force=force, on_data=_on_data)
            return res, captured_data

        try:
            async with self.cloud_lock(vin):
                return await loop.run_in_executor(CLOUD_EXECUTOR, _probe)
        except Exception as e:
            usage_reports.count_poll("error")
            cloud_usage.count(cloud_usage.READ_FAILED)
            _LOGGER.error(f"Exception polling {vin}: {e}", exc_info=True)
            return None

    def _note_cloud_health(self, vin: str, res: Any) -> None:
        """Whether the cloud answered at all, for the notice of an outage (services/cloud_health.py). A rejected session, a read
        held back by the cooldown or one that found the car busy say nothing either way about the cloud. The last read of a car
        deleted meanwhile does not count it again among the failed ones (D4)."""
        if vehicle_runtime.forgotten(vin):
            return
        if isinstance(res, dict) and res.get("ok") is False:
            if res.get("reason") == "exception":
                self._cloud_changed(cloud_health.unanswered(vin, len(self._cars_with("ctx"))))
        else:
            self._cloud_changed(cloud_health.answered())

    def _log_failed_read(self, vin: str, res: Dict) -> None:
        """Says in the log why a read brought nothing; a dead session also pauses the car's reads (`_pause_reads`)."""
        # With the probe's error text: «exception» alone left 194 reports in the project's console impossible to diagnose
        detail = f" ({without_secrets(str(res.get('error')))[:200]})" if res.get("error") else ""
        group = read_failure_group(res)
        # A session the cloud keeps closing is the account's (its owner signed in elsewhere, e.g. the official app) and a
        # network failure is the server's connection: both stay in the local log but are not reported as faults of the code
        extra = {"telemetry_group": group, "telemetry": group not in UNREPORTED_READ_GROUPS}
        # Without a session every read fails the same way: the loop stops reading the car until there is a new one, and it is
        # said once (16-11-2026: 276 identical lines, and as many requests to the cloud, in five hours for one car)
        first = self._pause_reads(vin) if group == "session" else True
        pause = "; reads paused until there is a new session" if group == "session" else ""
        _LOGGER.log(logging.WARNING if first else logging.DEBUG, "Read of %s brought no data: %s%s%s", vin[-6:],
                    res.get("reason"), detail, pause, extra=extra)

    @staticmethod
    def _count_empty_read(vin: str, res: Any, failed: bool, cloud_codes: Any) -> None:
        """A read that brought no data, in the project's report and in the cloud usage."""
        usage_reports.count_poll("empty")
        if failed:
            cloud_usage.count(cloud_usage.READ_FAILED)
        elif not (isinstance(res, dict) and res.get("reason") == "cooldown"):     # a read held back by the cooldown asked nothing
            cloud_usage.count(cloud_usage.READ_EMPTY)
        if cloud_codes:
            _LOGGER.info("Read of %s came back empty, cloud codes (realtime, location, trips): %s", vin[-6:], cloud_codes)

    def _note_missing_position(self, vin: str, telemetry: Dict, res: Any) -> None:
        """Telemetry without a position: say what the location endpoint answered, once per change (two S800 never got one,
        08-11-2026, and the reason was nowhere to be read)."""
        if telemetry.get("latitude") is None and isinstance(res, dict) and res.get("got_realtime"):
            code = res.get("location_code")
            if self._mem(vin).location_code != code:
                self._mem(vin).location_code = code
                _LOGGER.info("Read of %s without a position: the location endpoint answered %s (%s)", vin[-6:], code, codes.meaning(code))

    async def _store_reading(self, vin: str, telemetry: Dict) -> Optional[tuple]:
        """Saves the reading and runs the detectors and the alerts, in one transaction. Returns (the car, whether the server's
        own MQTT broker publishes it), or None when the car is no longer in the database."""
        async with async_session_factory() as session:
            v = await session.execute(select(Vehicle).where(Vehicle.vin == vin))
            vehicle = v.scalar_one_or_none()
            if not vehicle:
                return None

            self._update_car_from_reading(vehicle, telemetry)
            # Record the snapshot
            snap = TelemetrySnapshot(vin=vin, **snapshot_fields(telemetry))
            session.add(snap)

            # Process trips and charges
            await TripDetector.process_snapshot(session, vehicle, telemetry)
            closed_charge = await ChargeDetector.process_snapshot(session, vehicle, telemetry)     # the session this reading ended, if any
            await RefuelDetector.process_snapshot(session, vehicle, telemetry)

            # Check and fire mobile push alerts (geofences, maintenance, charging, security). After the detectors, in the same
            # transaction: the charge notices take the place, the duration and the energy from the session just opened or closed.
            await self._check_and_dispatch_alerts(session, vehicle, telemetry, closed_charge=closed_charge)

            # The server's MQTT broker belongs to whoever runs the server: by default only their own cars are published there
            # (positions and state of other managers' cars never leave their accounts). See MQTT_PUBLISH_SCOPE.
            publish_mqtt = settings.MQTT_ENABLED and (settings.MQTT_PUBLISH_SCOPE == "all" or vehicle.owner_id == await first_manager_id(session))

            await session.commit()
        return vehicle, publish_mqtt

    @staticmethod
    def _update_car_from_reading(vehicle: Vehicle, telemetry: Dict) -> None:
        """The car's own row: the raw keys it has ever sent and the quick fields the lists show."""
        # The raw keys this car has ever sent: the interface and the Home Assistant discovery show it only what it can report
        # (the models differ; docs/ebro-protocol.md, «Qué manda cada modelo»)
        seen = set(vehicle.reported_keys or [])
        fresh = {k for k in (telemetry.get("raw_data") or {}) if isinstance(k, str)} - seen
        if fresh and len(seen) < MAX_REPORTED_KEYS:
            vehicle.reported_keys = sorted(seen | fresh)[:MAX_REPORTED_KEYS]

        # Update the quick fields on the vehicle
        vehicle.state = telemetry["state"]
        vehicle.last_seen = utcnow()
        if telemetry.get("battery_level") is not None:
            vehicle.battery_level = telemetry["battery_level"]
        if telemetry.get("electric_range_km") is not None:
            vehicle.electric_range_km = telemetry["electric_range_km"]
        if telemetry.get("total_range_km") is not None:
            vehicle.total_range_km = telemetry["total_range_km"]
        if telemetry.get("odometer_km") is not None:
            vehicle.odometer = telemetry["odometer_km"]
        if telemetry.get("latitude") is not None:
            vehicle.latitude = telemetry["latitude"]
            vehicle.longitude = telemetry["longitude"]

    async def _fan_out(self, vin: str, telemetry: Dict, vehicle: Vehicle, publish_mqtt: bool) -> None:
        """What follows a stored reading, outside its transaction: the charge control, the watches and everyone who listens."""
        # Charge control: battery target, pauses and their renewal
        await ChargeManager.get_instance().on_snapshot(vin, telemetry)
        await self._watch_frozen_position(vin, telemetry)
        self._watch_charge_start(vin, telemetry)

        # Publish to MQTT if enabled
        if publish_mqtt:
            MqttPublisher.publish_telemetry(vin, telemetry, vehicle)
        MqttHub.get_instance().publish(vehicle.owner_id, vin, telemetry, vehicle)      # the owner's own broker, if they linked one
        # Notify the web UI's WebSockets
        self.broadcast_telemetry(vin, telemetry)
        # The car's own messages in the cloud's inbox (alarm, 12 V battery, people inside): read with the session this read used
        car_messages.after_read(self, vin)

    def _calculate_sleep_seconds(self, state: str, telemetry: Optional[Dict] = None) -> int:
        """Picks the dynamic poll interval from the vehicle's state."""
        if state in ("driving", "ready"):
            speed = (telemetry or {}).get("speed_kmh", 0.0)
            if speed and speed > 1.0:
                return max(15, settings.POLL_INTERVAL_DRIVING_MIN * 60)
            else:
                return max(30, settings.POLL_INTERVAL_DRIVING_IDLE_MIN * 60)
        elif state == "charging":
            return max(30, settings.POLL_INTERVAL_CHARGING_MIN * 60)
        elif state == "plugged":
            return max(60, settings.POLL_INTERVAL_PLUGGED_MIN * 60)
        elif state == "parked":
            if settings.POLL_INTERVAL_PARKED_MIN <= 0:
                return 3600
            return settings.POLL_INTERVAL_PARKED_MIN * 60
        else:  # asleep / offline
            return 3600

    def get_polling_status(self) -> Dict:
        """The poll intervals and how many cars are in each state. For the admin console, which must not see whose cars there are:
        it used to list every VIN with its state and last reading (security audit of 27-11-2026, B1)."""
        by_state: Dict[str, int] = {}
        for vin in self._cars_with("ctx"):
            state = (self.get_latest(vin) or {}).get("state", "parked")
            by_state[state] = by_state.get(state, 0) + 1
        return {
            "poll_interval_parked_min": settings.POLL_INTERVAL_PARKED_MIN,
            "poll_interval_plugged_min": settings.POLL_INTERVAL_PLUGGED_MIN,
            "poll_interval_charging_min": settings.POLL_INTERVAL_CHARGING_MIN,
            "poll_interval_driving_min": settings.POLL_INTERVAL_DRIVING_MIN,
            "poll_interval_driving_idle_min": settings.POLL_INTERVAL_DRIVING_IDLE_MIN,
            "vehicles_polled": sum(by_state.values()),
            "vehicles_by_state": by_state,
        }

    def update_polling_intervals(
        self,
        parked_min: Optional[int] = None,
        plugged_min: Optional[int] = None,
        charging_min: Optional[int] = None,
        driving_min: Optional[int] = None,
        driving_idle_min: Optional[int] = None,
    ) -> Dict:
        """Updates the poll intervals in memory and in the settings."""
        if parked_min is not None:
            settings.POLL_INTERVAL_PARKED_MIN = max(0, parked_min)
        if plugged_min is not None:
            settings.POLL_INTERVAL_PLUGGED_MIN = max(1, plugged_min)
        if charging_min is not None:
            settings.POLL_INTERVAL_CHARGING_MIN = max(1, charging_min)
        if driving_min is not None:
            settings.POLL_INTERVAL_DRIVING_MIN = max(1, driving_min)
        if driving_idle_min is not None:
            settings.POLL_INTERVAL_DRIVING_IDLE_MIN = max(1, driving_idle_min)

        _LOGGER.info(
            f"Adaptive poll intervals updated: Parked={settings.POLL_INTERVAL_PARKED_MIN}m, "
            f"Plugged={settings.POLL_INTERVAL_PLUGGED_MIN}m, Charging={settings.POLL_INTERVAL_CHARGING_MIN}m, "
            f"Driving={settings.POLL_INTERVAL_DRIVING_MIN}m, Idle={settings.POLL_INTERVAL_DRIVING_IDLE_MIN}m"
        )
        return self.get_polling_status()

    async def _poller_loop(self) -> None:
        """Main adaptive, continuous polling loop."""
        _LOGGER.info("Starting the EVbro smart polling loop...")
        VehiclePoller.loop_heartbeat = utcnow()                # the first pass has its own time to finish
        while self._running:
            try:
                if startup_pieces.is_failed("initialize"):
                    raise _SkipPass()                         # retried by the periodic job below; see INITIALIZE_RETRY_S
                await self.bind_sessions()                    # a connected, changed or new account takes effect on the next pass
                async with async_session_factory() as session:
                    # the four columns this pass reads, not the whole rows (60 columns and up to 300 reported keys each), every 10 s
                    # (performance audit B6)
                    vehicles = (await session.execute(select(Vehicle).options(load_only(Vehicle.vin, Vehicle.owner_id, Vehicle.is_manual,
                                                                                         Vehicle.state))
                                                      .where(Vehicle.is_manual.is_(False)))).scalars().all()
                    connected = await connected_owner_ids(session)
                    lost = await self.lost_owner_ids(session)
                    stored_states = {v.vin: v.state for v in vehicles if pollable(v, connected, lost)}
                    VehiclePoller.pollable_vins = set(stored_states)        # for /health/ready: the cars whose readings should arrive
                    owners = {v.vin: v.owner_id for v in vehicles}
                    account_of = {uid: acc_id for (acc_id, uid) in (await session.execute(     # the newest account of a manager wins
                        select(EbroAccount.id, EbroAccount.user_id).where(EbroAccount.is_active == True).order_by(EbroAccount.id))).all()}
                    for v in vehicles:
                        if v.vin not in stored_states and not self._mem(v.vin).unpolled_logged:
                            # A disconnected account: its token is dead and the cloud would only say so every hour (seen on a real install, 2026-11-08)
                            if v.owner_id in lost:
                                _LOGGER.info("Vehicle %s is not polled: the Ebro cloud rejected its manager's account; it has to be reconnected", v.vin[-6:])
                            else:
                                _LOGGER.info("Vehicle %s is not polled: its manager has no connected Ebro account", v.vin[-6:])
                            self._mem(v.vin).unpolled_logged = True
                        elif v.vin in stored_states:
                            self._mem(v.vin).unpolled_logged = False

                due = []
                for vin, stored_state in stored_states.items():
                    if self.reads_paused(vin, account_of.get(owners.get(vin))):
                        continue                              # its session is dead: asking again would only get another «no»
                    latest = self.get_latest(vin) or {}
                    # After a restart nothing is in memory: a car left plugged in stays on the plugged interval while the
                    # reads come back empty (05-11-2026: read hourly as «parked», a charge went unseen for 2.5 hours)
                    current_state = latest.get("state") or ("plugged" if stored_state in ("plugged", "charging") else "parked")
                    last_poll = self._mem(vin).last_poll_at
                    now = utcnow()

                    interval = self._calculate_sleep_seconds(current_state, latest)
                    if ChargeManager.get_instance().wants_fast_poll(vin):
                        interval = min(interval, self.hold_poll_seconds(vin))     # paused at the target: learn early that it gets plugged in
                    if TripDetector.has_open_trip(vin):
                        interval = min(interval, OPEN_TRIP_POLL_SECONDS)     # open trip: close it soon after parking

                    if last_poll is None or (now - last_poll).total_seconds() >= interval:
                        _LOGGER.info(
                            f"Adaptive poll for {vin[-6:]}: state '{current_state}', interval {interval}s"
                        )
                        due.append(vin)
                    elif current_state != "charging" and ChargeManager.get_instance().schedule_read_due(vin, last_poll, now):
                        _LOGGER.info("Poll for %s: its charge schedule has just opened", vin[-6:])
                        due.append(vin)

                # Due cars are polled together (at most POLL_CONCURRENCY): a slow one does not delay the rest.
                # force=True on scheduled polls to get past the opportunistic-read cooldown.
                if due:
                    await asyncio.gather(*(self._poll_limited(vin) for vin in due))

            except asyncio.CancelledError:
                if self._cancelled_for_real():
                    break                                     # the server is stopping (`stop`)
                # Someone else's cancellation that reached this pass (a read cancelled under it): it must not end the reads of every
                # car (data review of 01-12-2026, D1: deleting a car mid-read did)
                _LOGGER.error("A cancellation not aimed at the polling loop reached it; the loop goes on")
            except _SkipPass:
                pass
            except Exception:                                 # noqa: BLE001 — with its trace: it used to say only the message
                _LOGGER.exception("Error in a polling iteration")

            # The periodic jobs ride on this loop (services/poller_jobs.py): each one on its own, so a failure costs that job
            # one turn and never ends the loop.
            await self.periodic.run_due()
            VehiclePoller.loop_heartbeat = utcnow()
            await asyncio.sleep(10)

    async def _poll_limited(self, vin: str) -> None:
        """One scheduled read, holding a slot of the shared fan-out limit; an error in one car never stops the pass."""
        if self._poll_semaphore is None:
            self._poll_semaphore = asyncio.Semaphore(POLL_CONCURRENCY)
        async with self._poll_semaphore:
            try:
                await self.poll_vehicle(vin, force=True)
            except asyncio.CancelledError:
                if self._cancelled_for_real():
                    raise                                     # the loop itself is being stopped
                # the read this pass waited for was cancelled by someone else: the other cars of the pass go on (D1)
                _LOGGER.warning("Read of %s was cancelled from outside the loop; the pass goes on", vin[-6:])
            except Exception as e:                            # noqa: BLE001 — logged; the other cars of the pass go on
                _LOGGER.error(f"Error polling {vin}: {e}")

    @staticmethod
    def _cancelled_for_real() -> bool:
        """Whether the task running now is itself being cancelled (a stop), as opposed to having received the CancelledError of
        something it was waiting for."""
        task = asyncio.current_task()
        return task is None or task.cancelling() > 0

    async def _accounts_without_session(self, session: AsyncSession) -> int:
        """Managers whose Ebro account has no working session: the cloud rejected its password (`_session_lost`) or the last read
        of one of their cars found the session dead (`PollState.session_paused`). For the operator's notice (operations audit A8)."""
        owners: Set[Optional[int]] = set()
        if self._session_lost:
            owners |= {uid for (uid,) in (await session.execute(
                select(EbroAccount.user_id).where(EbroAccount.id.in_(list(self._session_lost))))).all()}
        paused = self._cars_with("session_paused")
        if paused:
            owners |= {uid for (uid,) in (await session.execute(
                select(Vehicle.owner_id).where(Vehicle.vin.in_(paused)))).all()}
        owners.discard(None)
        return len(owners)

    async def start(self) -> None:
        """Starts the polling loop, always. Each secondary piece starts inside its own guard (operations audit A4): one failing
        is logged with its trace, retried every few minutes from the loop's periodic jobs and told to the operator
        (`startup_pieces`), and never keeps the loop from starting, as it used to."""
        if self._running:
            return
        self._running = True
        await startup_pieces.run("initialize", self.initialize, retry_s=INITIALIZE_RETRY_S)
        MqttPublisher.configure(self._order_from_outside, lambda vin: self.poll_vehicle(vin, force=True))   # orders and refresh from Home Assistant
        await startup_pieces.run("mqtt_publisher", MqttPublisher.start, MqttPublisher.stop)
        hub = MqttHub.get_instance()
        hub.configure(self._order_from_outside, lambda vin: self.poll_vehicle(vin, force=True))
        await startup_pieces.run("mqtt_hub", hub.start, hub.stop)
        await startup_pieces.run("charge_manager", ChargeManager.get_instance().warm_up)
        # once per database, before the loop closes new charges: the charges stored before 16-12-2026 put right
        await startup_pieces.run("charge_repair", lambda: charge_repair.run_once(async_session_factory))
        car_events = CarEventHub.get_instance()
        await startup_pieces.run("car_events", lambda: car_events.start(self), car_events.stop)
        self._task = asyncio.create_task(self._poller_loop())

    @classmethod
    def begin_stopping(cls) -> None:
        """From now on new orders are refused (see `stopping`). Only sets a flag: it is called from a signal handler."""
        cls.stopping = True

    async def _order_from_outside(self, vin: str, command_key: str, params: Optional[Dict], origin: str) -> Dict:
        """An order from Home Assistant (MQTT): refused while the server stops, like the ones from the web (operations audit A7)."""
        if VehiclePoller.stopping:
            return {"success": False, "reason": "restarting", "message": RESTARTING_TEXT}
        return await self.execute_internal(vin, command_key, params, origin)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        # The charge manager's pending checks are cancelled and noted, to be done after the start (operations audit A7)
        try:
            await ChargeManager.get_instance().shutdown()
        except Exception:                                     # noqa: BLE001 — stopping must go on
            _LOGGER.exception("The charge manager did not stop cleanly")
        try:
            await cloud_usage.flush(force=True)
        except Exception as e:                                # noqa: BLE001 — only a counter
            _LOGGER.debug("Could not write the cloud usage counter: %s", e)
        await CarEventHub.get_instance().stop()
        await MqttPublisher.stop()
        await MqttHub.get_instance().stop()
