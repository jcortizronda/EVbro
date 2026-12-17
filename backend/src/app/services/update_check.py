"""Notice of a newer EVbro release (release audit of 27-11-2026, A2 and §5).

A self-hosted server never learns that a newer EVbro exists. So it asks the public repository's latest GitHub release, anonymously
(no token, no identifier, nothing about the users or the cars: GitHub sees the server's IP and the `User-Agent: EVbro`), and
Ajustes → Sistema tells the managers «Hay una versión más reciente: 2026.12.2» with a link to that release's notes. On by default
since 01-12-2026 (the owner's decision); `UPDATE_CHECK=false` turns it off, and so does `OFFLINE_MODE` (a rehearsal talks to nobody).
Nothing is ever downloaded or installed: updating stays the operator's decision (deploy/actualizar.sh).

When it asks: at most once a day, and only when a manager opens Ajustes → Sistema (the answer is kept in memory for the rest of the
day). A failure is silent: no notice, and the next try waits `RETRY_AFTER_FAILURE`; nothing is retried in a loop. The address is
fixed (it is not something a user typed), so no outbound guard applies (security/netguard.py is for user-given addresses).

Versions are dates, `AAAA.MM.N` (docs/deployment.md, «Versiones»), compared as numbers: 2026.12.10 is newer than 2026.12.9. A build
without a version (`0.0.0+dev`, an image built without `EVBRO_VERSION`) never shows the notice: it cannot know what it is.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Dict, Optional, Tuple

import aiohttp

from app import build_version
from app.config import settings

_LOGGER = logging.getLogger(__name__)

REPOSITORY = "jcortizronda/EVbro"
LATEST_RELEASE_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASE_PAGE_URL = f"https://github.com/{REPOSITORY}/releases/tag/v{{version}}"
CHECK_EVERY_S = 24 * 3600
RETRY_AFTER_FAILURE_S = 6 * 3600
TIMEOUT_S = 8

# A release tag is exactly vAAAA.MM.N; the running version may carry what git describe adds after it (2026.12.1-4-gabc1234)
_RELEASE = re.compile(r"^v?(\d{4})\.(\d{1,2})\.(\d{1,4})$")
_RUNNING = re.compile(r"^v?(\d{4})\.(\d{1,2})\.(\d{1,4})(?:-.+)?$")

_latest: Optional[str] = None               # last answer: the newest release, as AAAA.MM.N
_next_check_at = 0.0                        # time.monotonic() before which nobody asks again
_lock = asyncio.Lock()


def parse_version(text: Optional[str], *, release: bool = False) -> Optional[Tuple[int, int, int]]:
    """(year, month, n) of a CalVer version, or None for anything else (a development build, an old «0.1.0», garbage). `release`
    asks for a bare release tag; otherwise the suffix of a build after a release is allowed and ignored."""
    m = (_RELEASE if release else _RUNNING).match((text or "").strip())
    if not m:
        return None
    year, month, n = (int(g) for g in m.groups())
    return (year, month, n) if 1 <= month <= 12 else None


async def _fetch_latest() -> Optional[str]:
    """The newest release of the public repository as AAAA.MM.N, or None (no release, an odd answer, no network). Tests replace it."""
    timeout = aiohttp.ClientTimeout(total=TIMEOUT_S)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "EVbro"}
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as client:
        async with client.get(LATEST_RELEASE_URL, allow_redirects=False) as res:
            if res.status != 200:
                _LOGGER.info("Update check: GitHub answered %s", res.status)
                return None
            data = await res.json(content_type=None)
    tag = data.get("tag_name") if isinstance(data, dict) else None
    parsed = parse_version(tag if isinstance(tag, str) else None, release=True)
    return "%d.%d.%d" % parsed if parsed else None


async def _refresh_if_due() -> None:
    global _latest, _next_check_at
    async with _lock:
        now = time.monotonic()
        if now < _next_check_at:
            return
        _next_check_at = now + RETRY_AFTER_FAILURE_S        # set before asking: a failure or a slow answer is not retried at once
        try:
            latest = await _fetch_latest()
        except Exception as e:                              # noqa: BLE001 — silent on purpose: no network is not an error here
            _LOGGER.info("Update check failed: %s", type(e).__name__)
            return
        if latest is not None:
            _latest = latest
            _next_check_at = now + CHECK_EVERY_S


async def status() -> Dict[str, Any]:
    """What Ajustes → Sistema shows: whether the check is on and, when the running build is older than the latest release, which
    one it is and where its notes are."""
    if not settings.UPDATE_CHECK or settings.OFFLINE_MODE:
        return {"enabled": False, "newer": False}
    current = build_version()
    running = parse_version(current)
    if running is None:                                     # a build without a version never nags (and never asks)
        return {"enabled": True, "newer": False, "current": current}
    await _refresh_if_due()
    latest = _latest
    newer = latest is not None and parse_version(latest, release=True) > running
    return {"enabled": True, "newer": newer, "current": current, "latest": latest if newer else None,
            "url": RELEASE_PAGE_URL.format(version=latest) if newer else None}


def _reset_for_tests() -> None:
    global _latest, _next_check_at
    _latest, _next_check_at = None, 0.0
