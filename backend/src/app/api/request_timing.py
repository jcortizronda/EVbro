"""Which requests may take long without being slow: those that wait for the Ebro cloud or for the car.

The log calls a request slow after `main.SLOW_REQUEST_S` (operations audit A8). An order waits for the car to wake up and answer
(10-15 s is normal), and a read of the car's schedule or alarm waits for the Ebro cloud: they reached the admin console as «slow
requests» by the dozen (87 between 27-11 and 06-12-2026) and buried the few that were slow by EVbro's own doing. Those routes take
`waits_for_ebro` as a dependency and are only called slow after `WAITS_FOR_EBRO_S`.
"""
from __future__ import annotations

from fastapi import Request

WAITS_FOR_EBRO_S = 20.0
_KEY = "evbro.waits_for_ebro"


def waits_for_ebro(request: Request) -> None:
    """Dependency of a route that waits for the Ebro cloud or the car (the request's scope is the one the middleware reads)."""
    request.scope[_KEY] = True


def slow_after(scope: dict, default_s: float) -> float:
    """Seconds after which this request counts as slow."""
    return max(default_s, WAITS_FOR_EBRO_S) if scope.get(_KEY) else default_s
