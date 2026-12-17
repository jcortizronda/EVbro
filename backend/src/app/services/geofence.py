"""Geofences (Traccar style). The addresses come from `services/geocoder.py`; `reverse_geocode` is still importable from here."""
from __future__ import annotations

import math
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Geofence
from app.services.geocoder import reverse_geocode  # noqa: F401 — imported from here by the detectors


def haversine_distance_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance in metres between two geographic coordinates."""
    R = 6371000.0  # Earth's radius in metres
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (math.sin(delta_phi / 2.0) ** 2 +
         math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2)
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return R * c


async def find_geofence(
    session: AsyncSession,
    lat: Optional[float],
    lon: Optional[float],
    only_charging_spots: bool = False,
    owner_id: Optional[int] = None,
) -> Optional[Geofence]:
    """Finds whether a coordinate falls inside one of the car owner's geofences (each manager has their own)."""
    if lat is None or lon is None:
        return None

    stmt = select(Geofence).where(Geofence.owner_id == owner_id)
    result = await session.execute(stmt)
    geofences = result.scalars().all()

    # If several geofences match, sort them by distance to the centre
    matching = []
    for gf in geofences:
        if only_charging_spots and not getattr(gf, "is_charging_spot", True):
            continue
        dist = haversine_distance_meters(lat, lon, gf.latitude, gf.longitude)
        if dist <= gf.radius_meters:
            matching.append((dist, gf))

    if matching:
        matching.sort(key=lambda x: x[0])
        return matching[0][1]

    return None
