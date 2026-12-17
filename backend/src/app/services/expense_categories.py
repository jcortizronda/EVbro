"""The expense categories: their keys and their Spanish names (the page translates them). One list for the expenses API, Costes
and the timeline; it lived in a route module that two services imported (structure audit of 27-11-2026, M2)."""
from __future__ import annotations

CATEGORIES = {
    "insurance": "Seguro", "tax": "Impuestos", "parking": "Garaje y aparcamiento", "tolls": "Peajes",
    "fines": "Multas", "wash": "Lavado", "accessories": "Accesorios", "other": "Otros",
}
