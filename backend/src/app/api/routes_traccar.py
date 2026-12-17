"""Traccar Server link of a car (Coches → ficha → «Posición por GPS»): configure, test, status, latest fix."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import GpsPosition, TraccarLink, Vehicle
from app.db.session import get_db
from app.i18n import M, _
from app.security.netguard import private_link_problem, url_host_port
from app.services.notification_service import NotificationService
from app.services.traccar import TraccarClient, TraccarError, TraccarHub, base_url
from app.timeutil import utcnow
from app.validation import RequestModel

router = APIRouter(tags=["Traccar"])
_LOGGER = logging.getLogger("app.api.traccar")
MAX_DEVICES = 2000          # how many devices of the server the test lists


def _text(value: Any, limit: int) -> Optional[str]:
    """A field of a Traccar answer as a short text, or None: the server is not ours and may send an object, a list or a book
    where a name belongs (security audit, E12)."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    return str(value)[:limit]


class TraccarTest(RequestModel):
    host: str = Field(min_length=1, max_length=255)
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    use_ssl: bool = False
    verify_ssl: bool = True
    api_token: Optional[str] = Field(default=None, max_length=200)    # empty on an existing link: the stored one is used


class TraccarSave(TraccarTest):
    device_id: int = Field(ge=1)
    device_name: Optional[str] = Field(default=None, max_length=120)
    enabled: bool = True
    build_trips: bool = False
    stop_minutes: int = Field(default=5, ge=1, le=120)


def serialize(link: TraccarLink) -> Dict[str, Any]:
    return {"host": link.host, "port": link.port, "use_ssl": link.use_ssl, "verify_ssl": link.verify_ssl, "has_token": bool(link.api_token),
            "device_id": link.device_id, "device_name": link.device_name, "enabled": link.enabled, "build_trips": link.build_trips,
            "stop_minutes": link.stop_minutes, "last_position_at": link.last_position_at.isoformat() if link.last_position_at else None,
            "last_latitude": link.last_latitude, "last_longitude": link.last_longitude, "last_error": link.last_error,
            **TraccarHub.get_instance().status(link.vin)}


def _same_server(link: TraccarLink, host: str, port: Optional[int], use_ssl: bool) -> bool:
    return ((link.host or "").strip().lower(), link.port, bool(link.use_ssl)) == ((host or "").strip().lower(), port, bool(use_ssl))


async def _link(session: AsyncSession, vin: str) -> Optional[TraccarLink]:
    return (await session.execute(select(TraccarLink).where(TraccarLink.vin == vin))).scalar_one_or_none()


@router.get("/vehicles/{vin}/traccar")
async def get_link(vin: str, session: AsyncSession = Depends(get_db)):
    link = await _link(session, vin)
    return {"link": serialize(link) if link else None}


@router.post("/vehicles/{vin}/traccar/test")
async def test_link(vin: str, req: TraccarTest, session: AsyncSession = Depends(get_db)):
    """Checks server and token and returns the devices to choose from (never the token)."""
    token = (req.api_token or "").strip()
    if not token:
        link = await _link(session, vin)
        # The stored token only goes to the server it was saved for: sent to whatever host the request names, it left the server
        # for anybody holding the session (security audit, 27-11-2026)
        token = link.api_token if link and _same_server(link, req.host, req.port, req.use_ssl) else ""
    if not token:
        raise HTTPException(status_code=422, detail=_("Escribe el token de la API de Traccar."))
    owner_id = (await session.execute(select(Vehicle.owner_id).where(Vehicle.vin == vin))).scalar_one_or_none()
    client = TraccarClient(req.host, token, req.port, req.use_ssl, req.verify_ssl, owner_id=owner_id)
    try:
        server = await client.get_server()
        devices = await client.get_devices()
    except TraccarError as ex:
        # One sentence for every failure; why it failed (a refusal, a status, aiohttp's text with host and port) only in this log:
        # the different answers told a manager what there is on the server's network (security audit of 27-11-2026, M8)
        _LOGGER.info("Traccar test for the car %s failed: %s", vin[-6:], ex.detail, extra={"telemetry": False})
        raise HTTPException(status_code=502, detail=str(ex)) from ex
    attributes = server.get("attributes")
    return {"server": {"version": _text(server.get("version"), 40), "name": _text(attributes.get("title"), 120) if isinstance(attributes, dict) else None},
            "devices": [{"id": d.get("id"), "name": _text(d.get("name"), 120), "unique_id": _text(d.get("uniqueId"), 120), "status": _text(d.get("status"), 40),
                         "last_update": _text(d.get("lastUpdate"), 40)} for d in devices[:MAX_DEVICES]
                        # Traccar's ids are integers: anything else from a server we do not control is left out (security audit, B11)
                        if isinstance(d, dict) and isinstance(d.get("id"), int) and not isinstance(d.get("id"), bool)]}


@router.put("/vehicles/{vin}/traccar")
async def save_link(vin: str, req: TraccarSave, session: AsyncSession = Depends(get_db)):
    vehicle = (await session.execute(select(Vehicle.vin, Vehicle.owner_id, Vehicle.name).where(Vehicle.vin == vin))).first()
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Coche no encontrado.")
    problem = await asyncio.to_thread(private_link_problem, *url_host_port(base_url(req.host, req.port, req.use_ssl)), vehicle.owner_id)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    link = await _link(session, vin)
    token = (req.api_token or "").strip()
    # A new link, another server or another device changes where the car's position comes from (security audit, M2)
    moved = link is None or not _same_server(link, req.host, req.port, req.use_ssl) or link.device_id != req.device_id
    if link is None:
        if not token:
            raise HTTPException(status_code=422, detail="Falta el token de la API de Traccar.")
        link = TraccarLink(vin=vin, api_token=token)
        session.add(link)
    elif token:
        link.api_token = token
    elif not _same_server(link, req.host, req.port, req.use_ssl):
        raise HTTPException(status_code=422, detail=_("Al cambiar de servidor hay que volver a escribir el token de la API de Traccar."))
    link.host, link.port, link.use_ssl, link.verify_ssl = req.host.strip(), req.port, req.use_ssl, req.verify_ssl
    link.device_id, link.device_name = req.device_id, (req.device_name or "").strip() or None
    link.enabled, link.build_trips, link.stop_minutes = req.enabled, req.build_trips, req.stop_minutes
    link.last_error = None
    await session.commit()
    if moved and vehicle.owner_id is not None:
        await NotificationService.notify_security_change(
            vehicle.owner_id, M("La posición por GPS de {p0} llega ahora del servidor Traccar {p1}.", p0=vehicle.name or vin[-6:], p1=link.host))
    await TraccarHub.get_instance().reload()
    return {"link": serialize(link)}


@router.delete("/vehicles/{vin}/traccar")
async def delete_link(vin: str, session: AsyncSession = Depends(get_db)):
    link = await _link(session, vin)
    if link is None:
        raise HTTPException(status_code=404, detail="Este coche no tiene Traccar configurado.")
    await session.delete(link)
    await session.commit()
    await TraccarHub.get_instance().reload()
    return {"status": "ok"}


@router.get("/vehicles/{vin}/gps/latest")
async def latest_fix(vin: str, session: AsyncSession = Depends(get_db)):
    """The freshest GPS fix of the car (for the live map)."""
    row = (await session.execute(
        select(GpsPosition).where(GpsPosition.vin == vin).order_by(GpsPosition.timestamp.desc()).limit(1))).scalar_one_or_none()
    if row is None:
        return {"position": None}
    return {"position": {"timestamp": row.timestamp.isoformat(), "latitude": row.latitude, "longitude": row.longitude, "speed_kmh": row.speed_kmh,
                         "course": row.course, "accuracy_m": row.accuracy_m, "ignition": row.ignition, "motion": row.motion,
                         "age_s": int((utcnow() - row.timestamp).total_seconds())}}
