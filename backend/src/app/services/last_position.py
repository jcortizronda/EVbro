"""The car's last known position for Inicio, and whether to suggest «Localizar coche».

Many reads come without a position: the cloud's location answer is empty while the rest arrives (in December 2026 eight cars, most of
them S800, had a position in fewer than one read in five). The latest read then had no point and the map stayed on «Ubicación
cargando…» although the car had a known position a few minutes before (gueltxo's S900, 26-11 to 06-12-2026: no position at all
until a «Localizar coche» by hand; from then on every read had one).

So the latest read the app asks for (`GET /api/vehicles/{vin}/latest`) carries the last point the car sent when its own has none,
marked `position_old` with its time (`position_at`). And `position_hint` tells the page to suggest «Localizar coche», only when the
position is really missing, never for a moment's freeze (owner, 07-12-2026):
- `never`: the car has never sent a position;
- `moved`: the last one is more than an hour old and the car has driven 2 km or more since (a parked car keeps its old point
  rightly; a short freeze while driving is fixed by the automatic locate, services/poller_position.py, within minutes).
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TelemetrySnapshot, TraccarLink, Vehicle
from app.timeutil import utcnow

HINT_AFTER = datetime.timedelta(hours=1)
HINT_KM = 2.0


async def with_last_known(session: AsyncSession, vin: str, latest: Dict[str, Any], now: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    """A copy of `latest` with the last known point when it has none, and `position_hint` when «Localizar coche» would help."""
    out = dict(latest)
    out.pop("position_hint", None)
    vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None or vehicle.is_manual:
        return out                                     # a car without an Ebro account: its position is its tracker's
    has_own = out.get("latitude") is not None and out.get("longitude") is not None
    row = (await session.execute(
        select(TelemetrySnapshot.timestamp, TelemetrySnapshot.latitude, TelemetrySnapshot.longitude, TelemetrySnapshot.odometer_km)
        .where(TelemetrySnapshot.vin == vin, TelemetrySnapshot.latitude.is_not(None), TelemetrySnapshot.longitude.is_not(None))
        .order_by(desc(TelemetrySnapshot.timestamp)).limit(1))).first()
    if has_own:
        return out
    if row is None and vehicle.latitude is None:
        if (await session.execute(select(TraccarLink.id).where(TraccarLink.vin == vin))).first() is None:
            out["position_hint"] = "never"
        return out
    if row is None:                                     # only the car row knows a point (an old installation): no time to give
        out.update(latitude=vehicle.latitude, longitude=vehicle.longitude, position_old=True, position_at=None)
        return out
    out.update(latitude=row.latitude, longitude=row.longitude, position_old=True, position_at=row.timestamp.isoformat() + "Z")
    odometer = out.get("odometer_km") if out.get("odometer_km") is not None else vehicle.odometer
    moved = odometer is not None and row.odometer_km is not None and float(odometer) - float(row.odometer_km) >= HINT_KM
    if moved and (now or utcnow()) - row.timestamp > HINT_AFTER:
        if (await session.execute(select(TraccarLink.id).where(TraccarLink.vin == vin))).first() is None:
            out["position_hint"] = "moved"
    return out
