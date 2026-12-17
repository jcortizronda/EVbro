"""Shared position: the car's manager makes, lists and cuts the links that show where the car is (services/share_links.py).
The link itself is public and lives in main.py (`/c/<token>`); these routes are behind the session and need the `owner` level."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser
from app.db.session import get_db
from app.security import auth
from app.services import share_links
from app.validation import RequestModel

router = APIRouter(tags=["Share"])


class ShareRequest(RequestModel):
    duration: Literal["1h", "4h", "trip"]
    label: Optional[str] = Field(default=None, max_length=60)     # who it is for: only the manager sees it


def _link_url(request: Request, token: str) -> str:
    return str(request.base_url).rstrip("/") + f"/c/{token}"


@router.get("/vehicles/{vin}/shares")
async def list_shares(vin: str, session: AsyncSession = Depends(get_db)):
    """The car's links that are on now (without their address: it is shown only when the link is made)."""
    return [share_links.serialize(r) for r in await share_links.active(session, vin)]


@router.post("/vehicles/{vin}/shares")
async def create_share(vin: str, req: ShareRequest, request: Request, user: AppUser = Depends(auth.require_auth),
                       session: AsyncSession = Depends(get_db)):
    """A new link; the answer carries its address, once."""
    try:
        row, token = await share_links.create(session, vin, user.id, req.duration, req.label)
    except ValueError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err
    return {**share_links.serialize(row), "url": _link_url(request, token)}


@router.delete("/vehicles/{vin}/shares/{share_id}")
async def delete_share(vin: str, share_id: int, session: AsyncSession = Depends(get_db)):
    """Cuts a link: from now on it shows «Este enlace no existe o ya ha terminado»."""
    if not await share_links.end(session, vin, share_id):
        raise HTTPException(status_code=404, detail="Ese enlace no existe.")
    return {"status": "ok"}
