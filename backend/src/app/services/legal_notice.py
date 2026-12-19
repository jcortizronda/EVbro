"""The `/legal` page (legal notice and privacy): what it says is filled in from what this installation really does.

Legal audit of 27-11-2026 (P-16, P-18, §5): the page must say what the code does, so the figures that depend on the installation
are read here instead of being written in the text: the retention periods the administrator set (services/retention.py), the size
the server's own log may reach before its oldest lines go (logging_setup.py) and whether this server is linked to an online parts
catalogue that receives the proposals (services/catalog_remote.py).

The text lives in `frontend/templates/legal/<lang>.html`, one file per language; `legal.html` is the frame that picks one. Spanish
is the source; the English and Portuguese files say the same, section by section (tests/test_legal_notice.py checks that the three
have the same sections, the same links and use the same values). The app's dictionaries are not used for this page: a legal text
is translated as a whole, not sentence by sentence.

An installation's own extensions (app/extensions; none in the public repository) may add items to three sections of the page
(`LEGAL`, see app/extensions/__init__.py): the page renders them in place and the version an account accepts covers them
(`current_version`).
"""
from __future__ import annotations

import hashlib
import logging
import pathlib
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from fastapi import Request
from jinja2 import Environment
from markupsafe import Markup
from sqlalchemy.exc import SQLAlchemyError

from app import i18n
from app.config import Settings, settings
from app.db.models import CatalogRemote
from app.db.session import async_session_factory
from app.logging_setup import ACCESS_LOG_BACKUPS, ACCESS_LOG_MAX_BYTES, LOG_FILE_BACKUPS, LOG_FILE_MAX_BYTES
from app.paths import frontend_dir
from app.services import account_transfer, catalog_remote, geocoder, retention

_LOGGER = logging.getLogger(__name__)
PUBLIC_SOURCE_URL = Settings.model_fields["SOURCE_URL"].default            # EVbro's public repository

# ───────────────────────── version of the text (legal audit P-2) ─────────────────────────
# What an account accepts is this version of `frontend/templates/legal/es.html` (the source; the translations follow it). Accounts
# that accepted another one, or none, are asked once at their next sign-in (`needs_notice`). CHANGING THE TEXT: add a new version
# at the end of LEGAL_TEXTS with the digest test_the_legal_version_matches_the_text prints, and point LEGAL_VERSION at it; never
# edit the digest of a version already published (it is what the accounts that accepted it read).
# A server whose extensions add texts to the page asks for more than this: see `current_version`.
LEGAL_TEXTS: Dict[str, str] = {
    "2026-11-29": "6b70ea4c9e5c5660820f4b277fb430268e652434daae1faff217963d690d232e",
    "2026-12-01": "670429d25bf35363e804fcc32b7c535cae723680a1cfa68c3c377ac040153ae1",
    "2026-12-02": "f5378316b706fb7b76c4b31e7a2e0bed5ac87250b34d9adcd1fb1964a52e90b8",
    "2026-12-03": "dacb0521c4d8adcb24a012b957647e81d8329fc6f1385a72f4f5d86e342cc5b7",      # «Quién lo ve»: whoever has a shared position's link (services/share_links.py)
    "2026-12-04": "4de081b2d7a280dcb483f61bf42adc256edcbc052910a1a6d46d3fb9363142f1",      # accident reports: what is kept, the other driver, their data (services/accident_reports.py)
    # «Quién lo ve»: what the administrator does not see of a car, said item by item (an extension may add what its console shows).
    # Its digest was taken again without the foot (see `text_digest`) on 17-12-2026, when the licence changed: same text otherwise
    "2026-12-14": "344338550940205a35134407a95ee29a718cdf75e966209911838f933d1a2a34",
    # The whole text speaks of every brand (Ebro, Omoda, Jaecoo, Chery, Lepas): the car's account (phone or e-mail), the maker's
    # cloud, no agreement with any maker; and «Quién más recibe algo» adds Alibaba Cloud's captcha, used when a car of the other
    # brands resets its account's password or PIN (core/ebro_reset.py, «v3»)
    "2026-12-18": "ef5a42a2b75a44a2a954563dc6101af91738834c79902513892b0315bf7cd221",
}
LEGAL_VERSION = "2026-12-18"
LEGAL_SOURCE = pathlib.Path(frontend_dir()) / "templates" / "legal" / "es.html"


# The foot of the page (`id="codigo"`: the version that runs here, where its code is and its licence) says what the software is, not
# what is done with anybody's data: changing it is not a new text to accept (17-12-2026: the licence went from the AGPL to the
# Elastic License 2.0 without asking every account again). The versions before 2026-12-14 were digested with their foot.
_FOOT = re.compile(r'<p class="legal-foot" id="codigo">.*?</p>', re.S)


def text_digest(text: Optional[str] = None) -> str:
    """SHA-256 of the Spanish text without its foot and with its whitespace collapsed (re-indenting is not a new text; any word is)."""
    raw = LEGAL_SOURCE.read_text(encoding="utf-8") if text is None else text
    raw = _FOOT.sub("", raw, count=1)
    return hashlib.sha256(" ".join(raw.split()).encode("utf-8")).hexdigest()


# ───────────────────────── what the extensions add (app/extensions; none in the public repository) ─────────────────────────
# Their items are part of what an account accepts: on a server with any, the version is LEGAL_VERSION + «+» + the first
# EXTENSION_DIGEST_CHARS hex characters of the digest of their Spanish texts (2026-12-01+1a2b3c4d). Changing an extension's
# wording, adding or removing one asks again only on the servers that run it; without extensions (the public repository) the
# version is LEGAL_VERSION. Their texts are digested as written in the extension (a template), like es.html: a value the page
# fills in (a number of days the administrator sets) is not a new text.
EXTENSION_DIGEST_CHARS = 8
_SNIPPETS = Environment(autoescape=True)          # the items are HTML written by the extension; the values they use are escaped


def extension_texts() -> List[Tuple[str, Dict[str, list]]]:
    """(name, {section: [{lang: html}, …]}) of every loaded extension that adds something to the page, by name."""
    from app import extensions
    return [(ext.name, ext.legal) for ext in extensions.loaded() if ext.legal]


def extensions_digest(parts: Optional[List[Tuple[str, Dict[str, list]]]] = None) -> Optional[str]:
    """SHA-256 of the Spanish texts the extensions add (in the page's order of sections), or None when they add nothing."""
    from app.extensions import LEGAL_SECTIONS
    parts = extension_texts() if parts is None else parts
    lines = [f"{name}\x1f{section}\x1f{' '.join(item['es'].split())}"
             for name, legal in sorted(parts, key=lambda p: p[0]) for section in LEGAL_SECTIONS for item in legal.get(section, ())]
    return hashlib.sha256("\x1e".join(lines).encode("utf-8")).hexdigest() if lines else None


def current_version() -> str:
    """The version an account accepts on this server: LEGAL_VERSION, plus the digest of what its extensions add, if anything."""
    digest = extensions_digest()
    return LEGAL_VERSION if digest is None else f"{LEGAL_VERSION}+{digest[:EXTENSION_DIGEST_CHARS]}"


def extension_items(lang: str, values: Dict[str, Any]) -> Dict[str, List[Markup]]:
    """The extensions' items of each section in `lang`, rendered with the page's values. One that fails is left out and logged
    (the page must load); tests/test_legal_notice.py renders every one in every language."""
    from app.extensions import LEGAL_SECTIONS
    out: Dict[str, List[Markup]] = {section: [] for section in LEGAL_SECTIONS}
    for name, legal in extension_texts():
        for section, items in legal.items():
            for item in items:
                try:
                    out[section].append(Markup(_SNIPPETS.from_string(item.get(lang) or item["es"]).render(**values)))
                except Exception as exc:              # noqa: BLE001 — a broken item must not take the legal page down
                    _LOGGER.error("Extension %s: a legal text of %s could not be rendered: %s", name, section, type(exc).__name__)
    return out


def needs_notice(user) -> bool:
    """Does this account have to see the notice screen? Never the administrator (it does not use the app). Everybody else until
    they acknowledge the current version; a member account also until it has seen whose account it is (P-3)."""
    if user is None or user.role == "admin":
        return False
    if user.privacy_version != current_version():
        return True
    return user.role == "member" and user.shared_notice_at is None


def page_language(request: Request) -> str:
    """`?lang=xx` (the links at the top of the page) wins; otherwise the language of the request (cookie, then the browser)."""
    asked = (request.query_params.get("lang") or "").strip().lower()
    return asked if asked in i18n.SUPPORTED else i18n.get_language()


def source_url() -> str:
    """Where the source of what runs here can be read (legal audit L-4). `SOURCE_URL` empty, or not an http(s) address, gives the
    public repository: a server that runs a modified copy can point it at its own."""
    value = (settings.SOURCE_URL or "").strip()
    if not value.lower().startswith(("https://", "http://")) or any(c in value for c in "\"'<> "):
        return PUBLIC_SOURCE_URL
    return value


def source_label(url: str) -> str:
    """The address without its scheme, as the page prints it."""
    return url.split("://", 1)[-1].rstrip("/")


def build() -> Dict[str, Optional[str]]:
    """The version and the commit this server runs (the image's build arguments, app/__init__.py)."""
    from app import DEV_VERSION, build_commit, build_version

    version = build_version()
    commit = build_commit()
    return {"version": None if version == DEV_VERSION else version, "commit": commit[:7] if commit else None}


def geocoder_rounding() -> Optional[str]:
    """How much the points sent to the address search are rounded (`NOMINATIM_COORD_DECIMALS`), as the page says it; None when they
    go out exact (from `geocoder.EXACT_DECIMALS` on)."""
    decimals = geocoder.coord_decimals()
    return None if decimals >= geocoder.EXACT_DECIMALS else {2: "1 km", 3: "100 m"}.get(decimals, "10 m")


def geocoder_host() -> Optional[str]:
    """Who gets the points for the address search: the host of `NOMINATIM_URL`, or None when the server asks nobody
    (`NOMINATIM_ENABLED=false`). The page names OpenStreetMap only when it is the public Nominatim."""
    if not settings.NOMINATIM_ENABLED:
        return None
    return urlparse(settings.NOMINATIM_URL).hostname or None


def log_file_mb() -> int:
    """How much the server's own log (logs/evbro.log and its rotated copies) may hold before the oldest lines go."""
    return round(LOG_FILE_MAX_BYTES * (LOG_FILE_BACKUPS + 1) / (1024 * 1024))


def access_log_mb() -> int:
    """The same for the access log (logs/access.log): one line per request, with the client's address (operations audit B3)."""
    return round(ACCESS_LOG_MAX_BYTES * (ACCESS_LOG_BACKUPS + 1) / (1024 * 1024))


async def _installation_facts() -> Dict[str, Any]:
    """What the page needs from the database: the retention periods and the online catalogue, if any. Never fails the page."""
    facts: Dict[str, Any] = {"retention": dict(retention.DEFAULTS), "catalog_host": None}
    try:
        async with async_session_factory() as session:
            facts["retention"] = await retention.get_config(session)
            row: Optional[CatalogRemote] = await session.get(CatalogRemote, 1)
            if row is not None and row.source == "remote" and row.link:
                try:
                    url, _ = catalog_remote.parse_link(row.link)
                    facts["catalog_host"] = urlparse(url).netloc or url
                except catalog_remote.RemoteError:
                    facts["catalog_host"] = None             # a link that does not work sends nothing
    except SQLAlchemyError as exc:                         # the page is public and must load even with the database down
        _LOGGER.warning("The legal page could not read this installation's settings: %s", type(exc).__name__)
    return facts


async def page_context(request: Request) -> Dict[str, Any]:
    lang = page_language(request)
    url = source_url()
    facts = await _installation_facts()
    values = {
        "lang": lang,
        "content": f"legal/{lang}.html",
        "languages": [(code, i18n.NAMES[code]) for code in i18n.SUPPORTED],
        "operator": settings.LEGAL_OPERATOR.strip(),
        "contact": settings.LEGAL_CONTACT.strip(),
        "host": request.headers.get("x-forwarded-host", request.headers.get("host", "")),
        # What runs here and where its source is (L-4)
        **build(),
        "source_url": url,
        "source_label": source_label(url),
        "source_is_public": url == PUBLIC_SOURCE_URL,
        # what EVbro ships that belongs to others (legal audit L-6); a modified copy says where in its own code
        "notices_url": f"{PUBLIC_SOURCE_URL}/blob/main/THIRD-PARTY-NOTICES.md" if url == PUBLIC_SOURCE_URL else None,
        "snapshots_days": facts["retention"].get("snapshots_days", 0),
        "trips_days": facts["retention"].get("trips_days", 0),
        "charges_days": facts["retention"].get("charges_days", 0),
        "catalog_host": facts["catalog_host"],
        "log_mb": log_file_mb(),
        "access_log_mb": access_log_mb(),
        "legal_version": current_version(),
        "readings_days": account_transfer.READINGS_DAYS,       # the raw readings the «my data» export carries (P-7)
        "geocoder_host": geocoder_host(),                       # None: the server sends no point anywhere
        "geocoder_rounding": geocoder_rounding(),               # what leaves for the address search (audit item 36)
        "geocode_cache_days": facts["retention"].get("geocode_cache_days", 0),   # how long its answers stay (audit item 48)
    }
    return {**values, "extension_legal": extension_items(lang, values)}
