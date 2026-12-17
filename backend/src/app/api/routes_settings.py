"""Application settings (not of a vehicle): history retention."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services import mailer, retention

router = APIRouter(prefix="/settings", tags=["Settings"])


class RetentionUpdate(BaseModel):
    """Days each type of history is kept; 0 = forever. Fields not sent are left alone."""
    trips_days: Optional[int] = Field(default=None, ge=0, le=retention.MAX_DAYS)
    charges_days: Optional[int] = Field(default=None, ge=0, le=retention.MAX_DAYS)
    snapshots_days: Optional[int] = Field(default=None, ge=0, le=retention.MAX_DAYS)
    # the smaller tables that only grew (operations audit M6)
    commands_days: Optional[int] = Field(default=None, ge=0, le=retention.MAX_DAYS)
    notifications_days: Optional[int] = Field(default=None, ge=0, le=retention.MAX_DAYS)
    geofence_events_days: Optional[int] = Field(default=None, ge=0, le=retention.MAX_DAYS)
    admin_audit_days: Optional[int] = Field(default=None, ge=0, le=retention.MAX_DAYS)
    password_resets_days: Optional[int] = Field(default=None, ge=0, le=retention.MAX_DAYS)
    cloud_usage_days: Optional[int] = Field(default=None, ge=0, le=retention.MAX_DAYS)
    geocode_cache_days: Optional[int] = Field(default=None, ge=0, le=retention.MAX_DAYS)


async def _state(session: AsyncSession):
    # `password_reset_available`: whether this server can send the «¿Olvidaste la contraseña?» e-mail (the app offers it on the same
    # test, routes_auth). Without it the console hides the period of the used or expired reset links, which then can only be the
    # ones of an earlier configuration (owner, 01-12-2026); the period is kept and still applied. These routes are console-only.
    return {"config": await retention.get_config(session), "stored": await retention.counts(session), "max_days": retention.MAX_DAYS,
            "password_reset_available": mailer.enabled()}


@router.get("/retention")
async def get_retention(session: AsyncSession = Depends(get_db)):
    """Current retention periods and how much of each type is stored."""
    return await _state(session)


@router.put("/retention")
async def put_retention(req: RetentionUpdate, session: AsyncSession = Depends(get_db)):
    await retention.set_config(session, req.model_dump(exclude_unset=True))
    return await _state(session)


@router.post("/retention/run")
async def run_retention(session: AsyncSession = Depends(get_db)):
    """Applies the retention periods now and says how many records were deleted."""
    deleted = await retention.apply(session)
    return {"deleted": deleted, **await _state(session)}
