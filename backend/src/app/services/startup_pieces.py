"""The secondary pieces of the start-up, each on its own (operations audit A4).

The polling loop is what every user depends on; the MQTT publishing, the managers' MQTT links, the charge manager's warm-up, the
car's live channel, Traccar, the admin console and the anonymous reports are not. They used to start one after the other with no
guard of their own: one failing (a broken link row, a database hiccup at that very second, a bug) stopped the start-up there,
the polling loop never started and nothing tried again.

`run()` starts one piece inside its own guard: a failure is logged with its trace, remembered here and retried later by
`retry_due()`, which rides on the polling loop's periodic jobs. `failed()` is what `ops_status.problems` tells the operator.
Retrying stops the piece first (`stop`), so a half-started piece is not started twice.
"""
from __future__ import annotations

import dataclasses
import logging
import time
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from app.i18n import M, Message

_LOGGER = logging.getLogger(__name__)

RETRY_EVERY_S = 300.0          # a failed piece is tried again every 5 minutes

# What the operator reads about each piece (`ops_status.problems`)
LABELS: Dict[str, Message] = {
    "initialize": M("la carga inicial de los coches"),
    "mqtt_publisher": M("la publicación MQTT del servidor"),
    "mqtt_hub": M("las conexiones MQTT de los gestores"),
    "charge_manager": M("el gestor de carga"),
    "car_events": M("el canal en directo del coche"),
    "traccar": M("la conexión con Traccar"),
    "console": M("la consola de administración"),
    "usage_reports": M("los informes anónimos"),
}


@dataclasses.dataclass
class _Failure:
    start: Callable[[], Awaitable[None]]
    stop: Optional[Callable[[], Awaitable[None]]]
    retry_s: float
    error: str
    since: float
    last_try: float


_failed: Dict[str, _Failure] = {}


async def run(name: str, start: Callable[[], Awaitable[None]], stop: Optional[Callable[[], Awaitable[None]]] = None,
              retry_s: float = RETRY_EVERY_S) -> bool:
    """Starts one piece; True when it started. Never raises (except a cancellation)."""
    now = time.monotonic()
    try:
        await start()
    except Exception as exc:                                  # noqa: BLE001 — remembered, logged with its trace and retried
        previous = _failed.get(name)
        _failed[name] = _Failure(start, stop, retry_s, f"{type(exc).__name__}: {exc}"[:200],
                                 previous.since if previous else now, now)
        _LOGGER.exception("Start-up piece '%s' failed; the rest goes on and it is tried again in %d s", name, int(retry_s))
        return False
    if _failed.pop(name, None) is not None:
        _LOGGER.warning("Start-up piece '%s' started on a later attempt", name)
    return True


async def retry_due(now: Optional[float] = None) -> None:
    """Tries again each failed piece whose turn has come (a periodic job of the polling loop). Never raises."""
    now = time.monotonic() if now is None else now
    for name, failure in list(_failed.items()):
        if now - failure.last_try < failure.retry_s:
            continue
        failure.last_try = now
        if failure.stop is not None:
            try:
                await failure.stop()                          # whatever half-started must not be started twice
            except Exception:                                 # noqa: BLE001
                _LOGGER.debug("Stopping piece '%s' before retrying it failed", name, exc_info=True)
        await run(name, failure.start, failure.stop, failure.retry_s)


def is_failed(name: str) -> bool:
    return name in _failed


def failed() -> List[Tuple[str, Message]]:
    """(name, label) of every piece that has not started, for the operator."""
    return [(name, LABELS.get(name, M(name))) for name in sorted(_failed)]


def details() -> Dict[str, str]:
    """name → the error of its last attempt (for the log or the console; no secrets: exception type and message)."""
    return {name: failure.error for name, failure in _failed.items()}


def clear() -> None:
    """Tests, and a process that starts the pieces again from scratch."""
    _failed.clear()


reset_state = clear              # the name every module with state in memory offers (structure audit A2)
