"""Which cloud each Ebro account talks to: the brand registry of `core/brands.py` with this server's overrides.

Every place that builds a `CoreCtx`, logs in or opens the car's MQTT channel takes its constants from here, by the brand of the
account (`ebro_accounts.brand`). For Ebro the server's settings still win over the registry, as before brands existed:
`EBRO_BFF_HOST`, `EBRO_TSP_HOST`, `EBRO_CHANNEL_ID`, `CAR_MQTT_HOST` and the `TSP_APP_ID` environment variable.

Any other brand is refused while `EXTRA_BRANDS_ENABLED` is off (the default): no account can use one (phases 1 and 2 of opening
EVbro to Omoda/Jaecoo and Chery; docs/ebro-protocol.md, «Marcas de la plataforma legend»).

A brand whose record leaves the channel and the country to the cloud (Chery: `Brand.needs_default_env`) gets them from its
`defaultEnv` when the account is connected (`read_default_env`), as its app does; they are kept with the account
(`ebro_accounts.channel_id`/`country_id`) and handed back here as `env` whenever a context of that account is built. Ebro and
Omoda/Jaecoo never ask it, and their accounts keep both columns empty.
"""
from __future__ import annotations

import dataclasses
import functools
from typing import Any, Callable, Optional

from app.config import settings
from app.core import brands, default_env, ebro_login, tsp_sign
from app.core.brands import DEFAULT_BRAND, Brand, BrandIncomplete
from app.core.context import CoreCtx
from app.core.default_env import DefaultEnvError


class BrandNotEnabled(ValueError):
    """A brand other than Ebro while `EXTRA_BRANDS_ENABLED` is off."""


def check(key: str | None) -> str:
    """The brand's key, refused when it is unknown (ValueError) or not enabled on this server (BrandNotEnabled). Empty = Ebro."""
    key = key or DEFAULT_BRAND
    if key not in brands.BRANDS:
        raise ValueError(f"unknown brand {key!r}")
    if key != DEFAULT_BRAND and not settings.EXTRA_BRANDS_ENABLED:
        raise BrandNotEnabled(f"brand {key!r} is not enabled on this server")
    return key


def profile(key: str | None = None) -> Brand:
    """The brand's constants as this server uses them: the registry's, with the server's settings on top for Ebro."""
    key = check(key)
    brand = brands.get(key)
    if key == DEFAULT_BRAND:
        brand = dataclasses.replace(brand, bff_host=settings.EBRO_BFF_HOST, tsp_host=settings.EBRO_TSP_HOST,
                                    channel_id=settings.EBRO_CHANNEL_ID, mqtt_host=settings.CAR_MQTT_HOST,
                                    mqtt_port=settings.CAR_MQTT_PORT, tsp_app_id=tsp_sign.APP_ID)
    return brand


def offered() -> list[dict]:
    """The brands an account can be connected with on this server, for the connection form: only Ebro while EXTRA_BRANDS_ENABLED
    is off; with it on, also every brand whose password login and constants are known."""
    keys = [DEFAULT_BRAND] + ([k for k in brands.BRANDS if k != DEFAULT_BRAND] if settings.EXTRA_BRANDS_ENABLED else [])
    out = []
    for key in keys:
        brand = profile(key)
        if brand.can_sign_in():
            out.append({"key": key, "login_types": list(brand.login_types), "pin_length": brand.pin_length})
    return out


def dept_id(brand: Brand, area_code: str | None) -> str:
    """The `DEPT-ID` the account's requests carry: the brand's own when it has one (Ebro: always "34", as verified), otherwise the
    country calling code stored with the account, as the brand's app sends the user's (Omoda/Jaecoo). Empty = core's default."""
    if brand.dept_id is not None:
        return brand.dept_id
    return "".join(ch for ch in str(area_code or "") if ch.isdigit()).lstrip("0")


def new_ctx(key: str | None = None, area_code: str | None = None, *, env: Optional[dict] = None, **kwargs) -> CoreCtx:
    """A `CoreCtx` for the brand. `area_code` is the account's: it only matters to a brand without a DEPT-ID of its own. `env` is
    the account's stored channel and country (`account_env`): it only matters to a brand that leaves them to `defaultEnv`, and
    without it such a brand raises BrandIncomplete. `kwargs` carry the rest (vin, token_path…)."""
    brand = profile(key)
    fields = brand.ctx_fields(env)
    fields["dept_id"] = dept_id(brand, area_code)
    return CoreCtx(**fields, **kwargs)


def apply(ctx: CoreCtx, key: str | None, area_code: str | None = None, env: Optional[dict] = None) -> bool:
    """Point an existing context at the brand (a car's context is made for Ebro before its account is known). True when the brand
    (or the channel or country of its account) changed; the cached taskId is dropped then, since it belongs to the other cloud.
    Raises like `check` for a brand not allowed, and like `new_ctx` for one whose account has no channel and country stored."""
    brand = profile(key)
    wanted = brand.ctx_fields(env)
    wanted["dept_id"] = dept_id(brand, area_code)
    if ctx.brand == wanted["brand"]:          # made for this brand already (new_ctx): only the account's own values may change
        ctx.dept_id = wanted["dept_id"]
        if (ctx.channel_id, ctx.country_id) == (wanted["channel_id"], wanted["country_id"]):
            return False
        ctx.channel_id, ctx.country_id = wanted["channel_id"], wanted["country_id"]
        ctx.invalidate_taskid()
        return True
    for name, value in wanted.items():
        setattr(ctx, name, value)
    ctx.invalidate_taskid()
    return True


def login_kwargs(key: str | None = None) -> dict:
    """The brand's arguments for `ebro_login.login_with_password`/`password_login` (host, tenant and app version). The login needs
    no channel or country: a brand that takes them from `defaultEnv` signs in without them."""
    brand = profile(key)
    brand.require_fixed()
    kwargs = {"host": brand.bff_host, "tenant_code": brand.login_tenant_code}
    if brand.app_version:
        kwargs["app_version"] = brand.app_version
    return kwargs


# ───────────────────────── the account's channel and country, from the cloud's defaultEnv ─────────────────────────
def account_env(account: Any) -> Optional[dict]:
    """The channel and country stored with an account (`ebro_accounts.channel_id`/`country_id`), or None when it has none (every
    Ebro and Omoda/Jaecoo account)."""
    channel, country = getattr(account, "channel_id", None), getattr(account, "country_id", None)
    return {"channel_id": channel, "country_id": country} if channel and country else None


def with_account_env(fn: Callable, account: Any) -> Callable:
    """`fn` with the account's stored channel and country as its `env` keyword, or `fn` itself when the account has none: the calls
    of an Ebro or Omoda/Jaecoo account stay exactly as they were."""
    env = account_env(account)
    return functools.partial(fn, env=env) if env else fn


def read_default_env(key: str | None, area_code: str | None = None) -> Optional[dict]:
    """The channel and country of an account of the brand, from the cloud's `defaultEnv` (core/default_env.py), signed and
    headed as the brand's app does: {"channel_id", "country_id"}. None, without asking anything, for a brand whose record has both
    (Ebro, Omoda/Jaecoo).

    Raises DefaultEnvError when the cloud gives none, and when it names an environment other than production: the record's
    signing secret is the production one, and signing with it elsewhere would never work. BLOCKING (network)."""
    brand = profile(key)
    if not brand.needs_default_env:
        return None
    brand.require_fixed()
    found = default_env.fetch(brand.bff_host, tenant_code=brand.login_tenant_code, app_version=brand.app_version or "",
                              sign_secret=brand.bff_sign_secret, sign_nonce=brand.bff_sign_nonce,
                              dept_id=dept_id(brand, area_code))
    if found["tsp_env"] not in ("", default_env.PRODUCTION_ENV):
        raise DefaultEnvError(f"the cloud names environment {found['tsp_env']!r}, not production")
    return {"channel_id": found["channel_id"], "country_id": found["country_id"]}


def check_login(key: str | None, login_type: str = "phone") -> Brand:
    """The brand, refused when it cannot sign in with a password (BrandIncomplete) or not with this kind of identifier (ValueError).
    Raises like `check` for a brand not allowed."""
    brand = profile(key)
    if not brand.can_sign_in():
        raise BrandIncomplete(f"brand {brand.key!r} has no known password login")
    if login_type not in brand.login_types:
        raise ValueError(f"brand {brand.key!r} does not sign in by {login_type!r}")
    return brand


def password_login(key: str | None, identifier: str, password: str, area_code: str,
                   login_type: str = "phone") -> tuple[bool, dict | str]:
    """The password login of an account of the brand (core/ebro_login.py): Ebro's verified phone login exactly as before, or the
    brand's current form login, by phone or by e-mail. Returns and raises like `ebro_login.password_login`, plus `check_login`'s
    refusals."""
    brand = check_login(key, login_type)
    if brand.login_form == "query":
        return ebro_login.password_login(identifier, password, area_code, **login_kwargs(key))
    return ebro_login.form_password_login(identifier, password, area_code, login_type=login_type, **login_kwargs(key))


def login_with_password(key: str | None, identifier: str, password: str, area_code: str, login_type: str = "phone") -> dict:
    """Like `password_login`, but the session or RuntimeError with the cloud's answer (as `ebro_login.login_with_password`)."""
    brand = check_login(key, login_type)
    if brand.login_form == "query":
        return ebro_login.login_with_password(identifier, password, area_code, **login_kwargs(key))
    ok, res = password_login(key, identifier, password, area_code, login_type)
    if ok and isinstance(res, dict):
        return res
    raise RuntimeError(str(res))
