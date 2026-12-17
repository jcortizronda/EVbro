"""«Qué tiene acceso a tu cuenta» (Ajustes → Cuenta, and shown on its own after the EVbro password is changed or reset).

Security audit of 27-11-2026, M2 (2): changing the password closes the other sessions, but what a borrowed session may have left
behind outlives it: member accounts, passkeys, browsers that receive the notices, the MQTT broker, Traccar links and the channels
of the notices. This route lists them so that the account can check each one and remove what it does not recognise.

Read-only, and only names and dates: never a token, a key, a password or a webhook address (a webhook's very host name can be its
secret, as in `<token>.m.pipedream.net`). Every section is the caller's own; the manager-only ones (member accounts, MQTT, Traccar)
are `null` for a member account, which has none.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AppUser,
    DeviceAccess,
    MqttLink,
    NotificationConfig,
    PasskeyCredential,
    PushSubscription,
    TraccarLink,
    Vehicle,
)
from app.db.session import get_db
from app.security import auth
from app.security.access import is_root

router = APIRouter(prefix="/account", tags=["Account"])


def _iso(value) -> Optional[str]:
    return value.isoformat() if value else None


async def _members(session: AsyncSession, user: AppUser) -> List[Dict[str, Any]]:
    rows = (await session.execute(select(AppUser).where(AppUser.parent_id == user.id).order_by(AppUser.id))).scalars().all()
    cars: Dict[int, int] = {}
    if rows:
        counted = await session.execute(select(DeviceAccess.user_id, func.count()).where(DeviceAccess.user_id.in_([m.id for m in rows]))
                                        .group_by(DeviceAccess.user_id))
        cars = {uid: n for uid, n in counted.all()}
    return [{"id": m.id, "username": m.username, "is_active": bool(m.is_active), "read_only": bool(m.read_only), "cars": cars.get(m.id, 0),
             "created_at": _iso(m.created_at), "last_login": _iso(m.last_login)} for m in rows]


async def _mqtt(session: AsyncSession, user: AppUser) -> Optional[Dict[str, Any]]:
    link = (await session.execute(select(MqttLink).where(MqttLink.user_id == user.id))).scalar_one_or_none()
    if link is None:
        return None
    return {"host": link.host, "use_tls": bool(link.use_tls), "enabled": bool(link.enabled), "allow_open_commands": bool(link.allow_open_commands),
            "created_at": _iso(link.created_at), "updated_at": _iso(link.updated_at)}


async def _traccar(session: AsyncSession, user: AppUser) -> List[Dict[str, Any]]:
    rows = (await session.execute(select(TraccarLink, Vehicle.name).join(Vehicle, Vehicle.vin == TraccarLink.vin)
                                  .where(Vehicle.owner_id == user.id).order_by(TraccarLink.id))).all()
    return [{"vin": link.vin, "car": name or link.vin[-6:], "host": link.host, "device_name": link.device_name, "enabled": bool(link.enabled),
             "created_at": _iso(link.created_at)} for link, name in rows]


async def _channels(session: AsyncSession, user: AppUser) -> List[Dict[str, Any]]:
    """The channels with a destination stored, whether they are switched on or not (switched off, the destination is still there)."""
    config = (await session.execute(select(NotificationConfig).where(NotificationConfig.user_id == user.id))).scalar_one_or_none()
    if config is None:
        return []
    out = []
    if config.telegram_bot_token or config.telegram_chat_id:
        out.append({"channel": "telegram", "enabled": bool(config.telegram_enabled)})
    if config.pushover_user_key or config.pushover_api_token:
        out.append({"channel": "pushover", "enabled": bool(config.pushover_enabled)})
    if config.webhook_url:
        out.append({"channel": "webhook", "enabled": bool(config.webhook_enabled)})
    for row in out:
        row["updated_at"] = _iso(config.updated_at)       # the configuration keeps one date for all its fields
    return out


@router.get("/access")
async def account_access(session: AsyncSession = Depends(get_db), user: AppUser = Depends(auth.require_auth)):
    """What can reach this account besides its password (see the module docstring)."""
    passkeys = (await session.execute(select(PasskeyCredential).where(PasskeyCredential.user_id == user.id)
                                      .order_by(PasskeyCredential.id))).scalars().all()
    devices = (await session.execute(select(PushSubscription).where(PushSubscription.user_id == user.id)
                                     .order_by(PushSubscription.id))).scalars().all()
    root = is_root(user)
    return {
        "role": user.role,
        "members": await _members(session, user) if root else None,
        "passkeys": [{"id": p.id, "label": p.label, "created_at": _iso(p.created_at), "last_used_at": _iso(p.last_used_at)} for p in passkeys],
        "push_devices": [{"id": d.id, "label": d.label, "created_at": _iso(d.created_at), "last_success": _iso(d.last_success)} for d in devices],
        "mqtt": await _mqtt(session, user) if root else None,
        "traccar": await _traccar(session, user) if root else None,
        "channels": await _channels(session, user),
    }
