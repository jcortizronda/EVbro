"""How an order to the car ended, in the same words wherever EVbro shows it (the owner, 12-12-2026: «los textos son diferentes
según lo que se comande. Debería ser estandarizado»).

An order has three moments: EVbro sends it, the car's cloud accepts it, and the car answers over its own channel
(`services/car_events.py`). The page tells them with one notice, always in the same words (`core/commands.js`):

    «X: enviando…» → «X: enviado, esperando al coche» → «X: ejecutado y confirmado»
                                                      | «X: el coche no ha podido. <why>»
                                                      | «X: el coche no ha contestado. <how it is now>»

This module is the server's half: what the car answered as data (`outcome`, `reason_codes`), why it could not in words
(`reason_message`), and the line of an order in the Cronología (`timeline_text`).

**Why it could not.** The car answers a failed order with a list of numeric codes. Their meaning comes from the dictionary the
car's cloud itself serves to its app (`GET {BFF}/tsp/dictConfig/c/allErrorCodes`, read on 12-12-2026 with the owner's account:
142 codes), reworded here in a few plain sentences; a code that is not here is shown as its number. Code 95 («vehicle powered on
and not remotely started») is by far the usual one (34 orders in the 45 days before), shown until then as the raw list
(«([{'code': '95', 'modelId': '0'}])»).
"""
from __future__ import annotations

import datetime
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.i18n import M, Message, _
from app.timeutil import utcnow
from app.vehicle.constants import CMD_RESULT_APPLIED, CMD_RESULT_ASYNC_RUNNING
from app.vehicle.telemetry import command_outcome, format_command_result

APPLIED, FAILED, RUNNING, UNKNOWN = "applied", "failed", "running", "unknown"

# An accepted order without an answer of the car is still «waiting» for this long in the Cronología; after it, the car did not
# answer (the page waits less, `ORDER_WAIT_MS`, and then reads the car)
WAITING = datetime.timedelta(minutes=2)

_ON = "El coche está encendido."
_MOVING = "El coche está en marcha."
_UNLOCKED = "El coche no está cerrado."
_DOOR = "Hay una puerta abierta."
_TRUNK = "El maletero está abierto."
_BONNET = "El capó está abierto."
_NOT_IN_P = "El cambio no está en P."
_SUNROOF_FIRST = "Cierra primero el techo."
_SUNROOF_BUSY = "El techo se está moviendo."
_WINDOW_BLOCKED = "Una ventanilla ha encontrado un obstáculo."
_WINDOW_BUSY = "Una ventanilla se está moviendo."
_WINDOW_RESET = "Una ventanilla necesita subirse y bajarse a mano una vez."
_LATE = "El coche no ha respondido a tiempo."
_LOW_12V = "La batería de 12 V está baja."
_LOW_BATTERY = "La batería de alta tensión está baja."
_UPDATING = "El coche se está actualizando."

# The car's code → why, in a sentence (see the module's docstring for where the meanings come from)
REASONS: Dict[str, str] = {
    "2": _ON, "4": _ON, "6": _ON, "17": _ON, "31": _ON, "73": _ON, "95": _ON,
    "3": _MOVING, "131": _MOVING,
    "10": "Las luces de emergencia están encendidas.",
    "11": _UNLOCKED, "60": _UNLOCKED,
    "12": "Hay una llave dentro del coche.",
    "13": _NOT_IN_P, "143": _NOT_IN_P,
    "15": _DOOR, "111": _DOOR,
    "71": _TRUNK, "112": _TRUNK,
    "70": _BONNET, "113": _BONNET,
    "74": "Hay una ventanilla abierta.",
    "18": "El portón ha encontrado un obstáculo.",
    "28": _SUNROOF_FIRST, "29": _SUNROOF_FIRST,
    "30": _SUNROOF_BUSY, "32": _SUNROOF_BUSY,
    "34": _WINDOW_BLOCKED, "39": _WINDOW_BLOCKED, "44": _WINDOW_BLOCKED, "49": _WINDOW_BLOCKED,
    "37": _WINDOW_BUSY, "42": _WINDOW_BUSY, "47": _WINDOW_BUSY, "52": _WINDOW_BUSY,
    "36": _WINDOW_RESET, "41": _WINDOW_RESET, "46": _WINDOW_RESET, "51": _WINDOW_RESET,
    "58": "El coche ha recibido varias órdenes a la vez.",
    "83": _LATE, "87": _LATE, "141": _LATE,
    # The dictionary's own sentence, as it is (the owner, 12-12-2026): rewording these three would be guessing what they mean
    "5": "Opere con el arranque remoto del motor.",
    "7": "La batería está baja, por favor arranque el vehículo.",
    "90": "No se cumplen las condiciones de actualización. Inténtelo de nuevo más tarde.",
    "133": _LOW_12V, "136": _LOW_12V,
    "108": _LOW_BATTERY, "135": _LOW_BATTERY, "150": _LOW_BATTERY,
    "109": "El cable de carga no está conectado.",
    "89": "La carga programada no se puede activar ahora.",
    "96": _UPDATING,
    "147": "La batería ya se está calentando.",
    "148": "La batería no necesita calentarse.",
    "151": "La batería está por debajo del 30 %.",
    "152": "El cable de carga está conectado.",
}
# Codes that say nothing more than «it failed, try later»: the notice already says the car could not
_NO_REASON = frozenset({"1", "149"})
MAX_REASONS = 2                                    # sentences in one notice: a car that lists six codes repeats itself

# The sentences the mirror writes into the audit log, taken from the mirror itself: the log keeps them, not the car's data
_STORED_APPLIED = format_command_result({"result": CMD_RESULT_APPLIED[0]})
_STORED_RUNNING = format_command_result({"result": CMD_RESULT_ASYNC_RUNNING})
_STORED_FAILED = format_command_result({"reason": ["-"]}).split("(", 1)[0].strip()
_STORED_CODE = re.compile(r"'code': '([^']{1,8})'")


def outcome(data: Dict[str, Any]) -> str:
    """What a confirmation of the car says: APPLIED, FAILED, RUNNING or UNKNOWN (the mirror's reading, `command_outcome`)."""
    return command_outcome(data)


def reason_codes(data: Dict[str, Any]) -> List[str]:
    """The codes of a failed order, each once and in the car's order. Empty when it did not fail or the car gave none."""
    return _unique(str(item.get("code", "")).strip() for item in (data.get("reason") or []) if isinstance(item, dict))


def _unique(codes: Iterable[str]) -> List[str]:
    seen: List[str] = []
    for code in codes:
        if code and code not in seen:
            seen.append(code)
    return seen


def reason_message(codes: Iterable[str]) -> Optional[Message]:
    """Why the car could not, for a person: up to `MAX_REASONS` sentences, or the codes EVbro has no words for. None when there
    is nothing to add to «the car could not»."""
    codes = [c for c in _unique(str(c) for c in codes) if c not in _NO_REASON]
    sentences = _unique(REASONS[c] for c in codes if c in REASONS)[:MAX_REASONS]
    if sentences:
        return Message.join(" ", [M(s) for s in sentences])
    if codes:
        return M("Código {p0}.", p0=", ".join(codes[:MAX_REASONS]))
    return None


def stored(car_result: Optional[str]) -> Tuple[Optional[str], List[str]]:
    """(outcome, codes) of an order's `car_result`, the sentence the mirror wrote when the car answered
    (`vehicle.telemetry.format_command_result`; the audit log keeps that sentence, not the data). (None, []) without one."""
    text = (car_result or "").strip()
    if not text:
        return None, []
    if text == _STORED_APPLIED:
        return APPLIED, []
    if text == _STORED_RUNNING:
        return RUNNING, []
    if text.startswith(_STORED_FAILED):
        return FAILED, _unique(_STORED_CODE.findall(text))
    return UNKNOWN, []


def timeline_text(success: bool, car_result: Optional[str], sent_at: Optional[datetime.datetime],
                  now: Optional[datetime.datetime] = None) -> Optional[str]:
    """How an order the cloud accepted ended, for the Cronología, in the page's words. None for an order the cloud did not
    accept (its own message tells why) and for an answer EVbro cannot read (the stored sentence is shown)."""
    if not success:
        return None
    result, codes = stored(car_result)
    if result == APPLIED:
        return _("Ejecutado y confirmado")
    if result == FAILED:
        reason = reason_message(codes)
        return _("El coche no ha podido") + (f". {reason.render()}" if reason else "")
    if result == UNKNOWN:
        return None
    now = now or utcnow()
    if sent_at is not None and now - sent_at < WAITING:
        return _("Enviado, esperando al coche")
    return _("El coche no ha contestado")
