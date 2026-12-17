"""The account behind an order EVbro sends itself on a person's request (charge plan, scheduled departure), for the command audit.

A route sets `COMMAND_ACTOR` (routes_charge_plan.py) and `execute_internal` reads it, without threading the account through the
charge manager (security audit of 27-11-2026, B10). But a task started during that request copies the request's context, and with
it the account: the read that follows an order, and the charge manager's check of it, ran «as» that account, so an automatic order
they decided (the pause at the target, a resend) was written in the audit under that account, and its «Tus datos» listed orders it
never gave (security review of 01-12-2026, S5). Every task that outlives the request starts through `spawn`, with no account: what
EVbro decides on its own is audited without one, as docs/security.md says.
"""
from __future__ import annotations

import asyncio
import contextvars
from typing import Any, Coroutine, Optional

COMMAND_ACTOR: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("command_actor", default=None)


def detached() -> contextvars.Context:
    """A copy of the current context without the account (the rest, the language for instance, is kept)."""
    context = contextvars.copy_context()
    context.run(COMMAND_ACTOR.set, None)
    return context


def spawn(coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
    """`asyncio.create_task` for work that outlives the request that started it: it runs with no account behind it."""
    return asyncio.create_task(coro, context=detached())
