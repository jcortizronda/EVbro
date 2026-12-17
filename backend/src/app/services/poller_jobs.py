"""The periodic jobs that ride on the polling loop: the charge manager, the usage counter, the timetabled climate, the history
retention, the disk and operator checks, the PVPC repricing, the catalogue, the entitlements and the start-up pieces.

They lived inside `VehiclePoller` until 30-11-2026 (structure audit M1: the loop was also the scheduler of ten jobs that read no
car). Here each one is an entry of a list (`PeriodicJobs.jobs`): its name, how often the loop lets it run, what it does and when it
last ran. The loop only calls `run_due()` once per pass, after reading the cars. Nothing else changed: the same jobs, in the same
order, as often as before, and a failure of one is logged with its trace and costs that job one turn, never the others nor the loop
(operations audit, 27-11-2026: they used to sit outside any `try`, and one exception stopped every read of every car for good).

None of these jobs asks the car's cloud for a reading; what the poller asks and when is in `poller.py`. One asks the account's cloud
(not the car) for each car's permission list, once a day per car.
"""
from __future__ import annotations

import asyncio
import datetime
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional

from app.config import get_data_dir
from app.db.session import async_session_factory
from app.security.access import first_manager_id
from app.services import car_timers, cloud_usage, fuel_history, startup_pieces, vehicle_permissions
from app.services.charge_detector import ChargeDetector
from app.services.charge_manager import ChargeManager
from app.timeutil import utcnow

if TYPE_CHECKING:
    from app.services.poller import VehiclePoller

_LOGGER = logging.getLogger("app.services.poller")       # one logger for the poller and its parts, as before the move

DISK_WARN_PCT = 70
DISK_CHECK_S = 6 * 3600
OPERATOR_CHECK_S = 30 * 60
OPERATOR_REPEAT_S = 24 * 3600
RETENTION_S = 24 * 3600
CATALOG_SYNC_S = 24 * 3600
FUEL_HISTORY_S = 1800          # looks every half hour; services/fuel_history.py writes once a day, from 09:00 (Spain)
ENTITLEMENT_SYNC_S = 600         # how often the managers' own connections are checked against the installation's rule, if it has one


def disk_used_pct() -> Optional[int]:
    """How full the disk of the data folder is, in %; None when it cannot be told."""
    import shutil
    try:
        usage = shutil.disk_usage(get_data_dir())
    except OSError:
        return None
    return int(round(100 * (usage.total - usage.free) / usage.total)) if usage.total else None


@dataclass
class Job:
    """One entry of the list. `period_s` None: called on every pass (the job keeps its own pace inside). With a period, the job
    runs on the first pass and then when that many seconds have passed since its last turn; the turn is noted BEFORE the job
    runs, so one that fails waits for its next turn like one that worked. `only_if`: asked first; while it says no the job
    sits the pass out without using its turn."""
    name: str                                                  # as the log names it
    run: Callable[[datetime.datetime], Awaitable[Any]]         # given the time of its turn
    period_s: Optional[float] = None
    only_if: Optional[Callable[[], bool]] = None
    last_run: Optional[datetime.datetime] = None


class PeriodicJobs:
    """The jobs of one poller, in the order the loop runs them. Their last runs live here, in memory: a restart runs them all
    again on the first pass."""

    def __init__(self, poller: "VehiclePoller") -> None:
        self._poller = poller
        self.operator_told: Dict[str, datetime.datetime] = {}      # problem key -> when the operator was last told (services/ops_status.py)
        # Looked up when called, not now: the charge manager's singleton may have been replaced since
        self.jobs: List[Job] = [
            Job("charge manager", lambda now: ChargeManager.get_instance().tick()),
            Job("cloud usage", lambda now: cloud_usage.flush()),
            Job("climate schedules", lambda now: self.run_climate_schedules()),
            Job("retention", lambda now: self.apply_retention(now), period_s=RETENTION_S),
            Job("disk", lambda now: self.warn_disk(), period_s=DISK_CHECK_S),
            Job("operator", lambda now: self.warn_operator(now), period_s=OPERATOR_CHECK_S),
            Job("PVPC repricing", lambda now: ChargeDetector.reprice_estimated_pvpc()),
            Job("catalogue", lambda now: self.sync_catalog(), period_s=CATALOG_SYNC_S),
            Job("entitlements", lambda now: self.refresh_entitled_services(), period_s=ENTITLEMENT_SYNC_S, only_if=_has_entitlement_rule),
            Job("start-up pieces", lambda now: startup_pieces.retry_due()),
            Job("car timers", lambda now: car_timers.run_due(now)),       # «Avísame»: on every pass (~10 s), not on the car's reads
            Job("fuel price history", lambda now: fuel_history.maybe_record(now), period_s=FUEL_HISTORY_S),
            # each car's permission list: one question to the BFF per car and day, never to the car (services/vehicle_permissions.py)
            Job("car permissions", lambda now: vehicle_permissions.refresh_due(self._poller, now), period_s=vehicle_permissions.CHECK_PERIOD_S),
        ]

    def job(self, name: str) -> Job:
        return next(j for j in self.jobs if j.name == name)

    async def run_due(self) -> None:
        """One pass: every job whose turn has come, each one on its own. A failure (a database outage at that very moment, a bug)
        is logged with its trace and the next job goes on; only a cancellation of the loop itself (the server stopping) gets
        out. The CancelledError of something a job was waiting for is that job's failure, not a stop: let through, it ended the
        polling loop for good, as the one of a cancelled read did (data review of 01-12-2026, D1, and the audit of that day)."""
        for job in self.jobs:
            try:
                await self.run_if_due(job)
            except asyncio.CancelledError:
                if self._poller._cancelled_for_real():
                    raise
                _LOGGER.error("A cancellation not aimed at the polling loop reached the periodic job '%s'; the loop goes on", job.name)
            except Exception:                             # noqa: BLE001 — logged with its trace; the loop goes on
                _LOGGER.exception("Periodic job '%s' failed; the polling loop goes on", job.name)

    async def run_if_due(self, job: Job) -> bool:
        """Runs `job` if its turn has come (see `Job`). True if it ran."""
        if job.only_if is not None and not job.only_if():
            return False
        now = utcnow()
        if job.period_s is not None:
            if job.last_run and (now - job.last_run).total_seconds() < job.period_s:
                return False
            job.last_run = now
        await job.run(now)
        return True

    # ───────────────────────── the jobs that were methods of the poller ─────────────────────────
    async def run_climate_schedules(self) -> None:
        """Timetabled comfort: sends the orders of a due schedule with the stored PIN (services/climate_schedule.py). They go on
        beside the polling loop: the orders of one car are spaced, and the loop does not wait for them."""
        try:
            from app.services import climate_schedule

            async def send(vin: str, command_key: str, params: Optional[Dict]) -> Dict:
                return await self._poller.execute_internal(vin, command_key, params, origin="schedule")

            async with async_session_factory() as session:
                await climate_schedule.run_due(session, send, wait=False)
        except Exception as ex:                               # noqa: BLE001 — the poll loop must survive
            _LOGGER.warning(f"Could not run the climate schedules: {ex}")

    async def warn_disk(self) -> None:
        """A warning in the log every 6 h while the data disk is 70 % full or more (operations audit A6): a full disk stops PostgreSQL
        and with it the polling, and the backups fill it before the data does. The console shows the same figure."""
        used = disk_used_pct()
        if used is not None and used >= DISK_WARN_PCT:
            _LOGGER.warning("The data disk is %d %% full: free space before PostgreSQL and the backups fill it (docs/deployment.md)", used)

    async def warn_operator(self, now: datetime.datetime) -> None:
        """Every 30 min, what is wrong with the server itself goes to the person who runs it (`ops_status.problems`): each problem
        when it appears, and again once a day while it lasts. In memory: a restart may repeat one notice, never lose one."""
        from app.services import cloud_health, ops_status
        from app.services.notification_service import NotificationService
        sessionless, notices = None, None
        try:                                          # counts from the database: without them the other checks still go out
            async with async_session_factory() as session:
                sessionless = await self._poller._accounts_without_session(session)
                notices = await ops_status.notice_failures(session, now)
        except Exception:                             # noqa: BLE001
            _LOGGER.warning("Operator check: the counts of sessions and notices could not be read", exc_info=True)
        current = ops_status.problems(now, disk_used_pct(), cloud_health.status()["down"], failed_pieces=startup_pieces.failed(),
                                      sessionless_accounts=sessionless, notices=notices)
        told = self.operator_told
        for key in [k for k in told if k not in {key for key, _ in current}]:
            del told[key]                                   # over: the next time it happens is news again
        due = [(key, text) for key, text in current if key not in told or (now - told[key]).total_seconds() >= OPERATOR_REPEAT_S]
        if not due:
            return
        async with async_session_factory() as session:
            operator = await first_manager_id(session)
        if operator is None:
            return
        for key, text in due:
            # The operator gets it as a notice: it is about this server (a failed backup, a full disk), not about the code
            _LOGGER.warning("Operator notice: %s", key, extra={"telemetry": False})
            await NotificationService.notify_operator(operator, text)
            told[key] = now

    async def apply_retention(self, now: datetime.datetime) -> None:
        """Applies the history retention periods once every 24 h (and at start-up)."""
        try:
            from app.services import retention
            async with async_session_factory() as session:
                deleted = await retention.apply(session, now)
            if any(deleted.values()):
                _LOGGER.info(f"History retention: deleted {deleted}")
            from app.services import share_links
            async with async_session_factory() as session:
                gone = await share_links.purge(session, now)      # links that ended 30 days ago: a fixed period, no setting
            if gone:
                _LOGGER.info("Shared positions: deleted %d ended link(s)", gone)
            from app.services import accident_reports
            async with async_session_factory() as session:
                drafts = await accident_reports.purge(session, now)     # unfinished accident statements untouched for 30 days
            if drafts:
                _LOGGER.info("Accident statements: deleted %d abandoned draft(s)", drafts)
        except Exception as ex:  # noqa: BLE001 — logged; the rest goes on
            _LOGGER.warning(f"Could not apply the history retention: {ex}")

    async def refresh_entitled_services(self) -> None:
        """Only for an installation with a rule about what each account may use (app/entitlements.py): every few minutes the
        managers' own connections are brought in line with it, because the rule may change with the date."""
        from app import entitlements
        await entitlements.refresh_services()             # never raises

    async def sync_catalog(self) -> None:
        """Mirror of the online catalogue once a day (and at start-up) when the server is set to use one."""
        try:
            from app.services import catalog_remote
            async with async_session_factory() as session:
                await catalog_remote.sync_if_enabled(session)
        except Exception as ex:                               # noqa: BLE001 — the poll loop must survive
            _LOGGER.warning(f"Could not sync the online catalogue: {ex}")


def _has_entitlement_rule() -> bool:
    from app import entitlements
    return entitlements.has_rule()
