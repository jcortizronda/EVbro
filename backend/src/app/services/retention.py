"""How long the history is kept. Independent periods, in days (0 = forever):

  * **drives** (and the points of their route),
  * **charges** (and their power curve),
  * **raw telemetry** (the car's full readings: the one that grows most and is least useful over the years),
  * and, since 29-11-2026 (operations audit M6: these tables only grew, and some hold personal data with no end), the **orders
    sent to the cars** (`command_audit`, with the IP they came from; the newest departure order of each car is always kept: it
    is EVbro's record of the departure it set, sent again after each clock change), the **history of notices** (`notification_logs`, with the
    names of places), the **entries into and exits from geofences** (`geofence_events`; the newest of each car is always kept:
    it is where a restart learns which geofence the car is in), the **console's own log** (`admin_audit`), the **password reset
    links already used or expired** (`password_resets`) and the **daily count of questions to the Ebro cloud** (`cloud_usage`),
  * and, since 30-11-2026 (audit item 48), the **addresses kept from the geocoder** (`geocode_cache`, services/geocoder.py): no
    account's data, but places the cars have been to.

All of them keep everything by default, until the server's owner sets their periods, except the used or expired reset links, which
serve nothing after a month, and the geocoder's answers, asked again anyway once they are `geocoder.ADDRESS_TTL_DAYS` old. Applied once a day (poller) and on demand from the admin console. Only drives and charges already
CLOSED are deleted.
"""
from __future__ import annotations

import datetime
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AdminAudit,
    AppSetting,
    CarTimer,
    ChargePoint,
    ChargingSession,
    CloudUsage,
    CommandAudit,
    Drive,
    DrivePosition,
    GeocodeCache,
    GeofenceEvent,
    GpsPosition,
    NotificationLog,
    PasswordReset,
    TelemetrySnapshot,
)
from app.services import departure
from app.services.geocoder import ADDRESS_TTL_DAYS
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

# What each period deletes: kind (in `apply`'s answer and in `counts`) -> its setting
KINDS = {"trips": "trips_days", "charges": "charges_days", "snapshots": "snapshots_days", "commands": "commands_days",
         "notifications": "notifications_days", "geofence_events": "geofence_events_days", "admin_audit": "admin_audit_days",
         "password_resets": "password_resets_days", "cloud_usage": "cloud_usage_days", "geocode_cache": "geocode_cache_days"}
KEYS = {name: "retention." + name for name in KINDS.values()}
# 90: decision of the owner, 28-11-2026 (operations audit M6). The tables added on 29-11-2026 keep everything until the owner sets
# their periods (not decided yet), except the reset links already used or expired. The geocoder's answers (30-11-2026) go when
# they would be asked again anyway: a point no car went back to is of no use after that.
DEFAULTS = {"trips_days": 0, "charges_days": 0, "snapshots_days": 90, "commands_days": 0, "notifications_days": 0,
            "geofence_events_days": 0, "admin_audit_days": 0, "password_resets_days": 30, "cloud_usage_days": 0,
            "geocode_cache_days": ADDRESS_TTL_DAYS}
MAX_DAYS = 3650

# This installation's own extensions (app/extensions; none in the public repository) keep tables of their own: each one may add
# what it prunes, with its own rule, to the same daily run and the same transaction (`add_pruner`). Kind -> coroutine(session, now)
# returning how many rows it deleted. Each one runs inside its own savepoint: one that fails undoes only what it did itself and
# is logged, and the app's own periods and the other extensions' still apply (until 01-12-2026 it cancelled the whole run, every day).
Pruner = Callable[[AsyncSession, datetime.datetime], Awaitable[int]]
_PRUNERS: Dict[str, Pruner] = {}


def add_pruner(kind: str, pruner: Pruner) -> None:
    """Adds an extension's own pruning to `apply` (its count goes out under `kind`)."""
    _PRUNERS[kind] = pruner


async def get_config(session: AsyncSession) -> Dict[str, int]:
    rows = {r.key: r.value for r in (await session.execute(select(AppSetting).where(AppSetting.key.in_(KEYS.values())))).scalars()}
    out = {}
    for name, key in KEYS.items():
        try:
            out[name] = int(rows[key]) if key in rows else DEFAULTS[name]
        except (TypeError, ValueError):
            out[name] = DEFAULTS[name]
    return out


async def set_config(session: AsyncSession, values: Dict[str, Optional[int]]) -> Dict[str, int]:
    for name, days in values.items():
        if name not in KEYS or days is None:
            continue
        row = await session.get(AppSetting, KEYS[name])
        if row is None:
            session.add(AppSetting(key=KEYS[name], value=str(int(days))))
        else:
            row.value = str(int(days))
    await session.commit()
    return await get_config(session)


async def counts(session: AsyncSession) -> Dict[str, Any]:
    """How much is stored now (shown next to the periods)."""
    async def one(model, ts_col):
        n, oldest = (await session.execute(select(func.count(), func.min(ts_col)).select_from(model))).one()
        return {"count": n, "oldest": oldest.isoformat() if oldest else None}
    return {
        "trips": await one(Drive, Drive.start_time),
        "charges": await one(ChargingSession, ChargingSession.start_time),
        "snapshots": await one(TelemetrySnapshot, TelemetrySnapshot.timestamp),
        "commands": await one(CommandAudit, CommandAudit.timestamp),
        "notifications": await one(NotificationLog, NotificationLog.timestamp),
        "geofence_events": await one(GeofenceEvent, GeofenceEvent.timestamp),
        "admin_audit": await one(AdminAudit, AdminAudit.created_at),
        "password_resets": await one(PasswordReset, PasswordReset.created_at),
        "cloud_usage": await one(CloudUsage, CloudUsage.day),
        "geocode_cache": await one(GeocodeCache, GeocodeCache.fetched_on),
    }


async def apply(session: AsyncSession, now: Optional[datetime.datetime] = None) -> Dict[str, int]:
    """Deletes whatever is older than each kind's period. Returns how many rows of each kind were deleted."""
    now = now or utcnow()
    cfg = await get_config(session)
    deleted = {kind: 0 for kind in KINDS}

    if cfg["trips_days"] > 0:
        old = select(Drive.id).where(Drive.end_time.is_not(None), Drive.start_time < now - datetime.timedelta(days=cfg["trips_days"]))
        await session.execute(delete(DrivePosition).where(DrivePosition.drive_id.in_(old)))
        deleted["trips"] = (await session.execute(delete(Drive).where(Drive.id.in_(old)))).rowcount or 0

    if cfg["charges_days"] > 0:
        old = select(ChargingSession.id).where(
            ChargingSession.end_time.is_not(None), ChargingSession.start_time < now - datetime.timedelta(days=cfg["charges_days"]))
        await session.execute(delete(ChargePoint).where(ChargePoint.charging_session_id.in_(old)))
        deleted["charges"] = (await session.execute(delete(ChargingSession).where(ChargingSession.id.in_(old)))).rowcount or 0

    if cfg["snapshots_days"] > 0:
        deleted["snapshots"] = (await session.execute(
            delete(TelemetrySnapshot).where(TelemetrySnapshot.timestamp < now - datetime.timedelta(days=cfg["snapshots_days"]))
        )).rowcount or 0
        # GPS fixes from Traccar are raw telemetry too (the drive keeps its own copy of the track)
        deleted["snapshots"] += (await session.execute(
            delete(GpsPosition).where(GpsPosition.timestamp < now - datetime.timedelta(days=cfg["snapshots_days"]))
        )).rowcount or 0

    async def older(model, column, kind) -> None:
        days = cfg[KINDS[kind]]
        if days > 0:
            deleted[kind] = (await session.execute(
                delete(model).where(column < now - datetime.timedelta(days=days)))).rowcount or 0

    if cfg["commands_days"] > 0:
        # the newest departure order of each car stays, however old: it is EVbro's record of the departure it set, sent again
        # after each change between summer and winter time (services/departure.py)
        departures = select(func.max(CommandAudit.id)).where(CommandAudit.command.in_(departure.ORDERS)).group_by(CommandAudit.vin)
        deleted["commands"] = (await session.execute(delete(CommandAudit).where(
            CommandAudit.timestamp < now - datetime.timedelta(days=cfg["commands_days"]),
            CommandAudit.id.not_in(departures)))).rowcount or 0
    await older(NotificationLog, NotificationLog.timestamp, "notifications")
    await older(AdminAudit, AdminAudit.created_at, "admin_audit")
    if cfg["geofence_events_days"] > 0:
        # the newest event of each car stays, however old: a restart reads it to know which geofence the car is in (A3)
        newest = select(func.max(GeofenceEvent.id)).group_by(GeofenceEvent.vin)
        deleted["geofence_events"] = (await session.execute(delete(GeofenceEvent).where(
            GeofenceEvent.timestamp < now - datetime.timedelta(days=cfg["geofence_events_days"]),
            GeofenceEvent.id.not_in(newest)))).rowcount or 0
    if cfg["password_resets_days"] > 0:
        # only links that can no longer be used: spent, or expired (a link lives 30 minutes)
        cutoff = now - datetime.timedelta(days=cfg["password_resets_days"])
        deleted["password_resets"] = (await session.execute(delete(PasswordReset).where(or_(
            PasswordReset.used_at < cutoff, and_(PasswordReset.used_at.is_(None), PasswordReset.expires_at < cutoff))))).rowcount or 0
    if cfg["cloud_usage_days"] > 0:
        deleted["cloud_usage"] = (await session.execute(
            delete(CloudUsage).where(CloudUsage.day < (now - datetime.timedelta(days=cfg["cloud_usage_days"])).date()))).rowcount or 0
    if cfg["geocode_cache_days"] > 0:
        deleted["geocode_cache"] = (await session.execute(delete(GeocodeCache).where(
            GeocodeCache.fetched_on < (now - datetime.timedelta(days=cfg["geocode_cache_days"])).date()))).rowcount or 0
    # «Avísame» timers that rang or were taken back: nothing reads them after that (services/car_timers.py); a month, fixed
    timers_cutoff = now - datetime.timedelta(days=30)
    deleted["car_timers"] = (await session.execute(delete(CarTimer).where(or_(
        CarTimer.fired_at < timers_cutoff, CarTimer.cancelled_at < timers_cutoff)))).rowcount or 0
    for kind, pruner in _PRUNERS.items():
        try:
            async with session.begin_nested():
                deleted[kind] = await pruner(session, now)
        except Exception as ex:                          # noqa: BLE001 — an extension's pruning must not cancel the app's own
            _LOGGER.error("Retention: the pruning of %s failed and was skipped: %s: %s", kind, type(ex).__name__, ex)
            deleted[kind] = 0

    await session.commit()
    return deleted
