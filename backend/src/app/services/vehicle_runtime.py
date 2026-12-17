"""What the server remembers about each car between readings: one `VehicleRuntime` per car (structure audit A2, step 3).

That memory used to be some fifty dictionaries and sets keyed by VIN in seven modules, and forgetting a deleted car meant every
module clearing its own (three hand-written lists did it, and all three missed some). Now each car has one object, with one
section per module that keeps something about it; the modules keep their logic and read and write their section here:

- `poll`: the poller (services/poller.py and its mixins): the protocol context, the latest reading, the marks of the alerts…
- `trip`: the trip detector (services/trip_detector.py)
- `charge`: the charge detector (services/charge_detector.py)
- `refuel`: the refuel detector (services/refuel_detector.py)
- `gps`: the trips built from a Traccar server (services/gps_positions.py)
- `plan`: the charge manager (services/charge_manager.py)

A new datum about a car is a new field of its section, with the value that means «nothing known» as its default. Forgetting a car
(`forget`, from services/tenant.py) drops its object, so a car deleted and registered again starts from nothing; `reset_state`
forgets every car, as a restart of the process does (the tests start each one from there). `of` creates the object on first use;
`peek` only reads, so the questions the loop asks about every car on every pass do not bring a deleted car back (an object left
empty is the same as none: every field holds its «nothing known»).

What stays out on purpose, each in its own module: what belongs to an Ebro ACCOUNT and is shared by its cars (its session locks,
the stop after a rejected password, the attempts to sign in again, the PIN lockouts), the outage episode of the Ebro cloud
(services/cloud_health.py) and what belongs to a connection (a manager's MQTT broker, the car's live channel, a Traccar server).

Nothing here is persisted: after a restart every car starts empty and the modules rebuild what they need from the database, as
before. Only the event loop's thread reads and writes it (the vehicle client's threads get the protocol context, never this).
"""
from __future__ import annotations

import asyncio
import datetime
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, Optional, Tuple

from app.core.context import CoreCtx


@dataclass(slots=True)
class GpsState:
    """The trips built from a Traccar server's positions (services/gps_positions.py)."""
    open_drive: Optional[int] = None                     # the trip built from GPS that is open
    last_fix: Any = None                                 # the last fix seen (a `traccar.Fix`)
    still_since: Optional[Tuple[datetime.datetime, float, float]] = None   # the first still fix of a stop: (time, lat, lon)


class _Unknown:
    """«Not known yet», where None is a value of its own (`PollState.geofence`: None is «outside every geofence»)."""
    __slots__ = ()

    def __repr__(self) -> str:
        return "UNKNOWN"

    def __reduce__(self) -> str:
        return "UNKNOWN"                                 # a copy is the same marker


UNKNOWN: Any = _Unknown()


@dataclass(slots=True)
class PollState:
    """The poller (services/poller.py and its mixins poller_session, poller_commands, poller_alerts and poller_position)."""
    # the car's protocol context (its session file and PIN), created on first use; the vehicle client's threads use it
    ctx: Optional[CoreCtx] = None
    latest: Optional[Dict] = None                        # the latest reading, for instant answers
    # the alarm as last read from the cloud: (monotonic time, 0/1). Every open page asks for it every few minutes; one answer
    # serves them all for `ALARM_CACHE_S`, and an alarm order drops it (poller_commands)
    alarm: Optional[tuple] = None
    last_poll_at: Optional[datetime.datetime] = None     # when the last read was attempted (naive UTC), whatever its outcome
    poll_request: Optional[asyncio.Task] = None          # a read requested by a car event, the interface or an order (one at a time)
    inflight: Optional[asyncio.Task] = None              # the read in progress: whoever asks meanwhile waits for it
    # its last read found the Ebro session dead: {"since", "stamp" of the session file}; the loop leaves it alone until there is
    # a new session (`reads_paused`)
    session_paused: Optional[Dict] = None
    unpolled_logged: bool = False                        # the log already said it is left out of the loop (no connected account)
    # what the location endpoint answered the last time the car was read without a position (logged when it changes; "" = none)
    location_code: Optional[str] = ""
    charge_start_rechecks: int = 0                       # early re-reads asked for a charge that seems to be starting
    position_watch: Optional[Dict] = None                # the point the cloud keeps returning and since when (frozen position)
    # what the alerts remember (they fire on changes, once):
    geofence: Any = UNKNOWN                              # the geofence it is in (None: in none), UNKNOWN until the first reading
    geofence_odometer: Optional[float] = None            # odometer last seen inside a geofence (a rise means it really left)
    charging: Optional[bool] = None                      # whether the last reading was charging from the grid (None: unknown)
    charge_step: Optional[int] = None                    # the last battery step the charge's progress notice showed
    maint_check_km: float = 0.0                          # odometer and time of the last look at its maintenance
    maint_check_at: Optional[datetime.datetime] = None
    renewal_check_at: Optional[datetime.datetime] = None   # time of the last look at its dated renewals
    month_check_at: Optional[datetime.datetime] = None     # time of the last look at «Tu mes» (services/poller_alerts.py, 4c)
    pending_since: Dict[str, datetime.datetime] = field(default_factory=dict)   # alert situations not yet confirmed: key -> since when


@dataclass(slots=True)
class TripState:
    """The trip detector (services/trip_detector.py)."""
    active_drive: Optional[int] = None                   # the trip open for the car
    # the last closed trip (id, end time, odometer and end position), to move its end if the cloud refreshes the position
    last_closed: Optional[Dict] = None
    last_motion_at: Optional[datetime.datetime] = None   # the last time motion was seen (to know when the car is parked for good)
    last_odometer: Optional[float] = None                # the last odometer read, to see a car that moved between two readings at 0 km/h
    # the last reading WITHOUT motion: if a trip is detected late (car already moving), its start is recovered from here
    last_idle: Optional[Dict] = None
    # when high voltage was first seen off after the last motion: that is the trip's end time (the trip is closed after 5 min,
    # but it ends when the car was switched off)
    hv_off_at: Optional[datetime.datetime] = None
    # the cloud reported the charging cable while the car was moving (18-11-2026: one car drove 12 km with the cable «connected»
    # and its trip came out in 15 pieces). That report is stale: it does not end a trip until the cable is seen out.
    stale_cable: bool = False
    # a trip whose start was estimated (detected already moving): when and at which odometer it was detected, and the speeds seen
    # while it moved; at the end the start is worked out again with the trip's own speed instead of ASSUMED_TRIP_SPEED_KMH
    # (calculations A6)
    late_start: Optional[Dict] = None
    # the last odometer, EV odometer, battery and tank the open trip got from a reading that had them: a trip that has to close on
    # a read without them closes with these instead of an empty end (calculations audit E4)
    valid: Optional[Dict] = None
    # the car's own clock of the last reading (`time` in the cloud's answer) and since when it has not moved. With no coverage (an
    # underground car park) the car cannot tell the cloud it stopped, and the cloud keeps answering its last data: «driving», at
    # its last speed, for hours. A reading whose clock did not move is that repeated data, never a sign of motion; and once it
    # has not moved for STALE_DATA_MINUTES the trip ends at the last real motion (users' report of 29-11-2026: trips into a -2
    # garage never closed; on the server, trips open for hours with the car's clock frozen).
    car_clock: Optional[Dict] = None
    # a trip closed that way (its id, end time and end odometer): if the car is seen moving again within
    # REOPEN_AFTER_STALE_MINUTES, no fresh reading showed it parked in between and the odometer went up at REOPEN_MIN_SPEED_KMH
    # or more over the gap, it was driving through an area without coverage (a tunnel, the motorway on 14-11-2026: 24 minutes
    # without data at 100 km/h), not parked: the same trip goes on instead of a second one. A short errand in a garage without
    # coverage moves the odometer by a ramp's length and is two trips (data review of 01-12-2026, D3).
    stale_closed: Optional[Dict] = None


@dataclass(slots=True)
class ChargeState:
    """The charge detector (services/charge_detector.py)."""
    active_charge: Optional[int] = None                  # the charging session open for the car
    recovered: bool = False                              # its open session in the database was looked at since this process started
    # a session that ended with the cable still plugged in, and when: if the car starts charging again soon without being
    # unplugged, it is the same session (a charger hiccup, a stop and restart at the post), not a new one
    paused: Optional[Tuple[int, datetime.datetime]] = None


@dataclass(slots=True)
class RefuelState:
    """The refuel detector (services/refuel_detector.py)."""
    fuel_low: Optional[float] = None                     # lowest tank level seen since the last refuel (0 is a level)
    last_refuel_at: Optional[datetime.datetime] = None   # when the last refuel was detected
    # the previous reading, when the car was stopped in it (time, position, odometer and tank level); None after a moving reading
    prev_stop: Optional[Dict] = None
    # a refuel just detected: the gauge may still be settling, so for SETTLE_WINDOW a higher level (the car having moved 2 km at
    # most) raises its «after» (calculations audit A9: what rose after the first reading was lost)
    settling: Optional[Dict] = None


@dataclass(slots=True)
class PlanState:
    """The charge manager (services/charge_manager.py)."""
    lock: Optional[asyncio.Lock] = None                  # one change of the car's charge plan at a time
    orders: int = 0                                      # orders sent: a check only looks at the latest one
    verifying: Optional[Tuple[int, datetime.datetime]] = None   # a check pending: (its order, when it was sent)
    hold: Optional[str] = None                           # why EVbro is holding the car's charge (None = it is not)
    opening: Optional[int] = None                        # local minute the user's schedule opens, while it is the active plan
    zone: Any = None                                     # the zone that minute is in: the car's owner's (services/zones.py)
    last_auto: Optional[datetime.datetime] = None        # last AUTOMATIC action attempted (successful or not)
    hold_failed_told: bool = False                       # the car's manager already heard that the pause at the target failed
    plugged: Optional[bool] = None                       # cable in at the last reading (None = none yet): plugging in refits «batería a una hora»
    car_schedule: Optional[Tuple[datetime.datetime, Optional[dict]]] = None   # last reading of the car's schedule, for the pages
    schedule_read_lock: Optional[asyncio.Lock] = None    # requests for that schedule that arrive together wait for one reading


@dataclass(slots=True)
class VehicleRuntime:
    """Everything the server keeps in memory about one car, by the module that uses it."""
    vin: str
    poll: PollState = field(default_factory=PollState)
    trip: TripState = field(default_factory=TripState)
    charge: ChargeState = field(default_factory=ChargeState)
    refuel: RefuelState = field(default_factory=RefuelState)
    gps: GpsState = field(default_factory=GpsState)
    plan: PlanState = field(default_factory=PlanState)


_RUNTIMES: Dict[str, VehicleRuntime] = {}
# Cars deleted a moment ago (vin -> monotonic time of the deletion). What a deleted car still had under way or scheduled (a read
# in flight, the confirmation read of a notice minutes later, a charge order's pending check, a push of its live channel) used to
# create its object again, and with it its protocol context and data folder: it then counted among the cars, in the console and
# in the outage threshold, until a restart (data review of 01-12-2026, D4). For FORGOTTEN_FOR_S, longer than anything scheduled
# lasts, `of` hands those writers an object that is not kept; registering the car again (`revive`) ends it at once.
FORGOTTEN_FOR_S = 3600.0
_FORGOTTEN: Dict[str, float] = {}


def of(vin: str) -> VehicleRuntime:
    """The car's object, created empty on first use. A car deleted a moment ago gets an empty one that is not kept (`forgotten`)."""
    runtime = _RUNTIMES.get(vin)
    if runtime is None:
        if forgotten(vin):
            return VehicleRuntime(vin)
        runtime = _RUNTIMES.setdefault(vin, VehicleRuntime(vin))
    return runtime


def forgotten(vin: str) -> bool:
    """Whether the car was deleted less than FORGOTTEN_FOR_S ago and has not been registered again: nothing may read it from the
    cloud or bring its memory back."""
    at = _FORGOTTEN.get(vin)
    if at is None:
        return False
    if time.monotonic() - at > FORGOTTEN_FOR_S:
        _FORGOTTEN.pop(vin, None)
        return False
    return True


def revive(vin: str) -> None:
    """The car is registered again (its Ebro account lists it, or an imported file brings it): it is a car like any other. Its
    object is a new one: a read the deleted car still had in flight is not this car's, and the poller drops its answer when it
    sees the object changed (`VehiclePoller._poll_vehicle`; audit of 01-12-2026, N8)."""
    _FORGOTTEN.pop(vin, None)


def peek(vin: str) -> VehicleRuntime:
    """The car's object to READ from without creating it: a car this process does not remember gets an empty one that is not
    kept (what is written to it is lost). For the questions asked about every car on every pass of the loop, so a deleted car
    is not brought back by them."""
    return _RUNTIMES.get(vin) or VehicleRuntime(vin)


def known(vin: str) -> Optional[VehicleRuntime]:
    """The car's object if this process already has one (a lookup that must not create it)."""
    return _RUNTIMES.get(vin)


def items() -> Iterator[Tuple[str, VehicleRuntime]]:
    """(vin, object) of every car this process remembers, in the order they were first seen. A copy: safe to change meanwhile."""
    return iter(list(_RUNTIMES.items()))


def forget(vin: str) -> None:
    """Drops everything kept about a car (a deleted car; services/tenant.py).

    A read it still had queued or under way is NOT cancelled: it runs to its end and its answer is dropped (`_store_reading`
    finds no car, and `poll_vehicle` answers None to whoever waited for it). Cancelling it used to hand the CancelledError to
    whoever awaited that read: the polling loop took it for its own stop and ended the reads of every car until a restart
    (data review of 01-12-2026, D1), and a page waiting on the same read got an error. Until it is registered again, nothing
    late brings the car back (`forgotten`)."""
    _RUNTIMES.pop(vin, None)
    _FORGOTTEN[vin] = time.monotonic()
    if len(_FORGOTTEN) > 10_000:                          # only deletions, but never without bound
        for old in [v for v, at in _FORGOTTEN.items() if time.monotonic() - at > FORGOTTEN_FOR_S]:
            _FORGOTTEN.pop(old, None)


def reset_state() -> None:
    """Forgets every car, as a restart of the process does (the tests start each one from here)."""
    _RUNTIMES.clear()
    _FORGOTTEN.clear()

