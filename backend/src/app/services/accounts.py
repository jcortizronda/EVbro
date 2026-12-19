"""Ebro account sign-up: lists the account's vehicles on the account's session (services/ebro_sessions.py).

It leaves no stray `token.json` in the working directory (outside the data volume), as the older copies did. The sign-up of the
discovered cars themselves is services/vehicle_registration.py, shared by «Conectar cuenta» and the discovery (structure audit A1).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_data_dir
from app.core import context as core_context
from app.core import ebro_account, ebro_login, ebro_reset  # noqa: F401  (ebro_login: the tests patch the login through here)
from app.core.context import CoreCtx
from app.core.errors import CommandError
from app.core.vehicles import iter_vehicles, query_list
from app.core.wake import _bff_login
from app.db.models import EbroAccount
from app.db.session import async_session_factory
from app.services import cloud_brand
from app.services.cloud_pool import CLOUD_EXECUTOR
from app.services.ebro_sessions import (  # noqa: F401  (write_token_file: re-exported)
    car_session_path,
    remove_car_session,
    session_lock,
    sessions_dir,
    store_session,
    write_token_file,
)

_LOGGER = logging.getLogger("app.services.accounts")


async def active_account(session: AsyncSession, user_id: Optional[int]) -> Optional[EbroAccount]:
    """The manager's connected Ebro account: the newest active one (structure audit A1: this query was written out in some ten
    places). None when the manager has none."""
    return (await session.execute(select(EbroAccount).where(EbroAccount.is_active == True, EbroAccount.user_id == user_id)
                                  .order_by(EbroAccount.id.desc()))).scalars().first()

# The Ebro cloud writes its messages and SMS in the `Accept-Language` of each request (the official app sends the user's
# language). EVbro speaks Spanish by default and, where the person is known, their language (`ebro_language`).
EBRO_LANGUAGES = {"es": "es-ES", "en": "en-GB", "pt": "pt-PT"}     # the app's own values
core_context.DEFAULT_ACCEPT_LANGUAGE = EBRO_LANGUAGES["es"]


def ebro_language(lang: Optional[str]) -> str:
    """The `Accept-Language` for an EVbro language (es | en | pt)."""
    return EBRO_LANGUAGES.get((lang or "es")[:2].lower(), EBRO_LANGUAGES["es"])


_VIN_RE = re.compile(r"[A-Za-z0-9]{5,32}")
# The app's own folders inside DATA_DIR whose names would pass as a VIN: a car called like one of them would share its folder,
# and deleting that car would delete everybody's invoices or sessions.
RESERVED_DATA_NAMES = frozenset({"accounts", "certs", "invoices", "logs", "backups", "sessions"})


def valid_vin(vin: Optional[str]) -> bool:
    """Whether `vin` can be a car of this server: alphanumeric (it names a folder and travels in URLs) and not one of the app's folders."""
    return bool(_VIN_RE.fullmatch(vin or "")) and (vin or "").lower() not in RESERVED_DATA_NAMES


def vehicle_data_dir(vin: str) -> str:
    """The vehicle's persistent folder on the data volume (never its Ebro session: that lives in memory, ebro_sessions.py).

    The VIN sometimes comes from the URL: it must be alphanumeric so it cannot escape
    DATA_DIR (`..`, slashes) when the path is built."""
    if not valid_vin(vin):
        raise ValueError("invalid VIN")
    path = os.path.join(get_data_dir(), vin)
    os.makedirs(path, exist_ok=True)
    return path


def remove_vehicle_data(vin: str) -> None:
    """A deleted car takes its folder with it, and its own session if it had one: they are credentials."""
    if not valid_vin(vin):
        raise ValueError("invalid VIN")
    remove_car_session(vin)
    shutil.rmtree(os.path.join(get_data_dir(), vin), ignore_errors=True)


def fetch_account_vehicles(token_data: Optional[dict], skip_vins: frozenset = frozenset(), session_path: Optional[str] = None,
                           brand: Optional[str] = None, area_code: Optional[str] = None, *, env: Optional[dict] = None) -> list[dict]:
    """Lists the account's vehicles.

    With `session_path` (an account connected in the web: the normal case) it works on that file, the session every car of the
    account shares (services/ebro_sessions.py): `token_data`, if given, is a session just obtained with the password and is kept there
    first; without it the stored one is used, renewed in place when it expired. Raises if that session does not open, so the caller can
    try the password.

    Without `session_path` (the server's own `.env` account) the old way: a provisional copy, in the sessions folder (memory), that
    is handed to each car's own session (`ebro_sessions.car_session_path`). `skip_vins`: cars of ANOTHER manager, whose token is left
    alone.

    `brand`, `area_code` and `env`: the account's (services/cloud_brand.py; empty = Ebro; `env` only for a brand that takes its
    channel and country from `defaultEnv`).

    BLOCKING (network): call it from a thread (`run_in_executor`). Raises if the BFF login or the query fails; the caller decides
    how to report it."""
    if session_path is not None:
        if token_data is not None:
            store_session(session_path, token_data)
        ctx = cloud_brand.new_ctx(brand, area_code, env=env, token_path=session_path)
        ctx.state.token_lock = session_lock(session_path)        # a renewal here and one of a car never overlap
        user_token, t_user_id = _bff_login(ctx)
        if not user_token:
            raise RuntimeError("no_usertoken")
        if t_user_id:
            ctx.tuserid = str(t_user_id)
        body = {"channelId": ctx.channel_id, "tUserId": str(t_user_id)} if t_user_id else None
        return iter_vehicles(query_list(ctx, body=body))

    root = sessions_dir()
    os.makedirs(root, mode=0o700, exist_ok=True)
    work = tempfile.mkdtemp(prefix=".login-", dir=root)
    try:
        token_file = os.path.join(work, "token.json")
        write_token_file(token_file, token_data)
        ctx = cloud_brand.new_ctx(brand, area_code, env=env, token_path=token_file)
        _user_token, t_user_id = _bff_login(ctx)
        if t_user_id:
            ctx.tuserid = str(t_user_id)
        body = {"channelId": ctx.channel_id, "tUserId": str(t_user_id)} if t_user_id else None
        items = iter_vehicles(query_list(ctx, body=body))

        # `_bff_login` may have renewed the token: hand out the latest one.
        try:
            with open(token_file, encoding="utf-8") as fh:
                latest = json.load(fh)
        except (OSError, ValueError):
            latest = token_data
        for item in items:
            vin = item.get("vin")
            if not vin or vin in skip_vins:
                continue
            try:
                if not valid_vin(vin):
                    raise ValueError("invalid VIN")
                store_session(car_session_path(vin), latest)
            except (OSError, ValueError) as exc:
                # ValueError: a VIN that cannot name a folder (`valid_vin`). One such car must not hide the others of the
                # account; it is left out again when the cars are registered (audit item 42)
                _LOGGER.warning("Could not write the token of %s: %s", str(vin)[:40], exc)
        return items
    finally:
        shutil.rmtree(work, ignore_errors=True)


def change_account_password(session_path: str, phone: str, area_code: str, current: str, new: str, brand: Optional[str] = None,
                            login_type: str = "phone", *, env: Optional[dict] = None) -> dict:
    """Changes the password of the Ebro account (core/ebro_account.py) on the session its cars share, then signs in with the new
    one: the official app does the same, because the change closes the sessions of the old password.

    Returns {"changed": bool, "reason": the cloud's text when it refused, "token_data": the new session or None}. Raises
    RuntimeError("no_usertoken") when the stored session does not open (the account has to be connected again first), and lets
    network errors through. `env`: the account's channel and country (services/cloud_brand.py `account_env`). BLOCKING (network):
    call it from a thread."""
    ctx = cloud_brand.new_ctx(brand, area_code, env=env, token_path=session_path)
    ctx.state.token_lock = session_lock(session_path)
    user_token, _t_user_id = _bff_login(ctx)            # renews the access token when it expired
    if not user_token:
        raise RuntimeError("no_usertoken")
    answer = ebro_account.change_password(ctx, current, new)
    if not ebro_account.accepted(answer):
        return {"changed": False, "reason": ebro_account.refusal(answer), "token_data": None}
    try:
        # `phone`: what the account signs in with (its e-mail when `login_type` is "email")
        ok, token_data = cloud_brand.password_login(brand, phone, new, area_code, login_type)
    except OSError as exc:                 # network or LoginUnavailable: the password IS changed, only the new session is missing
        ok, token_data = False, type(exc).__name__
    if not ok or not isinstance(token_data, dict):
        _LOGGER.warning("The Ebro cloud took the new password but refused a login with it: %s", str(token_data)[:120],
                        extra={"telemetry": False})
        return {"changed": True, "reason": None, "token_data": None}
    store_session(session_path, token_data)
    return {"changed": True, "reason": None, "token_data": token_data}


def change_account_pin(ctx, current_pin: str, new_pin: str) -> dict:
    """Changes the car-control PIN of the Ebro account in the cloud (core/ebro_account.py), through the car `ctx` (the request names a
    car), then proves the new PIN with `checkPassword`: what this route answers on success is not known, and the PIN that matters is
    the one the cloud accepts.

    Returns {"changed": bool, "unconfirmed": bool, "reason": text or None, "code": the cloud's code}. Raises RuntimeError("no_usertoken")
    when the session does not open and CommandError when the current PIN is refused or locked (the same as a command). BLOCKING."""
    from app.core import taskid

    user_token, tuid = _bff_login(ctx)
    if not user_token:
        raise RuntimeError("no_usertoken")
    answer = ebro_account.change_pin(ctx, tuid, current_pin, new_pin)
    code = answer.get("code")
    _LOGGER.info("Ebro PIN change of %s answered code=%s", ctx.vin[-6:], code)
    if not ebro_account.pin_change_looks_accepted(answer):
        return {"changed": False, "unconfirmed": False, "reason": ebro_account.refusal(answer), "code": code}
    ctx.reset_pin_lockout()                                # new credentials: the old PIN's tries and taskId no longer apply
    try:
        taskid.mint_with_pin(ctx, tuid, new_pin)
    except CommandError as err:
        return {"changed": False, "unconfirmed": True, "reason": str(err), "code": code}
    ctx.invalidate_taskid()                                # the next command mints its own with the PIN it is given
    return {"changed": True, "unconfirmed": False, "reason": None, "code": code}


def rename_car_in_ebro(ctx, nickname: str) -> dict:
    """Changes the car's nickname in the Ebro account (core/ebro_account.py) and reads the account's list again to see it there:
    what the PUT answers on success is taken from the app (`code == 0`), and the list is the proof.

    Returns {"changed": bool, "unconfirmed": bool, "reason": text or None, "code": the cloud's code}. Raises RuntimeError("no_usertoken")
    when the session does not open. BLOCKING."""
    user_token, _t_user_id = _bff_login(ctx)
    if not user_token:
        raise RuntimeError("no_usertoken")

    def listed():
        return next((c for c in ebro_account.owner_cars(ctx) if str(c.get("vin", "")).upper() == ctx.vin.upper()), None)

    car = listed()
    if car is None:
        return {"changed": False, "unconfirmed": False, "reason": "el coche no aparece en la lista de la cuenta", "code": None}
    if car.get("nickname") == nickname:
        return {"changed": True, "unconfirmed": False, "reason": None, "code": None}
    answer = ebro_account.set_car_nickname(ctx, ctx.vin, nickname, car.get("defaultFlag"))
    code = answer.get("code")
    _LOGGER.info("Ebro nickname change of %s answered code=%s", ctx.vin[-6:], code)
    if not ebro_account.accepted(answer):
        return {"changed": False, "unconfirmed": False, "reason": ebro_account.refusal(answer), "code": code}
    now = (listed() or {}).get("nickname")
    return {"changed": now == nickname, "unconfirmed": now != nickname, "reason": None, "code": code}


# ───────────────────────── Resetting the password or the PIN with a code by SMS (core/ebro_reset.py) ─────────────────────────
def reset_open_session(ctx) -> str:
    """Make sure the account's session opens (renewing it if it expired) and return the `tUserId`. Raises RuntimeError("no_usertoken").
    BLOCKING."""
    user_token, t_user_id = _bff_login(ctx)
    if not user_token:
        raise RuntimeError("no_usertoken")
    return str(t_user_id or "")


def reset_captcha(ctx) -> dict:
    """A new puzzle from the cloud (see `ebro_reset.captcha_create`). BLOCKING."""
    reset_open_session(ctx)
    return ebro_reset.captcha_create(ctx)


def reset_send_sms(ctx, phone: str, area_code: str, module: str, token: str, secret_key: str, x: float) -> dict:
    """Check the puzzle and, if the piece fits, ask for the SMS. {"sent": bool, "captcha_failed": bool, "reason": text}. BLOCKING."""
    reset_open_session(ctx)
    verification = ebro_reset.captcha_check(ctx, token, secret_key, x)
    if verification is None:
        return {"sent": False, "captcha_failed": True, "reason": None}
    answer = ebro_reset.send_sms_code(ctx, phone, area_code, module, verification)
    _LOGGER.info("Ebro SMS code (%s) answered code=%s", module, answer.get("code"))
    if not ebro_reset.succeeded(answer):
        return {"sent": False, "captcha_failed": False, "reason": ebro_reset.refusal(answer)}
    return {"sent": True, "captcha_failed": False, "reason": None}


def reset_scene(ctx) -> dict:
    """The other brands: what Alibaba's captcha starts with (see `ebro_reset.captcha_scene`). BLOCKING."""
    reset_open_session(ctx)
    return ebro_reset.captcha_scene(ctx)


def reset_send_code(ctx, module: str, verification: str, *, phone: str | None = None, area_code: str = "",
                    email: str | None = None) -> dict:
    """The other brands: with Alibaba's captcha solved, ask for the code by e-mail (an e-mail account) or by SMS.
    {"sent": bool, "reason": text}. BLOCKING."""
    reset_open_session(ctx)
    if email:
        answer = ebro_reset.send_mail_code(ctx, email, module, verification)
    else:
        answer = ebro_reset.send_sms_code(ctx, phone or "", area_code, module, verification)
    _LOGGER.info("%s code by %s (%s) answered code=%s", ctx.brand, "e-mail" if email else "SMS", module, answer.get("code"))
    if not ebro_reset.succeeded(answer):
        return {"sent": False, "reason": ebro_reset.refusal(answer)}
    return {"sent": True, "reason": None}


def reset_pin_with_code(ctx, phone: str, area_code: str, code: str, new_pin: str, email: str | None = None) -> dict:
    """Set a new PIN with the code (by SMS, or by e-mail for an e-mail account), then prove it with `checkPassword`.
    {"changed", "unconfirmed", "reason"}. BLOCKING."""
    from app.core import taskid

    tuid = reset_open_session(ctx)
    if email:
        check, answer = ebro_reset.reset_pin_by_email(ctx, tuid, email, code, new_pin)
    else:
        check, answer = ebro_reset.reset_pin(ctx, tuid, phone, area_code, code, new_pin)
    _LOGGER.info("PIN reset of %s: %s code=%s, retrievePassword code=%s", ctx.vin[-6:], "mailCheck" if email else "smsCheck",
                 check.get("code"), None if answer is None else answer.get("code"))
    if answer is None:
        return {"changed": False, "unconfirmed": False, "reason": ebro_reset.refusal(check)}
    if not ebro_reset.succeeded(answer):
        return {"changed": False, "unconfirmed": False, "reason": ebro_reset.refusal(answer)}
    ctx.reset_pin_lockout()                                # a new PIN: the lockout the forgotten one caused no longer applies
    try:
        taskid.mint_with_pin(ctx, tuid, new_pin)
    except CommandError as err:
        return {"changed": False, "unconfirmed": True, "reason": str(err)}
    ctx.invalidate_taskid()
    return {"changed": True, "unconfirmed": False, "reason": None}


def reset_password_with_code(ctx, session_path: str, phone: str, area_code: str, code: str, new_password: str,
                             email: str | None = None) -> dict:
    """Set a new password with the code (by SMS, or by e-mail for an e-mail account), then sign in with it and keep the new
    session for every car of the account. {"changed", "reason", "token_data"}. BLOCKING."""
    reset_open_session(ctx)
    if email:
        answer = ebro_reset.reset_password_by_email(ctx, email, code, new_password)
    else:
        answer = ebro_reset.reset_password(ctx, phone, area_code, code, new_password)
    _LOGGER.info("%s password reset answered code=%s", ctx.brand, answer.get("code"))
    if not ebro_reset.succeeded(answer):
        return {"changed": False, "reason": ebro_reset.refusal(answer), "token_data": None}
    try:
        if email:
            ok, token_data = cloud_brand.password_login(ctx.brand, email, new_password, area_code, "email")
        else:
            ok, token_data = cloud_brand.password_login(ctx.brand, phone, new_password, area_code)
    except OSError as exc:                 # network or LoginUnavailable: the password IS changed, only the new session is missing
        ok, token_data = False, type(exc).__name__
    if not ok or not isinstance(token_data, dict):
        return {"changed": True, "reason": None, "token_data": None}
    store_session(session_path, token_data)
    return {"changed": True, "reason": None, "token_data": token_data}


def account_ctx(session_path: str, brand: Optional[str] = None, area_code: Optional[str] = None, *,
                env: Optional[dict] = None) -> CoreCtx:
    """A context on the account's shared session (no car): for what belongs to the account, not to a car."""
    ctx = cloud_brand.new_ctx(brand, area_code, env=env, token_path=session_path)
    ctx.state.token_lock = session_lock(session_path)
    return ctx


async def ensure_account_env(account: EbroAccount) -> Optional[dict]:
    """The channel and country of the account for a brand that takes them from its cloud's `defaultEnv` (services/cloud_brand.py):
    the stored ones, or, when the account has none yet, read from the cloud now and stored (in the row and on `account`). None,
    without asking anything, for a brand whose record has them (Ebro, Omoda/Jaecoo).

    Raises DefaultEnvError when the cloud does not give them (nothing is stored then). A brand not allowed on this server asks
    nothing either (None): building its context refuses it later, as it always has."""
    try:
        brand = cloud_brand.profile(account.brand)
    except ValueError:                                   # an unknown brand
        return None
    if not brand.needs_default_env:
        return None
    stored = cloud_brand.account_env(account)
    if stored:
        return stored
    env = await asyncio.get_running_loop().run_in_executor(CLOUD_EXECUTOR, cloud_brand.read_default_env, account.brand,
                                                           account.area_code)
    async with async_session_factory() as session:
        row = await session.get(EbroAccount, account.id)
        if row is not None:
            row.channel_id, row.country_id = env["channel_id"], env["country_id"]
            await session.commit()
    account.channel_id, account.country_id = env["channel_id"], env["country_id"]
    _LOGGER.info("Cloud settings of account %s read from its defaultEnv (channel %s, country %s)", account.id, env["channel_id"],
                 env["country_id"])
    return env
