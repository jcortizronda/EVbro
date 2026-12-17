"""The page's HTML as one text, with its `{% include %}` parts put back (structure audit M8, 28-11-2026).

`frontend/templates/index.html` keeps the skeleton (head, header, the order of the scripts) and includes one file per tab
(`tabs/*.html`) and per window (`modals/*.html`). Jinja serves it whole. Whatever reads the page's source instead of serving it
(the asset hash, the tests, tools/i18n_extract.py, tools/inline_styles.py) reads it through `page_source()`, which gives exactly
what the single file used to hold. Standard library only: the tools load this file by its path.
"""
from __future__ import annotations

import pathlib
import re
from typing import List, Optional


def _templates() -> pathlib.Path:
    """`frontend/templates`, looked up going up from this file as app/paths.py does (the repo root; /app in the Docker image).
    The main app passes its own folder (FRONTEND_DIR) instead."""
    for parent in pathlib.Path(__file__).resolve().parents:
        if (parent / "frontend" / "templates" / "index.html").is_file():
            return parent / "frontend" / "templates"
    raise RuntimeError("Cannot find frontend/templates")


# A part goes on a line of its own, at column 0; the part carries its own indentation. Jinja drops one trailing newline of an
# included template, and the newline after the tag puts it back.
INCLUDE = re.compile(r'^\{% include "([^"]+)" %\}\n', re.M)


def page_source(name: str = "index.html", templates: Optional[pathlib.Path] = None) -> str:
    root = templates or _templates()
    text = (root / name).read_text(encoding="utf-8")

    def part(match: "re.Match[str]") -> str:
        inner = page_source(match.group(1), root)
        return (inner[:-1] if inner.endswith("\n") else inner) + "\n"
    return INCLUDE.sub(part, text)


def page_files(templates: Optional[pathlib.Path] = None) -> List[pathlib.Path]:
    """Every file the page is made of: the skeleton and its parts."""
    root = templates or _templates()
    return sorted([root / "index.html", *root.joinpath("tabs").glob("*.html"), *root.joinpath("modals").glob("*.html")])
