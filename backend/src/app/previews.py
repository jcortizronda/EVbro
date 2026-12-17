"""Preview features: functions not yet open to everybody.

Every account and every installation starts with none. The administrator turns them on, one by one, for a manager account from the
admin console (`PATCH /api/admin/users/{id}` with `previews`); a member account has what its manager has. The app learns which
ones the signed-in account has from `GET /api/auth/status` (`previews`) and only then shows them.

`PREVIEWS` is the list of the ones that exist. A name stored for an account that is no longer here (a preview that became a
normal function, or was dropped) is ignored, so it needs no migration to clean it up.
"""
from __future__ import annotations

from typing import Any, Iterable, List

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppUser

# None today. «obd» (reading the car through a Bluetooth OBD adapter, from the browser) was the first one, 16-12-2026, and opened to
# everybody on 17-12-2026; accounts that still have it stored simply ignore it (see above).
PREVIEWS: tuple = ()


def known(names: Any) -> List[str]:
    """The names in `names` that are previews this version knows, in the order of `PREVIEWS` and without repeats."""
    if not isinstance(names, (list, tuple, set, frozenset)):
        return []
    wanted = {n for n in names if isinstance(n, str)}
    return [p for p in PREVIEWS if p in wanted]


def unknown(names: Iterable[str]) -> List[str]:
    """The names that are not previews (what the console must not store)."""
    return [n for n in names if n not in PREVIEWS]


async def for_account(db: AsyncSession, user: AppUser) -> List[str]:
    """The previews this account has: a manager's own, a member's manager's, none for anybody else (the administrator)."""
    if user.role == "manager":
        return known(user.previews)
    if user.role == "member" and user.parent_id:
        parent = await db.get(AppUser, user.parent_id)
        return known(parent.previews) if parent is not None and parent.role == "manager" else []
    return []
