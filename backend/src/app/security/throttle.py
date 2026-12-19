"""Limit on failed login attempts (in memory).

Sliding window per key: if a key piles up `max_failures` failures within `window_s`, it stays
blocked until the oldest failure leaves the window. It is in memory on purpose: restarting the
server resets it, but an attacker does not control restarts.
"""
from __future__ import annotations

import ipaddress
import math
import time
import weakref
from collections import deque
from typing import Tuple

from fastapi import HTTPException

from app.i18n import _

_INSTANCES: "weakref.WeakSet[LoginThrottle]" = weakref.WeakSet()


def client_group(ip: str) -> str:
    """What the limits count by: an IPv4 address as it is, an IPv6 one by its /64 network (security audit of 27-11-2026, E2). A
    home or a phone line gets a whole /64 and picks any address inside it at will, so counting by address gave an attacker
    millions of fresh starts. An IPv4 address written as IPv6 (`::ffff:a.b.c.d`) is that IPv4 address. Anything else (a test
    client's made-up name) is used as it is."""
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return ip
    if addr.version == 6:
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


def reset_all() -> None:
    """Forgets every attempt of every limiter (the tests start each one clean: they live in memory, module by module)."""
    for throttle in list(_INSTANCES):
        throttle._fails.clear()


class LoginThrottle:
    def __init__(self, max_failures: int, window_s: int = 900) -> None:
        self.max_failures = max_failures
        self.window_s = window_s
        self._fails: dict[str, deque[float]] = {}
        _INSTANCES.add(self)

    def _recent(self, key: str, now: float) -> deque[float]:
        q = self._fails.get(key)
        if q is None:
            return deque()
        while q and now - q[0] >= self.window_s:
            q.popleft()
        if not q:
            self._fails.pop(key, None)
        return q

    def retry_after(self, key: str) -> int:
        """Seconds until a retry is allowed (0 = allowed)."""
        now = time.monotonic()
        q = self._recent(key, now)
        if len(q) < self.max_failures:
            return 0
        return max(1, int(q[0] + self.window_s - now) + 1)

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        self._recent(key, now)
        self._fails.setdefault(key, deque()).append(now)
        if len(self._fails) > 10_000:                       # keeps it from growing without bound under attack
            for k in list(self._fails):
                self._recent(k, now)

    def begin(self, key: str) -> float:
        """Counts an attempt as failed BEFORE it is checked, so attempts still in flight count too: forty requests sent at once
        used to pass the check together, since each failure was written only after its slow password hash (security audit of
        27-11-2026, B2). A correct one is taken back with `forgive`."""
        now = time.monotonic()
        self.record_failure(key)
        return self._fails[key][-1] if self._fails.get(key) else now

    def forgive(self, key: str, stamp: float) -> None:
        q = self._fails.get(key)
        if q:
            try:
                q.remove(stamp)
            except ValueError:
                pass
            if not q:
                self._fails.pop(key, None)

    def reset(self, key: str) -> None:
        self._fails.pop(key, None)

    def braked(self) -> int:
        """How many keys (addresses, names) have to wait right now."""
        return sum(1 for key in list(self._fails) if self.retry_after(key) > 0)

    def clear(self) -> int:
        """Forgets every attempt (the admin console's «Quitar bloqueos de entrada») and says how many keys had to wait."""
        braked = self.braked()
        self._fails.clear()
        return braked


class AccountBrake(LoginThrottle):
    """A soft brake per account name for failed sign-ins spread over many addresses (security audit of 27-11-2026, E2): the
    per-address limits do not see them. Up to `free` failures in the window nothing happens; after that, each new attempt has to
    wait after the last failure 2, 4, 8… seconds, `max_wait_s` at most. It never locks the account (whoever knows a username must
    not be able to keep its owner out): the owner waits a minute at worst, while a botnet is held to about one guess a minute.
    Like the others, an attempt is written down before it is checked (`begin`) and taken back if it was right (`forgive`)."""

    def __init__(self, free: int = 10, window_s: int = 900, max_wait_s: int = 60) -> None:
        super().__init__(max_failures=free, window_s=window_s)
        self.max_wait_s = max_wait_s

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        q = self._recent(key, now)
        over = len(q) - self.max_failures
        if over < 0:
            return 0
        wait = min(self.max_wait_s, 2 ** (over + 1))
        return max(0, math.ceil(q[-1] + wait - now))


def check_throttle(*pairs: Tuple[LoginThrottle, str]) -> None:
    """Refuses with 429 and its Retry-After while any (limit, key) pair is blocked. One function for every route that limits
    attempts (structure audit M2: it was private to routes_auth, imported from there by three other routes, and copied in the
    console's sign-in)."""
    wait = max((t.retry_after(k) for t, k in pairs), default=0)
    if wait:
        raise HTTPException(
            status_code=429, headers={"Retry-After": str(wait)},
            detail=_("Demasiados intentos fallidos. Espera {p0} min antes de reintentar.", p0=max(1, wait // 60)))
