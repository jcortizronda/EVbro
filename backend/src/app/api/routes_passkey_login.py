"""Signing in to the app with a passkey (fingerprint, face or screen lock of the phone). Public, like `/api/auth/login`.

The session it creates is the same as a password login. Accounts that cannot sign in (deactivated, expired, a member of a frozen
manager) and admin accounts get the same generic error as an unknown passkey, and every failure counts for the per-IP throttle that
the password login uses.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from typing import Any, Dict, Optional

import webauthn
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement

from app.api.routes_auth import _normalize_username, ip_throttle
from app.api.routes_passkeys import options_response
from app.db.models import AppUser, PasskeyCredential
from app.db.session import get_db
from app.security import auth, crypto
from app.security import passkeys as pk
from app.security.throttle import LoginThrottle, check_throttle
from app.timeutil import utcnow

_LOGGER = logging.getLogger("app.api.passkeys")
router = APIRouter(prefix="/auth/passkeys", tags=["Auth"])
GENERIC_PASSKEY_ERROR = "No se pudo entrar con la huella. Usa tu usuario y contraseña."


class LoginOptionsRequest(BaseModel):
    username: Optional[str] = Field(default=None, max_length=64)


class LoginVerifyRequest(BaseModel):
    challenge_id: str = Field(max_length=100)
    credential: Dict[str, Any]


def _canonical_id(raw: Any) -> Optional[str]:
    try:
        return bytes_to_base64url(base64url_to_bytes(str(raw)))
    except Exception:                              # noqa: BLE001 — whatever a browser sends: not an id
        return None


options_throttle = LoginThrottle(max_failures=30)          # sign-in options asked with a username, per IP


# The list a name gets always has at least `DECOY_COUNT` ids, of the lengths real authenticators use (Android/Google 16 bytes, iCloud
# 20, Windows/others 32, a security key 64): a name without passkeys and one with one or two cannot be told apart by how many ids
# come back or by their lengths (security review of 01-12-2026, S7). Only an account with more passkeys than that shows more.
DECOY_COUNT = 4
DECOY_LENGTHS = (16, 20, 32, 64)


def _decoy_key() -> bytes:
    """A key of its own for the made-up ids, derived with HKDF from the server's key (never the encryption key itself)."""
    return crypto.blind_index_key("passkey-decoy")


def _decoy_credential_ids(username: str, count: int) -> list[bytes]:
    """`count` made-up ids, stable per name (asking twice gives the same list), each of a realistic length."""
    key = _decoy_key()
    out = []
    for n in range(count):
        seed = hmac.new(key, f"passkey-decoy:{username}:{n}".encode(), hashlib.sha512).digest()
        length = DECOY_LENGTHS[seed[0] % len(DECOY_LENGTHS)]
        stream = seed[1:] + hmac.new(key, seed, hashlib.sha512).digest()
        out.append(stream[:length])
    return out


def _allow_list(username: str, real: list[bytes]) -> list[bytes]:
    """The real ids padded with made-up ones up to `DECOY_COUNT`, in an order that does not say which are which."""
    ids = list(real) + _decoy_credential_ids(username, max(0, DECOY_COUNT - len(real)))
    key = _decoy_key()
    return sorted(ids, key=lambda cid: hmac.new(key, cid, hashlib.sha256).digest())


@router.post("/login/options")
async def login_options(request: Request, req: Optional[LoginOptionsRequest] = None, db: AsyncSession = Depends(get_db)):
    ip = auth.client_ip(request)
    net = auth.client_group(ip)                 # what the limits count: the /64 for IPv6 (E2)
    check_throttle((ip_throttle, f"ip:{net}"), (options_throttle, f"ip:{net}"))
    rp_id, origins = pk.relying_party(request)
    allow = None
    username = _normalize_username(req.username) if req and req.username else ""
    if username:              # optional: lets authenticators without discoverable credentials answer
        # Every name gets a list, real or not: an empty answer for an unknown name (or one without passkeys) told anybody which
        # usernames exist on the server and have a passkey (security audit of 27-11-2026, B5). The made-up id is stable per name,
        # derived from the server's own key, so asking twice does not tell either. Names asked about count against the IP.
        options_throttle.record_failure(f"ip:{net}")
        rows = (await db.execute(
            select(PasskeyCredential.credential_id).join(AppUser, AppUser.id == PasskeyCredential.user_id)
            .where(AppUser.username == username, AppUser.is_admin.is_(False), AppUser.role != "admin"))).all()
        ids = _allow_list(username, [base64url_to_bytes(cid) for (cid,) in rows])
        allow = [PublicKeyCredentialDescriptor(id=cid) for cid in ids]
    challenge_id, challenge = pk.challenges.issue("login", rp_id, origins)
    options = webauthn.generate_authentication_options(
        rp_id=rp_id, challenge=challenge, timeout=pk.CHALLENGE_TTL_S * 1000, allow_credentials=allow,
        user_verification=UserVerificationRequirement.REQUIRED)
    return options_response(challenge_id, options)


@router.post("/login/verify")
async def login_verify(req: LoginVerifyRequest, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    ip = auth.client_ip(request)
    net = auth.client_group(ip)                 # what the limits count: the /64 for IPv6 (E2)
    check_throttle((ip_throttle, f"ip:{net}"))

    def fail(reason: str) -> HTTPException:
        ip_throttle.record_failure(f"ip:{net}")
        _LOGGER.warning("Passkey sign-in refused from %s: %s", ip, reason)
        return HTTPException(status_code=401, detail=GENERIC_PASSKEY_ERROR)

    pending = pk.challenges.consume(req.challenge_id, "login")
    if pending is None:
        raise fail("unknown, used or expired challenge")
    credential_id = _canonical_id(req.credential.get("id") or req.credential.get("rawId"))
    row = (await db.execute(select(PasskeyCredential).where(PasskeyCredential.credential_id == credential_id))).scalar_one_or_none() \
        if credential_id else None
    if row is None:
        raise fail("unknown passkey")
    user = await db.get(AppUser, row.user_id)
    if user is None or user.role == "admin" or user.is_admin:
        raise fail("passkey of an admin or missing account")

    response_part = req.credential.get("response")
    handle = response_part.get("userHandle") if isinstance(response_part, dict) else None
    if handle:
        try:
            if base64url_to_bytes(handle) != pk.user_handle(user.id):
                raise fail("user handle does not match the passkey's account")
        except HTTPException:
            raise
        except Exception:                          # noqa: BLE001 — anything a browser sends
            raise fail("malformed user handle") from None
    try:
        verified = webauthn.verify_authentication_response(
            credential=req.credential, expected_challenge=pending.challenge, expected_rp_id=pending.rp_id,
            expected_origin=list(pending.origins), credential_public_key=row.public_key,
            credential_current_sign_count=row.sign_count or 0, require_user_verification=True)
    except Exception as exc:                                    # noqa: BLE001 — bad signature, wrong origin/RP, sign count went backwards...
        raise fail(f"verification failed: {exc}") from None
    if not await auth.account_usable(db, user):
        raise fail("account not usable")

    row.sign_count = verified.new_sign_count
    row.last_used_at = utcnow()
    await db.commit()
    await auth.open_session(db, user, request, response)
    auth.set_language_cookie(response, request, user.language)
    _LOGGER.info("User '%s' signed in with passkey #%s from %s.", user.username, row.id, ip)
    return {"status": "ok", "username": user.username}
