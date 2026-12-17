"""What the app shows about the legal side of this server: where its source code is (legal audit L-4), and the notice screen an
account sees once (P-2, P-3): which version of /legal it acknowledged and, for a member account, whose account it is."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser, DeviceAccess, Vehicle
from app.db.session import get_db
from app.security import auth
from app.services import legal_notice
from app.timeutil import utcnow

router = APIRouter(tags=["Legal"])
_LOGGER = logging.getLogger(__name__)


@router.get("/legal/source")
async def source():
    """Ajustes → Sistema: the address of the source code of what runs here (`SOURCE_URL`), with the version and the commit."""
    url = legal_notice.source_url()
    return {"source_url": url, "source_label": legal_notice.source_label(url), "public": url == legal_notice.PUBLIC_SOURCE_URL,
            **legal_notice.build()}


async def _state(db: AsyncSession, user: AppUser) -> dict:
    out = {"legal_version": legal_notice.current_version(), "accepted_version": user.privacy_version,
           "accepted_at": user.privacy_accepted_at.isoformat() if user.privacy_accepted_at else None,
           "needs_notice": legal_notice.needs_notice(user), "role": user.role, "manager": None, "cars": []}
    if user.role == "member":
        # whose account it is and which cars it uses: what the screen tells a member account (its own data and its manager's name)
        out["manager"] = (await db.execute(select(AppUser.username).where(AppUser.id == user.parent_id))).scalar_one_or_none()
        out["cars"] = [{"name": name, "level": level} for name, level in (await db.execute(
            select(Vehicle.name, DeviceAccess.level).join(Vehicle, Vehicle.vin == DeviceAccess.vin)
            .where(DeviceAccess.user_id == user.id).order_by(Vehicle.id))).all()]
    return out


@router.get("/account/privacy")
async def privacy_state(user: AppUser = Depends(auth.require_auth), db: AsyncSession = Depends(get_db)):
    """Whether this account still has to see the notice screen, and what the screen says. Any account."""
    return await _state(db, user)


class Acknowledge(BaseModel):
    version: str = Field(max_length=20)


@router.post("/account/privacy")
async def acknowledge(req: Acknowledge, user: AppUser = Depends(auth.require_auth), db: AsyncSession = Depends(get_db)):
    """The account read the notice: the version it saw and the date are kept (and, for a member, that it saw whose account it is).
    A version that is no longer the current one (the text changed while the screen was open) is refused: the screen asks again."""
    version = legal_notice.current_version()          # with what this server's extensions add to the page, if anything
    if req.version != version:
        raise HTTPException(status_code=409, detail="El aviso ha cambiado mientras lo leías. Vuelve a abrir la aplicación para ver el nuevo.")
    row = await db.get(AppUser, user.id)
    now = utcnow()
    row.privacy_version, row.privacy_accepted_at = version, now
    if row.role == "member":
        row.shared_notice_at = now
    await db.commit()
    _LOGGER.info("Account %s acknowledged the privacy notice %s.", user.id, version)
    return await _state(db, row)
