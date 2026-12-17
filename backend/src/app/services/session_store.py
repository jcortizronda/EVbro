"""The encrypted copy of the Ebro sessions in the database, and the live files in memory built from it (services/ebro_sessions.py).

The core reads and renews each account's session in a file, by path, in clear. Since 30-11-2026 (legal audit P-4) that file lives in a
memory-only folder (`SESSIONS_DIR`) and the copy that lasts is `ebro_accounts.token_data`, encrypted like the password:

  * **at start-up** (`restore_sessions`, before anything reads the cloud) every connected account gets its live file back from the
    database, with the time the session was obtained or renewed as the file's mtime (the core measures the token's age on it). The
    same step takes in the files the data volume still holds from before (`data/accounts/<id>/token.json` and the per-car
    `data/<vin>/token.json`): for each account the newest of all its copies wins (database, live file, old files; by their times),
    goes to the database if it was not there, and only after the database has it are the old files deleted. It runs at every start
    and touches nothing when there is nothing to take in, so a start after an older image that wrote those files again takes them in
    again.
  * **while running** (`SessionSync`) every live account file that changed (a renewal of the core, a password login) is copied to the
    database within `SYNC_EVERY_S` seconds, and once more when the app stops. Chery rotates the refresh token on every use: a renewal
    that never reached the database would leave there a session that no longer opens, and the next start would have to log in with
    the password (which competes with the official app and counts against Chery's limits). What can still be lost is a renewal in
    the last seconds before the process is killed without a stop (out of memory, power cut).

Only the files of connected accounts are copied; a copy for an account that was disconnected meanwhile is not written
(`is_active`), so a disconnection cannot be undone by a late copy.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import shutil
import time
from collections import Counter
from typing import Dict, List, Optional, Tuple

from sqlalchemy import select, update

from app.config import get_data_dir, settings
from app.db.models import EbroAccount, Vehicle
from app.db.session import async_session_factory
from app.services import ebro_sessions as sessions

_LOGGER = logging.getLogger("app.services.session_store")

SYNC_EVERY_S = 3.0                 # how often the live files are looked at (a `stat` per account: nothing while nothing changes)
LOG_FAILURE_EVERY_S = 300.0        # a database that does not answer is said once every five minutes, not every three seconds

# Which copy wins when two have the same time: the one in use, then the database's
_RANK = {"live": 3, "db": 2, "account_file": 1, "car_file": 0}


@dataclasses.dataclass
class _Copy:
    source: str                    # live | db | account_file | car_file
    data: dict
    when: float                    # when it was obtained or renewed (POSIX time)

    def key(self) -> Tuple[float, int]:
        return (self.when, _RANK[self.source])


@dataclasses.dataclass
class _AccountPlan:
    account_id: int
    winner: Optional[_Copy]
    to_database: bool              # the winner is not what the database holds
    old_files: List[str]           # files of the data volume to delete once the database holds the winner


# ───────────────────────── start-up ─────────────────────────
def _vin_folders() -> List[str]:
    """Folders of the data volume named like a car that hold an old session file."""
    root = get_data_dir()
    try:
        names = os.listdir(root)
    except OSError:
        return []
    out = []
    for name in sorted(names):
        try:
            path = sessions.legacy_car_session_path(name)
        except ValueError:
            continue
        if os.path.isfile(path) or os.path.isfile(f"{path}.tmp"):
            out.append(name)
    return out


def _plan(accounts: List[tuple], cars: Dict[str, Optional[int]]) -> Tuple[List[_AccountPlan], Dict[str, Optional[int]]]:
    """For every connected account, which copy of its session wins and which old files go. BLOCKING (reads files)."""
    chosen = {}                                            # owner → the account its cars use (the newest active one, as bind_sessions)
    for account_id, user_id, is_active, *_ in accounts:
        if is_active and user_id is not None:
            chosen[user_id] = account_id
    old_car_files = {vin: cars.get(vin) for vin in _vin_folders()}
    plans = []
    for account_id, user_id, is_active, token_data, token_saved_at, last_login in accounts:
        if not is_active:
            continue
        copies: List[_Copy] = []
        old_files: List[str] = []
        if sessions.usable_session(token_data):
            copies.append(_Copy("db", token_data, sessions.stored_session_time(token_saved_at, last_login)))
        live = sessions.read_session_file(sessions.account_session_path(account_id))
        if live is not None:
            copies.append(_Copy("live", live[0], live[1]))
        legacy = sessions.legacy_account_session_path(account_id)
        found = sessions.read_session_file(legacy)
        if found is not None:
            copies.append(_Copy("account_file", found[0], found[1]))
        if os.path.exists(legacy) or os.path.exists(f"{legacy}.tmp"):
            old_files.append(legacy)
        if user_id is not None and chosen.get(user_id) == account_id:
            for vin, owner in old_car_files.items():
                if owner != user_id:
                    continue
                path = sessions.legacy_car_session_path(vin)
                found = sessions.read_session_file(path)
                if found is not None:
                    copies.append(_Copy("car_file", found[0], found[1]))
                old_files.append(path)
        winner = max(copies, key=_Copy.key) if copies else None
        to_database = winner is not None and winner.source != "db" and winner.data != token_data
        plans.append(_AccountPlan(account_id, winner, to_database, old_files))
    taken = {os.path.basename(os.path.dirname(f)) for p in plans for f in p.old_files}
    leftover_cars = {vin: owner for vin, owner in old_car_files.items() if vin not in taken}
    return plans, leftover_cars


def _remove_file(path: str, stats: Counter) -> None:
    for candidate in (path, f"{path}.tmp"):
        try:
            os.remove(candidate)
            stats["removed"] += 1
        except FileNotFoundError:
            pass
        except OSError as exc:
            _LOGGER.warning("Could not delete the old Ebro session file %s: %s", candidate, type(exc).__name__)


def _remove_empty(folder: str) -> None:
    try:
        os.rmdir(folder)
    except OSError:
        pass


def _apply(plans: List[_AccountPlan], kept: set, leftover_cars: Dict[str, Optional[int]], active_ids: set,
           owners_with_account: set) -> Counter:
    """Writes the live files, deletes the old ones the database now holds and anything left of accounts that are not connected.
    `kept`: accounts whose winner could not reach the database (their old files stay for the next start). BLOCKING."""
    stats: Counter = Counter()
    for plan in plans:
        if plan.winner is not None:
            path = sessions.account_session_path(plan.account_id)
            current = sessions.read_session_file(path)
            if current is None or current[0] != plan.winner.data or abs(current[1] - plan.winner.when) > 1:
                sessions.place_session(path, plan.winner.data, plan.winner.when)
                stats["rebuilt"] += 1
            if plan.account_id in kept:
                sessions.forget_synced(path)              # the database does not hold it yet: the sync loop will copy it
            else:
                sessions.remember_synced(path)
        if plan.account_id in kept:
            continue
        for old in plan.old_files:
            _remove_file(old, stats)
            _remove_empty(os.path.dirname(old))

    # Old and live files of accounts that are not connected (a disconnection while an older image ran, a deleted account)
    for root in (os.path.join(get_data_dir(), "accounts"), os.path.join(sessions.sessions_dir(), "accounts")):
        try:
            names = os.listdir(root)
        except OSError:
            continue
        for name in names:
            if name.isdigit() and int(name) in active_ids:
                continue
            shutil.rmtree(os.path.join(root, name), ignore_errors=True)
            stats["removed"] += 1
    _remove_empty(os.path.join(get_data_dir(), "accounts"))

    # Old per-car files no account took: the `.env` account's live session (moved into memory: it has no row to be kept in) or junk
    env_account = bool(settings.EBRO_PHONE and settings.EBRO_PASSWORD)
    for vin, owner in leftover_cars.items():
        old = sessions.legacy_car_session_path(vin)
        found = sessions.read_session_file(old)
        if env_account and found is not None and (owner is None or owner not in owners_with_account):
            live = sessions.car_session_path(vin)
            current = sessions.read_session_file(live)
            if current is None or current[1] < found[1]:
                sessions.place_session(live, found[0], found[1])
                stats["moved"] += 1
        _remove_file(old, stats)

    # Work folders of a listing of the `.env` account that stopped half-way (accounts.fetch_account_vehicles)
    try:
        for name in os.listdir(get_data_dir()):
            if name.startswith(".login-"):
                shutil.rmtree(os.path.join(get_data_dir(), name), ignore_errors=True)
                stats["removed"] += 1
    except OSError:
        pass
    return stats


async def restore_sessions() -> Counter:
    """Start-up: the live files rebuilt from the database, the old files of the data volume taken into it and deleted (see the module
    docstring). Never raises for one account: what fails is logged and retried at the next start."""
    async with async_session_factory() as session:
        rows = (await session.execute(select(EbroAccount).order_by(EbroAccount.id))).scalars().all()
        accounts = [(a.id, a.user_id, bool(a.is_active), a.token_data, a.token_saved_at, a.last_login) for a in rows]
        cars = dict((await session.execute(select(Vehicle.vin, Vehicle.owner_id))).all())
    active_ids = {a[0] for a in accounts if a[2]}
    owners_with_account = {a[1] for a in accounts if a[2] and a[1] is not None}

    plans, leftover_cars = await asyncio.to_thread(_plan, accounts, cars)
    kept: set = set()
    moved = [p for p in plans if p.to_database]
    if moved:
        try:
            async with async_session_factory() as session:
                for plan in moved:
                    await session.execute(update(EbroAccount).where(EbroAccount.id == plan.account_id, EbroAccount.is_active.is_(True))
                                          .values(token_data=plan.winner.data, token_saved_at=sessions.utc_datetime(plan.winner.when)))
                await session.commit()
        except Exception:                                  # noqa: BLE001 — the files stay where they are and the next start tries again
            _LOGGER.exception("Could not keep the Ebro sessions found on disk in the database; their files stay until the next start")
            kept = {p.account_id for p in moved}
    stats = await asyncio.to_thread(_apply, plans, kept, leftover_cars, active_ids, owners_with_account)
    stats["to_database"] = len(moved) - len(kept)
    if stats["to_database"] or stats["removed"] or stats["moved"]:
        _LOGGER.info("Ebro sessions: %d taken from the data volume into the database, %d old file(s) deleted, %d moved to memory.",
                     stats["to_database"], stats["removed"], stats["moved"])
    _LOGGER.info("Ebro sessions of %d connected account(s) ready in %s.", sum(1 for p in plans if p.winner), sessions.sessions_dir())
    return stats


# ───────────────────────── while running ─────────────────────────
async def sync_once() -> int:
    """Copies to the database every live account file that changed since it was last copied. Returns how many."""
    changes = await asyncio.to_thread(sessions.changed_account_sessions)
    if not changes:
        return 0
    async with async_session_factory() as session:
        for account_id, _path, data, mtime, _marker in changes:
            await session.execute(update(EbroAccount).where(EbroAccount.id == account_id, EbroAccount.is_active.is_(True))
                                  .values(token_data=data, token_saved_at=sessions.utc_datetime(mtime)))
        await session.commit()
    for _account_id, path, _data, _mtime, marker in changes:
        sessions.mark_synced(path, marker)
    _LOGGER.debug("Ebro sessions copied to the database: %s", [c[0] for c in changes])
    return len(changes)


class SessionSync:
    """The loop that keeps the database copy of every session up to date (see the module docstring)."""

    def __init__(self, every_s: float = SYNC_EVERY_S) -> None:
        self.every_s = every_s
        self._task: Optional[asyncio.Task] = None
        self._last_failure_log = 0.0

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="ebro-session-sync")

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.every_s)
            await self._sync_logged()

    async def _sync_logged(self) -> None:
        try:
            await sync_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:                           # noqa: BLE001 — retried at the next turn; the files keep the session meanwhile
            now = time.monotonic()
            if now - self._last_failure_log >= LOG_FAILURE_EVERY_S:
                self._last_failure_log = now
                _LOGGER.warning("Could not copy the renewed Ebro sessions to the database (%s); retrying every %.0f s",
                                type(exc).__name__, self.every_s)

    async def stop(self) -> None:
        """Stops the loop and copies what changed one last time: a renewal just before a deploy must not be lost."""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):    # noqa: BLE001
                pass
            self._task = None
        await self._sync_logged()
