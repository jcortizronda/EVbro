"""One Ebro session per account, shared by all its cars, kept in memory and copied encrypted to the database.

Chery rotates the refresh token every time it is used: the previous one stops working. Until 2026-11-09 EVbro kept a copy of the
session per car (`data/<vin>/token.json`) plus one in the account (`ebro_accounts.token_data`), and each car renewed only its own
copy. So two cars of one account invalidated each other's session on every renewal, the account's copy aged until «Buscar
vehículos» had to log in with the password again, and two cars read in parallel could renew at the same instant.

Now every car of a connected account reads and renews one file, `<SESSIONS_DIR>/accounts/<id>/token.json`. The core already
serialises a renewal with a lock and re-reads the file inside it (`core/wake.py`, `_refresh_token_detail`): whoever waited finds the
token renewed and does not renew it again. That lock belonged to each car's context, so the contexts that share a file now share that
lock too (`attach`), and the wrong-PIN lockout as well (since 27-11-2026: the PIN and Chery's lock belong to the account). The core is
not modified. A car whose manager has no account connected (the server's own `.env` account) keeps its own file,
`<SESSIONS_DIR>/cars/<vin>/token.json`.

Where the files live (since 30-11-2026, legal audit P-4): the core reads and writes the session in clear, by path, so the folder is a
memory-only one (`SESSIONS_DIR`, a tmpfs in the container; `sessions_dir`), never the data volume, which goes into every backup. The
encrypted copy in `ebro_accounts.token_data` is the one that lasts: services/session_store.py rebuilds the files from it at start-up
and copies every file that changed (a renewal, a new login) back to it within seconds, and once more on the way out. The files the
data volume held before (`data/accounts/<id>/token.json`, the per-car `data/<vin>/token.json`) are moved into the database and
deleted at start-up (`session_store.restore_sessions`). The session of the `.env` account (cars of nobody, local runs) has no row to
be kept in: with SESSIONS_DIR in memory it is opened again with that password after a restart.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import logging
import os
import re
import shutil
import threading
from typing import Dict, List, Optional, Tuple

from app.config import get_data_dir, settings
from app.core.pin_lockout import PinLockout

_LOGGER = logging.getLogger("app.services.ebro_sessions")

SESSION_FILE = "token.json"
# Where the sessions go when SESSIONS_DIR cannot be written (an older compose file without its tmpfs, on a read-only root file
# system): /dev/shm is a memory file system in every container. The data volume is the very last resort, and the log says so.
SHM_FALLBACK = "/dev/shm/evbro-sessions"
_VIN_NAME = re.compile(r"[A-Za-z0-9]{5,32}")

Signature = Tuple[int, int, int]          # (inode, mtime in ns, size) of a file: a renewal replaces the file, so it changes

_locks: Dict[str, threading.Lock] = {}
_pin_lockouts: Dict[str, PinLockout] = {}
_locks_guard = threading.Lock()
_resolved_dirs: Dict[str, str] = {}
# path → (signature, SHA-256 of the bytes) of the content the database is known to hold for that live file (session_store.py)
_synced: Dict[str, Tuple[Signature, str]] = {}


def reset_state() -> None:
    """Forgets the renewal locks and the wrong-PIN lockouts of every session file, as a restart of the process does (tests). They are
    kept per session file, not per car: forgetting a deleted account's file is `remove_account_session` (structure audit A2)."""
    with _locks_guard:
        _locks.clear()
        _pin_lockouts.clear()
        _resolved_dirs.clear()
        _synced.clear()


# ───────────────────────── where the sessions live ─────────────────────────
def _usable_dir(path: str) -> bool:
    """Whether the sessions can be written in `path`: created if missing (owner only), and writable."""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
    except OSError:
        return False
    return os.access(path, os.W_OK | os.X_OK)


def sessions_dir() -> str:
    """The folder of the live sessions: SESSIONS_DIR (a tmpfs in the container), or DATA_DIR/sessions when it is not set (tests and
    local runs). A SESSIONS_DIR that cannot be written falls back to /dev/shm (memory as well), and only then to the data volume."""
    configured = (settings.SESSIONS_DIR or "").strip()
    if not configured:
        return os.path.join(get_data_dir(), "sessions")
    resolved = _resolved_dirs.get(configured)
    if resolved is None:
        if _usable_dir(configured):
            resolved = configured
        elif _usable_dir(SHM_FALLBACK):
            resolved = SHM_FALLBACK
            _LOGGER.warning("SESSIONS_DIR (%s) cannot be written: the Ebro sessions go to %s (memory). Mount the tmpfs of "
                            "deploy/docker-compose.yml there.", configured, SHM_FALLBACK)
        else:
            resolved = os.path.join(get_data_dir(), "sessions")
            _LOGGER.warning("Neither SESSIONS_DIR (%s) nor %s can be written: the Ebro sessions go to the data volume (%s), in clear. "
                            "Mount the tmpfs of deploy/docker-compose.yml.", configured, SHM_FALLBACK, resolved)
        _resolved_dirs[configured] = resolved
    return resolved


def account_session_path(account_id: int) -> str:
    """The session every car of the account reads and renews."""
    return os.path.join(sessions_dir(), "accounts", str(int(account_id)), SESSION_FILE)


def car_session_path(vin: str) -> str:
    """The session of a car whose manager has no Ebro account connected (the server's `.env` account)."""
    if not _VIN_NAME.fullmatch(vin or ""):
        raise ValueError("invalid VIN")
    return os.path.join(sessions_dir(), "cars", vin, SESSION_FILE)


def legacy_account_session_path(account_id: int) -> str:
    """Where an account's session was until 30-11-2026: on the data volume, in clear. Only read to move it into the database."""
    return os.path.join(get_data_dir(), "accounts", str(int(account_id)), SESSION_FILE)


def legacy_car_session_path(vin: str) -> str:
    """Where a car's own session (and, before 09-11-2026, every car's copy) was until 30-11-2026, on the data volume."""
    if not _VIN_NAME.fullmatch(vin or ""):
        raise ValueError("invalid VIN")
    return os.path.join(get_data_dir(), vin, SESSION_FILE)


def usable_session(data) -> bool:
    """Whether a stored session can be handed to the core: a dict with an access token, flat or under `data` (as `wake` reads it)."""
    if not isinstance(data, dict):
        return False
    inner = data.get("data", data)
    return bool((isinstance(inner, dict) and inner.get("access_token")) or data.get("access_token"))


def read_session_file(path: str) -> Optional[Tuple[dict, float, bytes]]:
    """(session, mtime, raw bytes) of a session file, or None when it is missing or holds no usable session."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        mtime = os.stat(path).st_mtime
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    return (data, mtime, raw) if usable_session(data) else None


# ───────────────────────── the file and its lock ─────────────────────────
def write_token_file(path: str, token_data: dict) -> None:
    """Writes a session atomically, readable by the owner only (it is a credential)."""
    tmp = f"{path}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(token_data, fh)
    os.replace(tmp, path)


def session_lock(path: str) -> threading.Lock:
    """The renewal lock of the session kept in `path`: the same object for every context that uses that file."""
    with _locks_guard:
        lock = _locks.get(path)
        if lock is None:
            lock = _locks[path] = threading.Lock()
        return lock


def session_pin_lockout(path: str) -> PinLockout:
    """The wrong-PIN lockout of the account kept in `path`: one per account, shared by all its cars. The PIN belongs to the
    account, and so does Chery's lock: with one counter per car, each car of the account spent its own tries."""
    with _locks_guard:
        lockout = _pin_lockouts.get(path)
        if lockout is None:
            lockout = _pin_lockouts[path] = PinLockout()
        return lockout


def attach(ctx, path: str) -> bool:
    """Points a car's context at the session file `path`, with the renewal lock all the contexts of that file share. Returns
    whether the file changed."""
    changed = ctx.token_path != path
    ctx.token_path = path
    ctx.state.token_lock = session_lock(path)
    ctx.state.lockout = session_pin_lockout(path)
    return changed


def store_session(path: str, token_data: dict) -> None:
    """Keeps a session just obtained with the password. Under the file's lock, so it cannot interleave with a renewal. It reaches
    the database through session_store.py like any other change of the file. BLOCKING."""
    with session_lock(path):
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        write_token_file(path, token_data)


def utc_timestamp(when: Optional[datetime.datetime]) -> Optional[float]:
    """A naive UTC datetime of the database as a POSIX timestamp."""
    return when.replace(tzinfo=datetime.timezone.utc).timestamp() if when is not None else None


def utc_datetime(timestamp: float) -> datetime.datetime:
    """A file time as the naive UTC datetime the database keeps."""
    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).replace(tzinfo=None)


def stored_session_time(token_saved_at: Optional[datetime.datetime], last_login: Optional[datetime.datetime]) -> float:
    """When the session kept in an account was obtained or renewed, as a timestamp: the later of its two dates (a password login
    sets `last_login` together with a new session), 0 when neither is known (the core then renews it once, at its first check)."""
    times = [t for t in (utc_timestamp(token_saved_at), utc_timestamp(last_login)) if t is not None]
    return max(times) if times else 0.0


def place_session(path: str, token_data: dict, when: float) -> None:
    """Writes a session kept elsewhere (the database, an old file) as the live file, with the time it was obtained or renewed as its
    mtime: the core measures the token's age on it (`wake._eta_token`), so a rebuilt file must not look brand new. The caller makes
    sure the database holds it. BLOCKING."""
    with session_lock(path):
        _place_unlocked(path, token_data, when)


def _place_unlocked(path: str, token_data: dict, when: float) -> None:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    write_token_file(path, token_data)
    if when > 0:
        os.utime(path, (when, when))
    remember_synced(path)


def materialize_account_session(account_id: int, stored: Optional[dict], token_saved_at: Optional[datetime.datetime] = None,
                                last_login: Optional[datetime.datetime] = None) -> bool:
    """Writes the account's live file from the copy kept in the database when there is none (start-up rebuilds them all in
    session_store.py; this covers an account whose file went missing since, or a database copy restored by hand). Never overwrites
    an existing file. Returns whether it wrote it. BLOCKING."""
    path = account_session_path(account_id)
    if os.path.exists(path) or not usable_session(stored):
        return False
    with session_lock(path):
        if os.path.exists(path):
            return False
        _place_unlocked(path, stored, stored_session_time(token_saved_at, last_login))      # the lock is not reentrant
    return True


# ───────────────────────── what the database already holds ─────────────────────────
def _signature(path: str) -> Optional[Signature]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def remember_synced(path: str) -> None:
    """Notes that the database holds what `path` holds now (written from it, or about to be copied to it in the same step)."""
    sig = _signature(path)
    if sig is None:
        return
    try:
        with open(path, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return
    _synced[path] = (sig, digest)


def changed_account_sessions() -> List[Tuple[int, str, dict, float, Tuple[Signature, str]]]:
    """(account id, path, session, mtime, marker) of every live account file whose content the database does not hold yet: a
    renewal of the core, a password login. Cheap while nothing changes (a `stat` per account). BLOCKING."""
    root = os.path.join(sessions_dir(), "accounts")
    try:
        names = os.listdir(root)
    except OSError:
        return []
    out = []
    for name in sorted(names):
        if not name.isdigit():
            continue
        path = os.path.join(root, name, SESSION_FILE)
        sig = _signature(path)
        known = _synced.get(path)
        if sig is None or (known is not None and known[0] == sig):
            continue
        found = read_session_file(path)
        if found is None:
            continue
        data, mtime, raw = found
        digest = hashlib.sha256(raw).hexdigest()
        if known is not None and known[1] == digest:
            _synced[path] = (sig, digest)                 # written again with the same content: nothing new for the database
            continue
        out.append((int(name), path, data, mtime, (sig, digest)))
    return out


def mark_synced(path: str, marker: Tuple[Signature, str]) -> None:
    """The database now holds the content `marker` describes (from `changed_account_sessions`)."""
    _synced[path] = marker


def forget_synced(path: str) -> None:
    _synced.pop(path, None)


# ───────────────────────── removing ─────────────────────────
def remove_account_session(account_id: int) -> None:
    """The session of a deleted or disconnected account goes with it: it is a credential. The live file and, if it is still there,
    the one the data volume held before 30-11-2026."""
    path = account_session_path(account_id)
    shutil.rmtree(os.path.dirname(path), ignore_errors=True)
    shutil.rmtree(os.path.dirname(legacy_account_session_path(account_id)), ignore_errors=True)
    forget_synced(path)
    with _locks_guard:
        _locks.pop(path, None)


def remove_car_session(vin: str) -> None:
    """A car's own session (the live one, and the old copy on the data volume): its manager disconnected, or the car is deleted."""
    try:
        live, legacy = car_session_path(vin), legacy_car_session_path(vin)
    except ValueError:
        return
    shutil.rmtree(os.path.dirname(live), ignore_errors=True)
    for path in (legacy, f"{legacy}.tmp"):
        try:
            os.remove(path)
        except OSError:
            pass
    with _locks_guard:
        _locks.pop(live, None)
