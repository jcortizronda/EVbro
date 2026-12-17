"""Optional extensions, for one installation's own needs. Empty in the public repository.

A module (or package) here may define, for the **admin console**:
  - `admin_router`: an `APIRouter` the console mounts under `/api`, behind the administrator's session (like its own routes);
  - `ADMIN_SCRIPT`: the name of a `.js` file next to the module, served at `/ext/<module>.js` and loaded by the console page after
    its own script (`frontend/admin/assets/admin.js`), so it can add controls to the existing tabs, or tabs of its own (`addTab`);
  - `public_router`: an `APIRouter` the app mounts under `/api` WITHOUT a session (a status page, a route another service calls): the module
    guards its own routes (origin check, keys, limits). One that answers, with the same method, an address a route of the app
    answers (the same path, or a parameter that takes it in: `/auth/{name}` over `/auth/status`) stops the start-up
    (api/router.py `refuse_shadowing_public_routes`): it would answer in its place;
  - `PROVIDES`: names of what it adds that the public code asks about (`provides()`), e.g. "reports";
  - `ANONYMOUS_BODY_LIMITS`: `{path: bytes}` for a public route that takes a larger body than a sign-in form (security/body_limit.py).

and, for the **app** (the PWA every account uses):
  - `user_router`: an `APIRouter` the app mounts under `/api` inside the `protected` router (api/router.py): behind the account's
    session and the same-origin check, like every other route;
  - `USER_RULES`: who may call each of those routes, `{("GET", "/api/…"): "any" | "root"}` (security/access.py, `ACCOUNT_RULES`).
    A route without a rule is denied like any unclassified route; a rule for a route the module does not have, or one that would
    replace a rule of the app, is ignored, and so is one for a path with a car's identifier (`{vin}`, `{drive_id}`…): that route
    keeps the per-car check of `authorize`;
  - `USER_SCRIPT` / `USER_STYLE`: the names of a `.js` / `.css` file next to the module, served at `/ext/<module>.js` and
    `/ext/<module>.css` by the app (without a session: the page loads them before anybody signs in) and loaded by
    `static/js/core/extensions.js` after every script of the page. What the page offers such a script beyond its helpers:
    `EbroAuth.extendSignIn({ paint, submit })` and `EbroAuth.showSignIn()` to add fields of its own to the sign-in page
    (`static/js/core/auth.js`, which waits for the scripts before it paints that page); a switch of its own in Ajustes → Avisos,
    `<input type="checkbox" data-notify-flag="notify_…">`, read and saved with the others; and a kind of notice of its own in
    `NOTICE_KIND` (both in `static/js/features/notifications.js`).

and, for the **legal page** (`/legal`, services/legal_notice.py):
  - `LEGAL`: what the module adds to the page, `{section: [{"es": html, "en": html, "pt": html}, …]}` (one item may be given
    without its list), with sections from `LEGAL_SECTIONS`: «Quién más recibe algo» (`recipients`, one `<li>` each), «Cuánto
    tiempo» (`retention`, one `<p>` each), «Lo que puedes pedir y hacer tú» (`rights`, one `<li>` each), the
    paragraph on the source code at the foot of the page (`source`, sentences after where the code is) and «Quién lo ve»
    (`access`, one `<li>` each, after the server's administrator). Each item is HTML,
    rendered like a template with the page's values (`{{ contact }}`…); Spanish is the source and the other languages say the
    same. What an account accepts covers them: their Spanish text is part of the version (`legal_notice.current_version`).

and, for **«Novedades»** (services/news.py):
  - `NEWS`: entries like those of services/news.NEWS (`id`, `date`, `title` and `text` in es/en/pt), listed with the app's own;
  - `NEWS_VISIBLE`: an `async (session, user) -> bool` that decides who sees them (none = every account).

and, for Carga → **«Cargadores cercanos»** (api/routes_charge_stations.py):
  - `CHARGE_STATIONS_SOURCE`: an `async (lat, lon, radius_km, kind, min_kw, limit) -> dict | None` asked before the official list.
    A dict with `stations` (each one in the shape of `services/charge_stations.nearby`, plus whatever the module's own script
    draws) and the keys it wants beside them (`source`, `source_time`…) is the answer; `None`, or a failure, falls back to the
    official list.

`discover()` lists them; a module that fails to import is logged and skipped, so a broken extension never takes anything down.
"""
from __future__ import annotations

import importlib
import logging
import os
import pkgutil
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

_LOGGER = logging.getLogger("app.extensions")
HERE = os.path.dirname(__file__)
RULE_VALUES = ("any", "root")
LEGAL_SECTIONS = ("recipients", "retention", "rights", "source", "access")     # (new ones at the end: `extensions_digest`)
LEGAL_LANGUAGES = ("es", "en", "pt")


@dataclass
class Extension:
    name: str
    admin_router: Optional[Any] = None
    script_path: Optional[str] = None                      # the console's script
    user_router: Optional[Any] = None
    user_rules: Dict[Tuple[str, str], str] = field(default_factory=dict)
    user_script_path: Optional[str] = None                 # the app's script and sheet
    user_style_path: Optional[str] = None
    public_router: Optional[Any] = None                    # mounted by the app without a session; guards itself
    provides: frozenset = frozenset()
    body_limits: dict = field(default_factory=dict)
    legal: Dict[str, list] = field(default_factory=dict)    # what it adds to /legal: {section: [{lang: html}, …]}
    news: list = field(default_factory=list)               # what it adds to «Novedades» (services/news.py)
    news_visible: Optional[Any] = None                     # async (session, user) -> bool: who sees those
    charge_source: Optional[Any] = None                    # async (lat, lon, radius_km, kind, min_kw, limit) -> dict | None


def _file(base: str, name: Optional[str], suffix: str) -> Optional[str]:
    """The path of a file the module names, only if it is a plain name with the right suffix and exists next to the module."""
    if not isinstance(name, str) or not name.endswith(suffix) or os.path.basename(name) != name or name.startswith("."):
        return None
    path = os.path.join(base, name)
    return path if os.path.isfile(path) else None


def _usable(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _legal(module: Any) -> Dict[str, list]:
    """The module's `LEGAL` in its known shape: known sections, items with a Spanish text. An item without Spanish, or in a section
    the page does not have, is left out; a translation that is missing shows the Spanish text. Both are said in the log, and
    tests/test_legal_notice.py fails on them."""
    raw = getattr(module, "LEGAL", None)
    name = getattr(module, "__name__", "?")
    out: Dict[str, list] = {}
    for section, items in (raw.items() if isinstance(raw, dict) else ()):
        for item in ([items] if isinstance(items, dict) else items if isinstance(items, (list, tuple)) else ()):
            if section not in LEGAL_SECTIONS or not isinstance(item, dict) or not _usable(item.get("es")):
                _LOGGER.error("Extension %s: a legal text of %r is left out (unknown section or no Spanish text)", name, section)
                continue
            if not all(_usable(item.get(lang)) for lang in LEGAL_LANGUAGES):
                _LOGGER.error("Extension %s: a legal text of %r lacks a translation (the Spanish one is shown)", name, section)
            out.setdefault(section, []).append({lang: item.get(lang) if _usable(item.get(lang)) else item["es"]
                                                for lang in LEGAL_LANGUAGES})
    return out


def discover() -> list[Extension]:
    found = []
    for info in sorted(pkgutil.iter_modules([HERE]), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        try:
            module = importlib.import_module(f"{__name__}.{info.name}")
        except Exception as e:          # noqa: BLE001 — one broken extension must not stop the console or the app
            _LOGGER.error("Extension %s could not be loaded: %s", info.name, type(e).__name__)
            continue
        base = os.path.dirname(getattr(module, "__file__", None) or os.path.join(HERE, info.name))
        rules = getattr(module, "USER_RULES", None) or {}
        found.append(Extension(
            info.name,
            admin_router=getattr(module, "admin_router", None),
            script_path=_file(base, getattr(module, "ADMIN_SCRIPT", None), ".js"),
            user_router=getattr(module, "user_router", None),
            user_rules={k: v for k, v in rules.items() if isinstance(k, tuple) and len(k) == 2 and v in RULE_VALUES},
            user_script_path=_file(base, getattr(module, "USER_SCRIPT", None), ".js"),
            user_style_path=_file(base, getattr(module, "USER_STYLE", None), ".css"),
            public_router=getattr(module, "public_router", None),
            provides=frozenset(getattr(module, "PROVIDES", ())),
            body_limits=dict(getattr(module, "ANONYMOUS_BODY_LIMITS", {})),
            legal=_legal(module),
            news=list(getattr(module, "NEWS", None) or []),
            news_visible=getattr(module, "NEWS_VISIBLE", None),
            charge_source=getattr(module, "CHARGE_STATIONS_SOURCE", None),
        ))
    return found


def router_routes(router: Any, prefix: str = "/api") -> set[Tuple[str, str]]:
    """(method, full path) of every route of a router, as `security/access.py` names them; the routers it includes too (FastAPI
    keeps an included router as one entry of `routes`: `iter_route_contexts` walks them with their prefixes)."""
    out = set()
    routes = getattr(router, "routes", [])
    try:
        from fastapi.routing import iter_route_contexts
        routes = list(iter_route_contexts(routes))
    except ImportError:              # an older FastAPI copies the routes of an included router into `routes`
        pass
    for route in routes:
        for method in getattr(route, "methods", None) or ():
            if method != "HEAD":
                out.add((method, prefix + route.path))
    return out


_loaded: Optional[list[Extension]] = None


def loaded() -> list[Extension]:
    """`discover()` once per process: what the app mounts and what `provides()` answers."""
    global _loaded
    if _loaded is None:
        _loaded = discover()
    return _loaded


def provides(feature: str) -> bool:
    """Whether an extension of this installation adds `feature` (always False in the public repository)."""
    return any(feature in ext.provides for ext in loaded())


def charge_stations_sources() -> list:
    """The sources of charging points the extensions offer before the official list (always empty in the public repository)."""
    return [ext.charge_source for ext in loaded() if callable(ext.charge_source)]


def public_prefixes() -> tuple[str, ...]:
    """Where the public routes of the extensions live (`/api/<prefix>/`): they answer without a session."""
    return tuple(f"/api{ext.public_router.prefix}/" for ext in loaded() if ext.public_router is not None and ext.public_router.prefix)


def anonymous_body_limit(path: str) -> Optional[int]:
    """The body limit an extension set for one of its public routes, if any."""
    for ext in loaded():
        if path in ext.body_limits:
            return ext.body_limits[path]
    return None
