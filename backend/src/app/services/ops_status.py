"""What the operator needs to hear about before the users do (operations audit A8, 28-11-2026).

`deploy/backup.sh` and `deploy/restore-check.sh` leave their last outcome in the data volume (`ops/backup.json`,
`ops/restore-check.json`, written by `deploy/ops_status.sh`); the console shows it, and `problems()` says what is wrong right now:
a failed or missing daily backup, a failed or overdue weekly rehearsal, a disk 70 % full, the Ebro cloud not answering, a piece of
the start-up that did not start, too many Ebro accounts without a session, too many notices that did not get through. The polling
loop sends each new problem to the server's owner (`poller_jobs.PeriodicJobs.warn_operator`), again once a day while it lasts.

A server that never ran the scripts (an install without cron) has no files and is told nothing about them: there is nothing it
asked to be watched. The loop itself stopping cannot be told from inside: that is the outside monitor's job (`/health/ready`).
"""
from __future__ import annotations

import datetime
import json
import logging
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_data_dir
from app.db.models import NotificationLog
from app.i18n import M, Message

_LOGGER = logging.getLogger(__name__)

BACKUP_MAX_AGE = datetime.timedelta(hours=26)          # a daily backup, with two hours of slack
RESTORE_CHECK_MAX_AGE = datetime.timedelta(days=8)     # a weekly rehearsal, with a day of slack
DISK_WARN_PCT = 70
# Operations audit A8. One account losing its Ebro session is that account's matter (its manager is told); this many at once
# looks like the cloud or EVbro itself
SESSIONLESS_ACCOUNTS_WARN = 5                          # told when MORE than this many accounts have no working session
# Notices that did not get through in the last 24 h (Web Push, Telegram, Pushover, webhook; the ones only kept in the bell do not
# count): a failing push service or a broken key shows here. Not below a minimum of sends, where two failures are no trend.
NOTICE_FAILURE_WARN_PCT = 20
NOTICE_FAILURE_MIN_SENDS = 20


def _path(name: str, data_dir: Optional[str] = None) -> str:
    return os.path.join(data_dir or get_data_dir(), "ops", f"{name}.json")


def read(name: str, data_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The last run of `backup` or `restore-check`: {"at" (naive UTC), "ok", "detail"}; None if it never ran or the file is unreadable."""
    try:
        with open(_path(name, data_dir), encoding="utf-8") as fh:
            raw = json.load(fh)
        at = datetime.datetime.strptime(str(raw["at"]), "%Y-%m-%dT%H:%M:%SZ")
        return {"at": at, "ok": raw.get("ok") is True, "detail": str(raw.get("detail") or "")[:300]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def summary(name: str, now: datetime.datetime, data_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """For the console: the last run with its age in seconds."""
    run = read(name, data_dir)
    if run is None:
        return None
    return {"at": run["at"].isoformat(), "ok": run["ok"], "detail": run["detail"], "age_s": int((now - run["at"]).total_seconds())}


async def notice_failures(session: AsyncSession, now: datetime.datetime) -> Tuple[int, int]:
    """(failed, sent) notices of the last 24 h through a real channel (`notification_logs`; `app` is only the bell)."""
    since = now - datetime.timedelta(hours=24)
    row = (await session.execute(
        select(func.count(), func.sum(case((NotificationLog.success.is_(False), 1), else_=0)))
        .where(NotificationLog.timestamp >= since, NotificationLog.channel != "app"))).one()
    return int(row[1] or 0), int(row[0] or 0)


def problems(now: datetime.datetime, disk_used_pct: Optional[int], cloud_down: bool,
             data_dir: Optional[str] = None, failed_pieces: Sequence[Tuple[str, Message]] = (),
             sessionless_accounts: Optional[int] = None, notices: Optional[Tuple[int, int]] = None) -> List[Tuple[str, Message]]:
    """(key, text) of each problem right now. The key names the situation, so the same one is not told twice in a row.

    `failed_pieces`: the secondary pieces of the start-up that have not started (`startup_pieces.failed()`, operations audit A4).
    `sessionless_accounts`: how many Ebro accounts have no working session; `notices`: (failed, sent) in the last 24 h (A8)."""
    found: List[Tuple[str, Message]] = []
    for name, label in failed_pieces:
        found.append((f"piece:{name}", M("No ha arrancado {p0}. EVbro lo vuelve a intentar cada pocos minutos; el registro dice por qué.",
                                         p0=label)))
    backup = read("backup", data_dir)
    if backup is not None:
        if not backup["ok"]:
            found.append(("backup_failed", M("La copia diaria falló: {p0}", p0=backup["detail"] or M("sin detalle"))))
        elif now - backup["at"] > BACKUP_MAX_AGE:
            found.append(("backup_old", M("No hay copia nueva desde hace {p0} h: revisa el cron de backup.sh.",
                                          p0=int((now - backup["at"]).total_seconds() // 3600))))
    rehearsal = read("restore-check", data_dir)
    if rehearsal is not None:
        if not rehearsal["ok"]:
            found.append(("restore_failed", M("El ensayo de la copia falló: {p0}", p0=rehearsal["detail"] or M("sin detalle"))))
        elif now - rehearsal["at"] > RESTORE_CHECK_MAX_AGE:
            found.append(("restore_old", M("El ensayo de la copia no se hace desde hace {p0} días: revisa la tarea programada que lo lanza.",
                                           p0=(now - rehearsal["at"]).days)))
    if disk_used_pct is not None and disk_used_pct >= DISK_WARN_PCT:
        found.append(("disk", M("El disco de datos está al {p0} %: libera espacio antes de que se llene.", p0=disk_used_pct)))
    if cloud_down:
        found.append(("cloud_down", M("La nube no contesta a las lecturas de los coches.")))
    if sessionless_accounts is not None and sessionless_accounts > SESSIONLESS_ACCOUNTS_WARN:
        found.append(("sessions_lost", M("Hay {p0} cuentas de coche sin sesión y sus coches no se leen. Tantas a la vez suelen ser un cambio de la nube o un fallo de EVbro.", p0=sessionless_accounts)))
    if notices is not None:
        failed, sent = notices
        if sent >= NOTICE_FAILURE_MIN_SENDS and failed * 100 >= NOTICE_FAILURE_WARN_PCT * sent:
            found.append(("notices_failing", M("En 24 h no se pudieron entregar {p0} de {p1} avisos ({p2} %): revisa el registro.",
                                               p0=failed, p1=sent, p2=round(failed * 100 / sent))))
    return found
