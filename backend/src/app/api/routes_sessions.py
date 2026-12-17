"""The account's open sessions (Ajustes → Cuenta → «Sesiones abiertas»): where the account is signed in, and closing one or all the
others (security audit of 27-11-2026, E4).

Each account sees and closes only its own: `session_id` is checked by the central rule (`security/access.py`), somebody else's is a
404. Closing a session takes power away, so it asks for nothing more than the session itself. The token is never shown (the
database only has its hash) and neither is the address: the browser and the system, in plain words, are what a person recognises.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser, AuthSession
from app.db.session import get_db
from app.security import auth

router = APIRouter(prefix="/sessions", tags=["Sessions"])

# What to look for in a User-Agent, in this order (Edge and Opera also say «Chrome», Chrome also says «Safari»)
_BROWSERS = (("Edg", "Edge"), ("OPR/", "Opera"), ("SamsungBrowser", "Samsung"), ("Firefox", "Firefox"), ("FxiOS", "Firefox"),
             ("CriOS", "Chrome"), ("Chrome", "Chrome"), ("Safari", "Safari"))
_SYSTEMS = (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "Windows"), ("Macintosh", "Mac"),
            ("CrOS", "ChromeOS"), ("Linux", "Linux"))


def device_of(user_agent: Optional[str]) -> Dict[str, Optional[str]]:
    """Browser and system named in a User-Agent, or None for what it does not say (the page writes «Navegador», «dispositivo»)."""
    ua = user_agent or ""
    return {"browser": next((name for mark, name in _BROWSERS if mark in ua), None),
            "system": next((name for mark, name in _SYSTEMS if mark in ua), None)}


def _iso(value) -> Optional[str]:
    return value.isoformat() if value else None


def _out(row: AuthSession, current_hash: Optional[str]) -> Dict[str, Any]:
    return {"id": row.id, **device_of(row.user_agent), "created_at": _iso(row.created_at), "last_seen": _iso(row.last_seen),
            "ends_at": _iso(min(row.expires_at, auth.session_hard_end(row))), "current": row.token_hash == current_hash}


def _current_hash(request: Request) -> Optional[str]:
    token = auth.session_token(request)
    return auth.hash_token(token) if token else None


@router.get("")
async def list_sessions(request: Request, user: AppUser = Depends(auth.require_auth), db: AsyncSession = Depends(get_db)):
    """This account's live sessions: the one asking first, then the most recently used."""
    now = auth._utcnow()
    rows = (await db.execute(select(AuthSession).where(AuthSession.user_id == user.id, AuthSession.expires_at > now))).scalars().all()
    current = _current_hash(request)
    out = [_out(r, current) for r in rows if auth.session_hard_end(r) > now]
    return sorted(out, key=lambda s: (s["current"], s["last_seen"] or ""), reverse=True)


@router.delete("/{session_id}")
async def close_session(session_id: int, request: Request, response: Response, user: AppUser = Depends(auth.require_auth),
                        db: AsyncSession = Depends(get_db)):
    row = (await db.execute(select(AuthSession).where(AuthSession.id == session_id, AuthSession.user_id == user.id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="No encontrado.")
    was_current = row.token_hash == _current_hash(request)
    await db.execute(delete(AuthSession).where(AuthSession.id == row.id))
    await db.commit()
    if was_current:                                 # closing the one in use is signing out
        auth.clear_session_cookie(response)
    return {"status": "ok", "current": was_current}


@router.post("/close-others")
async def close_other_sessions(request: Request, user: AppUser = Depends(auth.require_auth), db: AsyncSession = Depends(get_db)):
    """Closes every session of the account but the one asking."""
    closed = await auth.revoke_user_sessions(db, user.id, keep_token=auth.session_token(request))
    return {"status": "ok", "closed": closed}
