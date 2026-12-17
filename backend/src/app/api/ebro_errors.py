"""The two answers a change made in the manager's Ebro account gives when the cloud cannot be reached (structure audit A1 leftovers:
the same block was written in four routes).

424, never 401: a 401 means «no EVbro session» (docs/security.md); the Ebro account is another matter.
"""
from __future__ import annotations

from fastapi import HTTPException

from app.i18n import _


def no_session(e: RuntimeError) -> HTTPException:
    """The 424 for an Ebro session that no longer opens (`RuntimeError("no_usertoken")`); any other RuntimeError is raised again."""
    if str(e) != "no_usertoken":
        raise e
    return HTTPException(status_code=424, detail=_("No se pudo entrar en la cuenta del coche. Vuelve a conectarla en Ajustes → Cuenta y repite el cambio."))


def unreachable() -> HTTPException:
    """The 502 for a network failure on the way to the car's cloud (the caller logs which one, without the exception's text). The
    words name no brand: the account may be of any brand of the platform (core/brands.py)."""
    return HTTPException(status_code=502, detail="No se pudo conectar con la nube del coche. Vuelve a intentarlo en unos minutos.")
