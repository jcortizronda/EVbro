"""What every request body of the API shares: no `NaN` and no infinities.

Python's JSON reader (the one FastAPI uses for request bodies) accepts the literals `NaN`, `Infinity` and `-Infinity`, and Pydantic
lets them into a `float` field that has no bounds. Saved, they broke the lists that show them with a 500 (a geofence with a `NaN`
radius, a trip with an infinite distance) and the JSON the API answers with (security audit of 27-11-2026, E8). A body model
inherits from `RequestModel` instead of `BaseModel`, and gives each field its length or range besides.

It lives here, outside `api/`, because `services/` declares request models too (`services/parts.PartIn`) and must not import the API.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict

# Bounds several request models share: a car's odometer, money and a free-text note.
KM_MAX = 5_000_000
COST_MAX = 1_000_000
NOTES_MAX = 2000


class RequestModel(BaseModel):
    """A request body: like `BaseModel`, but a float field refuses `NaN`, `Infinity` and `-Infinity` (422)."""
    model_config = ConfigDict(allow_inf_nan=False)
