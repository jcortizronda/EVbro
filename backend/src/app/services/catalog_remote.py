"""The online catalogue, as this installation uses it: its administrator chooses in the console (or when creating the first
administrator) whether the catalogue is only its own or the online one of another EVbro server, normally the project's
(`CatalogRemote`, one row).

* `connect_default` signs up to `CATALOG_DEFAULT_URL` with one click (`/api/catalog/online/signup` there) and switches to online.
* With a link (`https://server#key`, or a bare `ebc_…` key for the default server), `sync` downloads the approved entries once a day
  and keeps them as a read-only mirror (`catalog_entries.origin = remote`), and every proposal of its users is also forwarded to that
  server's review queue (`maybe_forward`). Without a valid link, nothing changes: the server keeps working with what it has and the
  console shows the error.

The other end (issuing keys, serving the export, receiving proposals) is the catalogue server the link points to (`CATALOG_DEFAULT_URL` by default).
The HTTP calls go through `_http`, a small function the tests replace.
"""
from __future__ import annotations

import datetime
import logging
from typing import Any, Dict, Optional, Tuple

import aiohttp
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import AppSetting, CatalogEntry, CatalogFitment, CatalogRemote
from app.services import catalog
from app.services.parts import CATEGORY_BY_KEY, POSITIONS
from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

KEY_PREFIX = "ebc_"
EXPORT_PATH = "/api/catalog/online/export"
PROPOSE_PATH = "/api/catalog/online/propose"
SIGNUP_PATH = "/api/catalog/online/signup"
SIGNUP_FORMAT = "evbro-catalog-signup/1"
DECIDED_SETTING = "catalog_decided"     # "1" once the administrator has answered «own or online» (absent = ask in the console)
SOURCES = ("own", "remote")
TIMEOUT_S = 30
KEY_REFUSED = "La clave no es válida o ha caducado."     # `last_error` when the online server answers 401 to the stored key


def _now() -> datetime.datetime:
    return utcnow()


class RemoteError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


def make_link(public_url: str, key: str) -> str:
    return f"{public_url.rstrip('/')}#{key}"


def parse_link(link: str) -> Tuple[str, str]:
    """`https://server#key` → (base url, key). A bare key belongs to `CATALOG_DEFAULT_URL`. Raises RemoteError otherwise."""
    text = (link or "").strip()
    if text.startswith(KEY_PREFIX) and "#" not in text:
        default = (settings.CATALOG_DEFAULT_URL or "").strip().rstrip("/")
        if not default:
            raise RemoteError(422, "Este servidor no tiene catálogo en línea por defecto: pega el enlace completo (https://servidor#clave).")
        text = f"{default}#{text}"
    url, _, key = text.partition("#")
    url, key = url.strip().rstrip("/"), key.strip()
    if not url.startswith(("http://", "https://")) or not key.startswith(KEY_PREFIX) or len(key) < 20:
        raise RemoteError(422, "Pega la clave del catálogo (empieza por ebc_) o el enlace completo (https://servidor#clave).")
    return url, key


def default_server() -> Optional[str]:
    return (settings.CATALOG_DEFAULT_URL or "").strip().rstrip("/") or None


# ───────────────────────── self-hosted server: source and mirror ─────────────────────────
async def get_config(session: AsyncSession) -> CatalogRemote:
    row = await session.get(CatalogRemote, 1)
    if row is None:
        row = CatalogRemote(id=1, source="own")
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return row


def _server_of(link: Optional[str]) -> Optional[str]:
    try:
        return parse_link(link)[0] if link else None
    except RemoteError:
        return None


def can_reconnect(c: CatalogRemote) -> bool:
    """The stored key is one of the default catalogue and that server refused it at the last download (a key obtained with one
    click expires there when nothing uses it for months): `connect_default` may sign this server up again."""
    return bool(c.link) and c.last_error == KEY_REFUSED and _server_of(c.link) == default_server()


def serialize_config(c: CatalogRemote) -> Dict[str, Any]:
    return {"source": c.source, "has_link": bool(c.link), "server": _server_of(c.link), "default_server": default_server(),
            "last_sync_at": c.last_sync_at.isoformat() if c.last_sync_at else None,
            "last_error": c.last_error, "entries": c.entries or 0, "can_reconnect": can_reconnect(c)}


async def is_decided(session: AsyncSession) -> bool:
    row = await session.get(AppSetting, DECIDED_SETTING)
    return bool(row and row.value == "1")


async def mark_decided(session: AsyncSession) -> None:
    row = await session.get(AppSetting, DECIDED_SETTING)
    if row is None:
        session.add(AppSetting(key=DECIDED_SETTING, value="1"))
    else:
        row.value = "1"
    await session.commit()


async def config_state(session: AsyncSession) -> Dict[str, Any]:
    """What the console shows: the source, plus whether to ask the «own or online» question."""
    return {**serialize_config(await get_config(session)), "decided": await is_decided(session)}


async def set_config(session: AsyncSession, source: str, link: Optional[str]) -> CatalogRemote:
    """`link` None keeps the stored one; "" removes it."""
    if source not in SOURCES:
        raise RemoteError(422, "Origen no válido: own o remote.")
    c = await get_config(session)
    if link is not None:
        if link.strip():
            url, key = parse_link(link)                        # validates; a bare key is stored with the default server
            c.link = make_link(url, key)
        else:
            c.link = None
    if source == "remote" and not c.link:
        raise RemoteError(422, "Para usar el catálogo en línea pega tu clave (ebc_…) o el enlace completo.")
    c.source = source
    c.last_error = None
    await session.commit()
    await mark_decided(session)
    return c


async def _sign_up() -> str:
    """A key of its own for this server at the default catalogue, as a link to store. Raises RemoteError when it gives none."""
    base = default_server()
    if not base:
        raise RemoteError(409, "Este servidor no tiene catálogo del proyecto configurado (CATALOG_DEFAULT_URL vacía).")
    try:
        status, body = await _http("POST", base + SIGNUP_PATH, None, {"format": SIGNUP_FORMAT})
    except Exception as ex:                                     # noqa: BLE001 — network errors are reported, not raised
        raise RemoteError(502, f"No se pudo conectar con el catálogo del proyecto: {str(ex)[:180]}") from ex
    if status == 429:
        raise RemoteError(429, "El catálogo del proyecto ha recibido demasiadas altas; inténtalo más tarde.")
    key = body.get("key") if status == 200 and isinstance(body, dict) else None
    if not isinstance(key, str) or not key.startswith(KEY_PREFIX):
        raise RemoteError(502, f"El catálogo del proyecto no ha dado de alta este servidor ({status}). Puedes pedir una clave y pegarla aquí.")
    return make_link(base, key)


async def connect_default(session: AsyncSession) -> CatalogRemote:
    """One click: sign up to the project's catalogue (`CATALOG_DEFAULT_URL`), store the key and switch to online.

    With a key already stored it just switches to online. The first download is attempted at once; if it fails, the error stays in
    the config (the daily sync retries) and the connection is kept. One exception: when the stored key is one of that same
    catalogue and it refuses it (a key obtained with one click expires there after months without use: a server that went back
    to its own catalogue for a while, or was switched off), this server signs up again and the new key replaces the old one.
    Only here, on the administrator's click: the daily sync never signs up by itself."""
    c = await get_config(session)
    if not c.link:
        c.link = await _sign_up()
    c.source = "remote"
    c.last_error = None
    await session.commit()
    await mark_decided(session)
    try:
        await sync(session)
    except RemoteError:
        pass                                                    # recorded in c.last_error
    c = await get_config(session)
    if can_reconnect(c):
        c.link = await _sign_up()                               # a failure is told to the administrator; the old key stays stored
        c.last_error = None
        await session.commit()
        try:
            await sync(session)
        except RemoteError:
            pass
    return await get_config(session)


async def _http(method: str, url: str, key: Optional[str], payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Any]:
    """One request to the online server (`key` None: no credentials, for the sign-up). Replaced in tests."""
    timeout = aiohttp.ClientTimeout(total=TIMEOUT_S)
    async with aiohttp.ClientSession(timeout=timeout, headers={"Authorization": f"Bearer {key}"} if key else {}) as s:
        async with s.request(method, url, json=payload) as r:
            try:
                body = await r.json(content_type=None)
            except Exception:                                   # noqa: BLE001 — a proxy error page, for example
                body = None
            return r.status, body


async def _clear_mirror(session: AsyncSession) -> None:
    ids = (await session.execute(select(CatalogEntry.id).where(CatalogEntry.origin == "remote"))).scalars().all()
    if ids:
        await session.execute(delete(CatalogFitment).where(CatalogFitment.entry_id.in_(ids)))     # SQLite does not cascade
        await session.execute(delete(CatalogEntry).where(CatalogEntry.id.in_(ids)))


async def sync(session: AsyncSession) -> Dict[str, Any]:
    """Downloads the online catalogue and replaces the mirror. Records the outcome in the config row either way."""
    c = await get_config(session)
    if not c.link:
        raise RemoteError(409, "No hay enlace del catálogo en línea.")
    url, key = parse_link(c.link)
    try:
        status, body = await _http("GET", url + EXPORT_PATH, key)
    except Exception as ex:                                     # noqa: BLE001 — network errors are reported, not raised
        c.last_error = f"No se pudo conectar: {str(ex)[:180]}"
        await session.commit()
        raise RemoteError(502, c.last_error) from ex
    if status == 401:
        c.last_error = KEY_REFUSED
    elif status != 200 or not isinstance(body, dict) or body.get("format") != "evbro-catalog/2":
        c.last_error = f"Respuesta inesperada del servidor ({status})."
    else:
        c.last_error = None
    if c.last_error:
        await session.commit()
        # the other server refused our key: 424, never 401 (that one means «no session here» and the console went back to its sign-in)
        raise RemoteError(502 if status != 401 else 424, c.last_error)

    await _clear_mirror(session)
    count = 0
    for d in body.get("entries") or []:
        if not isinstance(d, dict) or d.get("category") not in CATEGORY_BY_KEY:
            continue
        fits = [f for f in (d.get("fitments") or []) if isinstance(f, dict) and (f.get("model") or "").strip()] or [{"model": d.get("model")}]
        if not (fits[0].get("model") or "").strip():
            continue
        e = CatalogEntry(model=str(fits[0]["model"])[:80], make=(str(fits[0].get("make") or "")[:50] or None), years=(str(fits[0].get("years") or "")[:20] or None),
                         oem_reference=(str(fits[0].get("oem_reference") or "")[:120] or None),
                         category=d["category"], position=d.get("position") if d.get("position") in POSITIONS else None,
                         name=str(d.get("name") or CATEGORY_BY_KEY[d["category"]].get("label", d["category"]))[:150],
                         brand=(str(d.get("brand") or "")[:80] or None), reference=(str(d.get("reference") or "")[:120] or None),
                         spec=(str(d.get("spec") or "")[:120] or None),
                         quantity=float(d["quantity"]) if isinstance(d.get("quantity"), (int, float)) else None,
                         notes=(str(d.get("notes") or "")[:2000] or None), source=d.get("source") if d.get("source") in ("manual", "invoice", "photo") else "manual",
                         status="approved", confirmations=int(d.get("confirmations") or 0), reviewed_at=_now(),
                         origin="remote", remote_id=d.get("id") if isinstance(d.get("id"), int) else None)
        session.add(e)
        await session.flush()
        for f in fits[:catalog.MAX_FITMENTS]:
            session.add(CatalogFitment(entry_id=e.id, make=(str(f.get("make") or "")[:50] or None), model=str(f["model"])[:80], years=(str(f.get("years") or "")[:20] or None),
                                       oem_reference=(str(f.get("oem_reference") or "")[:120] or None)))
        count += 1
    c.entries, c.last_sync_at, c.last_error = count, _now(), None
    await session.commit()
    _LOGGER.info(f"Online catalogue synced: {count} entries from {url}")
    return {"entries": count, "server": url}


async def sync_if_enabled(session: AsyncSession) -> None:
    c = await get_config(session)
    if c.source == "remote" and c.link:
        try:
            await sync(session)
        except RemoteError as ex:
            _LOGGER.warning(f"Online catalogue: {ex.detail}")


async def maybe_forward(session: AsyncSession, entry: CatalogEntry) -> None:
    """In online mode a new local proposal is also sent to the online server's queue; a failure never breaks the local proposal."""
    c = await get_config(session)
    if c.source != "remote" or not c.link:
        return
    try:
        url, key = parse_link(c.link)
        payload = {k: v for k, v in (await catalog.serialize_one(session, entry)).items()
                   if k in ("category", "position", "name", "brand", "reference", "oem_reference", "spec", "quantity", "source", "fitments")}
        status, _ = await _http("POST", url + PROPOSE_PATH, key, payload)
        if status == 200:
            entry.forwarded_at = _now()
            await session.commit()
        else:
            _LOGGER.warning(f"The online catalogue rejected proposal {entry.id} ({status}).")
    except Exception as ex:                                     # noqa: BLE001 — forwarding is best effort
        _LOGGER.warning(f"Could not send proposal {entry.id} to the online catalogue: {ex}")
