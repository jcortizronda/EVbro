"""A copy of the log in the data volume.

Docker keeps the console log with the container, and every update recreates the container: the log of the morning is gone
after an update in the evening, with whatever evidence was in it. This file lives in the data
volume (`logs/evbro.log`), survives deploys and restarts, and rotates so it never grows without limit.
"""
from __future__ import annotations

import collections
import logging
import os
import re
import time
from logging.handlers import RotatingFileHandler
from typing import Optional

# Ten files of 10 MB (operations audit A8): five of 5 MB covered only days with 41 cars (the «Adaptive poll» line alone is ~3,700
# a day). About 100 MB in the data volume, and in its daily backup (it compresses about ten to one).
LOG_FILE_MAX_BYTES = 10 * 1024 * 1024
LOG_FILE_BACKUPS = 9
# The times are UTC whatever the container's zone, and say so (operations audit A8): they used to be the container's local
# time, which is UTC without a `TZ`, with nothing in the line telling
LOG_FORMAT = "%(asctime)s UTC [%(levelname)s] %(name)s: %(message)s"


class UtcFormatter(logging.Formatter):
    converter = time.gmtime


def formatter() -> logging.Formatter:
    return UtcFormatter(LOG_FORMAT)


_LOGGER = logging.getLogger(__name__)


def log_file_path(data_dir: str) -> str:
    return os.path.join(data_dir, "logs", "evbro.log")


def access_log_path(data_dir: str) -> str:
    return os.path.join(data_dir, "logs", "access.log")


def _attach(logger: logging.Logger, mark_name: str, path: str, max_bytes: int, backups: int,
            fmt: logging.Formatter) -> Optional[str]:
    """One rotating file per logger, marked so a second call with the same path does nothing and another path replaces it."""
    for handler in list(logger.handlers):
        mark = getattr(handler, mark_name, None)
        if mark == path:
            return path
        if mark is not None:
            logger.removeHandler(handler)
            handler.close()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
    except OSError as exc:
        _LOGGER.warning("The log file could not be opened at %s: %s", path, exc)
        return None
    handler.setFormatter(fmt)
    setattr(handler, mark_name, path)
    logger.addHandler(handler)
    return path


def install_file_logging(data_dir: str) -> Optional[str]:
    """Adds the rotating file to the root logger and returns its path; None if it cannot be written (the console log goes on).

    Idempotent: a second call with the same folder does nothing, and one with another folder replaces the previous file.
    uvicorn's own lines (start, stop, «Exception in ASGI application») go to the same file: its logger does not pass them to the
    root. Its access lines go to `logs/access.log` (`install_access_logging`)."""
    path = _attach(logging.getLogger(), "_evbro_log_file", log_file_path(data_dir), LOG_FILE_MAX_BYTES, LOG_FILE_BACKUPS, formatter())
    if path is not None:
        _attach(logging.getLogger("uvicorn"), "_evbro_log_file", path, LOG_FILE_MAX_BYTES, LOG_FILE_BACKUPS, formatter())
    install_access_logging(data_dir)
    return path


# The access log (operations audit B3): one line per request, in a file of its own so its volume never pushes the application's
# lines out of their rotation. About 120 bytes a line: five files of 10 MB.
ACCESS_LOG_MAX_BYTES = 10 * 1024 * 1024
ACCESS_LOG_BACKUPS = 4
ACCESS_FORMAT = "%(asctime)s UTC %(message)s"
_VIN_IN_PATH = re.compile(r"(?<=/)[A-HJ-NPR-Z0-9]{11}([A-HJ-NPR-Z0-9]{6})(?=/|$)")


# A shared position's link (`/c/<token>`, services/share_links.py) and the other driver's link of an accident statement (`/p/<token>`,
# services/accident_reports.py): the token is the credential, so it never reaches a log
_SHARE_TOKEN_IN_PATH = re.compile(r"^/([cp])/[^/]+")


def mask_vins(path: str) -> str:
    """Each VIN in a path cut to its last six characters, as in the rest of the log."""
    return _VIN_IN_PATH.sub(lambda m: "…" + m.group(1), path)


class AccessLineFilter(logging.Filter):
    """uvicorn's access line without the query string (it may carry a token or a phone number) and with each VIN cut to its
    last six characters, as in the rest of the log. Applied to the logger, so to every place the line goes."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path = _SHARE_TOKEN_IN_PATH.sub(r"/\1/…", args[2].split("?", 1)[0])
            record.args = (args[0], args[1], mask_vins(path), args[3], args[4])
        return True


def install_access_logging(data_dir: str) -> Optional[str]:
    """uvicorn's access lines, without query strings, to `logs/access.log` in the data volume. Docker's copy of them goes away
    with the container on every deploy (operations audit B3)."""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, AccessLineFilter) for f in access.filters):
        access.addFilter(AccessLineFilter())
    return _attach(access, "_evbro_access_file", access_log_path(data_dir), ACCESS_LOG_MAX_BYTES, ACCESS_LOG_BACKUPS,
                   UtcFormatter(ACCESS_FORMAT))


class _ErrorCounter(logging.Handler):
    """Counts the ERROR (and worse) lines of the log for the console's health card: the times of the last ones, nothing of their text."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.times: "collections.deque[float]" = collections.deque(maxlen=5000)

    def emit(self, record: logging.LogRecord) -> None:
        self.times.append(record.created)


_error_counter = _ErrorCounter()


def install_error_counter() -> None:
    """Idempotent: one counter on the root logger."""
    root = logging.getLogger()
    if _error_counter not in root.handlers:
        root.addHandler(_error_counter)


def errors_since(seconds: float, now: Optional[float] = None) -> int:
    """ERROR lines logged by this process in the last `seconds` (since start-up at most; capped at 5000)."""
    limit = (now if now is not None else time.time()) - seconds
    return sum(1 for t in list(_error_counter.times) if t >= limit)
