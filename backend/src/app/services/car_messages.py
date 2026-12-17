"""«Mensajes del coche»: the three alerts the car leaves in the brand cloud's message centre that EVbro cannot see any other way —
the anti-theft alarm, a low 12 V battery and people or pets left inside — told as notices in Avisos (switch «Mensajes del coche»,
setting `notify_vehicle_faults`).

**Where they come from.** The cloud keeps a «Mensajes del vehículo» inbox per account (`POST {BFF}/message-center/v1/message/inbox/
inboxs/C/pagingToC`, `messageTypeCode: "vehicleMessage"`). Read in production on 15-12-2026 (docs/ebro-protocol.md, «¿Avisa la nube
cuando salta la alarma?»): 39 of 51 accounts had «Recordatorio de alarma antirrobo», 3 «Nivel de batería bajo… Ponga en marcha el
vehículo» and 2 «Se han dejado personas o animales domésticos…». The other kinds (low fuel, tyre pressure, scheduled charge, geofences,
failed remote orders) EVbro already tells from its own readings, or they are not worth a notice.

**How they are told apart.** By their words: every record has the same `senderType` (SYSTEM), `level` (NORMAL) and no `pageCode`, so
there is no code to go by. The texts are the cloud's, in Spanish in every account seen; **[DUDA]** whether an account in another
language gets them in that language (it would then not be recognised).

**When they are read.** Right after a successful read of one of the account's cars, with the session that read just used (no sign-in,
no token renewal: an account without a live token is skipped), at most once every `MIN_GAP` per account. So a message reaches EVbro
within the car's poll interval: up to an hour with the car parked (the intervals are not changed for this). Nothing is marked as read
(`isSetRead: false`): the official app sees them as before.

**Each message once.** Its id is kept in `alert_states` («carmsg:<id>») on the car it belongs to; only messages younger than
`MAX_AGE` are told, so the first read of an account does not bring back its old messages.

**Which car.** The text names the car by its VIN with part of it hidden by asterisks: matched against the account's cars; when that
does not settle it, the car whose read triggered this one.

**Not validated against a car on purpose** (AGENTS.md, rule 7): built from the messages already in the accounts. Whether «Alarma
antirrobo… activada» is the alarm going off or only being armed is not known for sure (by how few there are, it looks like going off).
"""
from __future__ import annotations

import asyncio
import datetime
import html
import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import delete, select

from app.core import ebro_auth as A
from app.core import wake
from app.core.http import READ_TIMEOUT_S, bff_post
from app.db.models import AlertState, Vehicle
from app.db.session import async_session_factory
from app.services.cloud_pool import CLOUD_EXECUTOR
from app.timeutil import utcnow

_LOGGER = logging.getLogger("app.services.car_messages")

INBOX_PATH = "/message-center/v1/message/inbox/inboxs/C/pagingToC"
PAGE_SIZE = 20                                     # the newest ones: an account gets a few a day at most
MIN_GAP = 300                                      # seconds between two reads of the same account (driving reads come every minute)
MAX_AGE = datetime.timedelta(hours=6)              # older messages are not told (first read, a server that was down)
KEY_PREFIX = "carmsg:"
KEEP_KEYS = datetime.timedelta(days=2)             # ids older than MAX_AGE are never told again: their keys can go

ANTI_THEFT, LOW_12V, OCCUPANT = "anti_theft", "low_12v", "occupant"

_last_read: Dict[str, float] = {}                  # account (its session file) → time.monotonic() of the last read
_TASKS: set = set()


@dataclass(frozen=True)
class CarMessage:
    """One message of the cloud's inbox that EVbro tells."""
    id: str
    kind: str
    sent_at: datetime.datetime                     # UTC, naive
    text: str                                      # the cloud's text without its HTML (kept in the log, not in the notice)


def _plain(text: Any) -> str:
    """The text without HTML, accents or case, for matching."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", str(text or "")))
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", text).strip().lower()


def classify(title: Any, content: Any) -> Optional[str]:
    """Which of the three kinds a message is (by the cloud's own words, seen on 15-12-2026), or None."""
    t, c = _plain(title), _plain(content)
    if "alarma antirrobo" in t or "alarma antirrobo" in c:
        return ANTI_THEFT
    if "seres vivos" in t or "personas o animales" in c:
        return OCCUPANT
    if "nivel de bateria bajo" in c and "combustible" not in c:
        return LOW_12V
    return None


def sent_time(value: Any) -> Optional[datetime.datetime]:
    """`sendTime`: milliseconds since 1970 as a string (seen 15-12-2026) → UTC naive datetime."""
    text = str(value if value is not None else "").strip()
    if not text.isdigit():
        return None
    try:
        return datetime.datetime.fromtimestamp(int(text) / 1000, datetime.timezone.utc).replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):
        return None


def parse(records: Iterable[Any]) -> List[CarMessage]:
    """The records of an inbox page that EVbro tells."""
    out = []
    for r in records or []:
        if not isinstance(r, dict) or not r.get("id"):
            continue
        kind = classify(r.get("title"), r.get("content"))
        when = sent_time(r.get("sendTime"))
        if kind and when:
            out.append(CarMessage(id=str(r["id"])[:100], kind=kind, sent_at=when,
                                  text=re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(r.get("content") or "")))).strip()))
    return out


def car_of(text: str, vins: List[str], fallback: str) -> str:
    """The account's car a message talks about: its VIN in the text has some characters hidden with «*»."""
    if len(vins) == 1:
        return vins[0]
    for whole in re.findall(r"\b[A-HJ-NPR-Z0-9]{17}\b", text or ""):
        if whole in vins:
            return whole
    # How many characters the cloud hides is not known for sure: the visible start and end are what count
    for start, end in re.findall(r"\b([A-Z0-9]{3,})\*+([A-Z0-9]{2,})\b", text or ""):
        hits = [v for v in vins if v.startswith(start) and v.endswith(end)]
        if len(hits) == 1:
            return hits[0]
    return fallback


def fetch(ctx) -> Optional[List[dict]]:
    """The newest records of the account's «Mensajes del vehículo», or None. Blocking: run it in the cloud executor. Only with a live
    access token (the read that just ran renewed it): no sign-in and no renewal here."""
    age, life = wake._eta_token(ctx)
    if age < 0 or not life or age >= life - 60:
        return None
    token = wake._access_token(ctx)
    if not token:
        return None
    headers = A.headers_post(INBOX_PATH, ctx=ctx, extra={"Authorization": f"Bearer {token}",
                                                         "Content-Type": "application/json; charset=UTF-8"})
    answer = bff_post(ctx, INBOX_PATH, {"messageTypeCode": "vehicleMessage", "isSetRead": False, "pageNo": 1, "pageSize": PAGE_SIZE},
                      headers=headers, timeout=READ_TIMEOUT_S)
    data = answer.get("data") if isinstance(answer, dict) else None
    records = data.get("records") if isinstance(data, dict) else None
    return [r for r in records if isinstance(r, dict)] if isinstance(records, list) else None


def after_read(poller, vin: str) -> None:
    """Called after a successful read of `vin`: reads its account's messages in the background, at most once every MIN_GAP."""
    ctx = poller.known_context(vin)
    account = str(getattr(ctx, "token_path", "") or "")
    if ctx is None or not account:
        return
    now = time.monotonic()
    if now - _last_read.get(account, -MIN_GAP) < MIN_GAP:
        return
    _last_read[account] = now
    task = asyncio.ensure_future(_check(poller, vin, ctx, account))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def _check(poller, vin: str, ctx, account: str) -> None:
    try:
        async with poller.cloud_lock(vin):
            records = await asyncio.get_running_loop().run_in_executor(CLOUD_EXECUTOR, fetch, ctx)
        if records is None:
            return
        vins = [v for v, c in poller.contexts().items() if str(getattr(c, "token_path", "") or "") == account] or [vin]
        await tell(parse(records), vins, vin)
    except Exception as err:  # noqa: BLE001 — a failed read of the inbox must never touch the car's read
        _LOGGER.info("Messages of the car %s not read: %s", vin[-6:], type(err).__name__)


async def tell(messages: List[CarMessage], vins: List[str], fallback: str, now: Optional[datetime.datetime] = None) -> int:
    """Sends the notice of each message not told yet; returns how many. The keys are written before sending, so a failure while
    sending does not repeat the notice on the next read."""
    from app.services.notification_service import NotificationService

    now = now or utcnow()
    fresh = [m for m in messages if now - MAX_AGE <= m.sent_at <= now + datetime.timedelta(minutes=10)]
    to_send = []
    async with async_session_factory() as session:
        await session.execute(delete(AlertState).where(AlertState.vin.in_(vins), AlertState.key.like(KEY_PREFIX + "%"),
                                                       AlertState.sent_at < now - KEEP_KEYS))
        for m in fresh:
            car = car_of(m.text, vins, fallback)
            key = KEY_PREFIX + m.id
            known = (await session.execute(select(AlertState.id).where(AlertState.vin.in_(vins), AlertState.key == key))).first()
            if known:
                continue
            vehicle = (await session.execute(select(Vehicle).where(Vehicle.vin == car))).scalar_one_or_none()
            if vehicle is None:
                continue
            session.add(AlertState(vin=car, key=key, sent_at=now))
            to_send.append((m, car, vehicle.name))
        await session.commit()
    for m, car, name in to_send:
        minutes = int((now - m.sent_at).total_seconds() // 60)
        _LOGGER.info("Message of the car %s: %s (%s min ago)", car[-6:], m.kind, minutes)
        await NotificationService.notify_car_message(name, m.kind, minutes, vin=car, tag=f"car_message:{m.id}")
    return len(to_send)
