"""Main REST API router.

**What is public and what is not.** Everything hanging from `protected` requires a session. The only public parts are
`/api/auth/*` (so that one can log in) and `/api/ws`, which authenticates itself before
accepting the connection. (Outside `/api`, main.py serves the shared-position page `/c/<token>`, whose token is the credential.) Adding a new router: put it in `protected`. `tests/test_api_auth.py`
walks every route and fails if any is left unprotected.
"""
import logging
import re

from fastapi import APIRouter, Depends
from starlette.routing import compile_path

from app import build_commit, build_version, entitlements, extensions
from app.api.routes_accident_reports import router as accident_reports_router
from app.api.routes_account import router as account_router
from app.api.routes_account_access import router as account_access_router
from app.api.routes_account_data import router as account_data_router
from app.api.routes_auth import router as auth_router
from app.api.routes_book import router as book_router
from app.api.routes_car_events import router as car_events_router
from app.api.routes_catalog import router as catalog_router
from app.api.routes_charge_plan import router as charge_plan_router
from app.api.routes_charge_stations import router as charge_stations_router
from app.api.routes_charges import router as charges_router
from app.api.routes_climate_schedules import router as climate_schedules_router
from app.api.routes_commands import router as commands_router
from app.api.routes_costs import router as costs_router
from app.api.routes_departure import router as departure_router
from app.api.routes_documents import router as documents_router
from app.api.routes_drives import router as drives_router
from app.api.routes_expenses import router as expenses_router
from app.api.routes_fuel_discounts import router as fuel_discounts_router
from app.api.routes_fuel_stations import router as fuel_stations_router
from app.api.routes_geofences import router as geofences_router
from app.api.routes_journeys import router as journeys_router
from app.api.routes_legal import router as legal_router
from app.api.routes_loan import router as loan_router
from app.api.routes_maintenance import router as maintenance_router
from app.api.routes_maintenance_advice import router as maintenance_advice_router
from app.api.routes_maintenance_plan import router as maintenance_plan_router
from app.api.routes_manual_charges import router as manual_charges_router
from app.api.routes_members import router as members_router
from app.api.routes_news import router as news_router
from app.api.routes_notifications import router as notifications_router
from app.api.routes_parts import router as parts_router
from app.api.routes_passkey_login import router as passkey_login_router
from app.api.routes_passkeys import router as passkeys_router
from app.api.routes_plug_petrol import router as plug_petrol_router
from app.api.routes_refuels import router as refuels_router
from app.api.routes_sessions import router as sessions_router
from app.api.routes_shares import router as shares_router
from app.api.routes_stats import router as stats_router
from app.api.routes_telemetry import client_router as telemetry_client_router
from app.api.routes_timeline import router as timeline_router
from app.api.routes_timers import router as timers_router
from app.api.routes_traccar import router as traccar_router
from app.api.routes_update import router as update_router
from app.api.routes_vehicles import router as vehicles_router
from app.api.routes_ws import router as ws_router
from app.security import access
from app.security.access import authorize
from app.security.auth import require_auth, verify_origin

_LOGGER = logging.getLogger("app.api")

api_router = APIRouter(prefix="/api")

# Public: log in (with an origin check against "login CSRF")
api_router.include_router(auth_router, dependencies=[Depends(verify_origin)])
api_router.include_router(passkey_login_router, dependencies=[Depends(verify_origin)])     # /api/auth/passkeys/login/*
# This installation's own public routes (app/extensions; none in the public repository). Each
# module guards its own (origin check, keys, limits) and lists them for tests/test_api_auth.py.
for _ext in extensions.loaded():
    if _ext.public_router is not None:
        api_router.include_router(_ext.public_router)

# Protected: valid session + same origin on requests that modify data
# Some areas also ask `entitlements` whether this installation lets the account use them (always yes unless the installation has
# a rule of its own). Routes of an area that live inside another router carry the same dependency themselves.
# `limit_history` is the other half: the routers that show recorded history read only the recent part for an account without
# `history_full` (nothing is deleted; db/history_view.py).
protected = APIRouter(dependencies=[Depends(verify_origin), Depends(require_auth), Depends(authorize)])
protected.include_router(account_router)
protected.include_router(account_access_router)     # «Qué tiene acceso a tu cuenta»: names and dates only
protected.include_router(notifications_router)
protected.include_router(vehicles_router)
protected.include_router(car_events_router)
protected.include_router(drives_router, dependencies=[Depends(entitlements.limit_history)])
protected.include_router(charges_router, dependencies=[Depends(entitlements.limit_history)])
protected.include_router(manual_charges_router, dependencies=[Depends(entitlements.limit_history)])     # charges typed by the user or imported from a file
protected.include_router(charge_plan_router)
protected.include_router(commands_router)
protected.include_router(geofences_router, dependencies=[Depends(entitlements.limit_history)])     # the entries and exits are history
protected.include_router(maintenance_router, dependencies=[Depends(entitlements.require("maintenance"))])
protected.include_router(maintenance_plan_router, dependencies=[Depends(entitlements.require("maintenance"))])
protected.include_router(maintenance_advice_router, dependencies=[Depends(entitlements.require("maintenance"))])     # EVbro's recommendations outside the brand's plan
protected.include_router(refuels_router)
protected.include_router(charge_stations_router)    # public charging points near the car (the DGT's access point)
protected.include_router(fuel_stations_router)      # stations near the car and their prices (the Ministry's list)
protected.include_router(fuel_discounts_router)     # the space's brand discounts, used by the station lists and refuel prices
protected.include_router(plug_petrol_router)         # «¿gasolina o enchufe?» of a car (services/plug_or_petrol.py)
protected.include_router(timeline_router, dependencies=[Depends(entitlements.limit_history)])
protected.include_router(stats_router, dependencies=[Depends(entitlements.require("stats"))])
protected.include_router(climate_schedules_router)
protected.include_router(departure_router)
protected.include_router(traccar_router, dependencies=[Depends(entitlements.require("integrations"))])
protected.include_router(catalog_router)
protected.include_router(account_data_router)
protected.include_router(legal_router)              # source code of what runs here; the privacy notice (legal audit)
protected.include_router(book_router, dependencies=[Depends(entitlements.require("book"))])
protected.include_router(expenses_router, dependencies=[Depends(entitlements.require("costs"))])
protected.include_router(journeys_router, dependencies=[Depends(entitlements.require("history_full"))])     # sums over any span of the history
protected.include_router(members_router, dependencies=[Depends(entitlements.require("members"))])
protected.include_router(parts_router, dependencies=[Depends(entitlements.require("maintenance"))])
protected.include_router(costs_router, dependencies=[Depends(entitlements.require("costs"))])
protected.include_router(loan_router, dependencies=[Depends(entitlements.require("costs"))])     # the car's loan and its early repayments
protected.include_router(documents_router)
protected.include_router(passkeys_router)
protected.include_router(news_router)               # «Novedades»: what is new for the person using EVbro
protected.include_router(shares_router)             # links that show where the car is (the link itself: main.py, /c/<token>)
protected.include_router(timers_router)             # «Avísame»: a notice some time after parking or after a charge began
protected.include_router(accident_reports_router)    # accident statements (the other driver's page: main.py, /p/<token>)
protected.include_router(sessions_router)           # the account's open sessions: see them, close one, close the others
protected.include_router(telemetry_client_router)
protected.include_router(update_router)              # a newer release? (UPDATE_CHECK, managers only)


@protected.get("/version", tags=["System"])
async def get_version():
    """Version of EVbro and the commit the image was built from (Ajustes → Sistema)."""
    return {"version": build_version(), "commit": build_commit()}


_PATH_PARAM = re.compile(r"\{([^}:]+)(?::[^}]*)?\}")


def names_a_car(template: str) -> bool:
    """Whether a route's path carries an identifier of a car or of something of a car (`{vin}`, `{drive_id}`…)."""
    return any(name in access.VEHICLE_RESOURCE_PARAMS for name in _PATH_PARAM.findall(template))


def include_extensions(router: APIRouter) -> None:
    """This installation's own extensions (app/extensions; none in the public repository): their routes go inside `protected`,
    behind the session like every other, and their rules join `ACCOUNT_RULES`. A rule for a route the extension does not have,
    or one the app already has, is not taken: an extension can classify its own routes, never change the app's. Nor is a rule
    for a path with a car's identifier: an account rule skips the per-car check (`authorize`), so such a route keeps it, with the
    level of its method, like the app's own (security review of 01-12-2026, S4)."""
    for ext in extensions.discover():
        if ext.user_router is None:
            continue
        own = extensions.router_routes(ext.user_router)
        for key, rule in ext.user_rules.items():
            if key in own and key not in access.ACCOUNT_RULES and not names_a_car(key[1]):
                access.ACCOUNT_RULES[key] = rule
            else:
                _LOGGER.warning("Extension %s: rule for %s %s not taken", ext.name, *key)
        router.include_router(ext.user_router)
        _LOGGER.info("App extension loaded: %s", ext.name)


_SAMPLE_VALUES = {"IntegerConvertor": "1", "FloatConvertor": "1.5", "UUIDConvertor": "00000000-0000-4000-8000-000000000000"}


def _matcher(path: str):
    """How a route's path matches (as the router compiles it) and one address it answers, each parameter filled with a value its
    converter takes."""
    regex, _format, convertors = compile_path(path)
    sample = _PATH_PARAM.sub(lambda m: _SAMPLE_VALUES.get(type(convertors.get(m.group(1))).__name__, "x"), path)
    return regex, sample


def refuse_shadowing_public_routes(public: list, app_routers: list) -> None:
    """A public route of an extension is mounted before the app's and would answer in their place, without a session: one that
    answers, with the same method, an address a route of the app answers stops the start-up (security review of 01-12-2026, S4).
    Compared by how the paths match, not by how they are written: a public `GET /auth/{name}` answers `/auth/status` too, and the
    comparison of their shapes let it through (second review, N4)."""
    taken = [(method, path, *_matcher(path)) for r in app_routers for method, path in extensions.router_routes(r)]
    for name, public_router in public:
        clash = set()
        for method, path in extensions.router_routes(public_router):
            regex, sample = _matcher(path)
            if any(method == m and (regex.match(own_sample) or own_regex.match(sample)) for m, _p, own_regex, own_sample in taken):
                clash.add(f"{method} {path}")
        if clash:
            raise RuntimeError(f"Extension {name}: its public route(s) {', '.join(sorted(clash))} would replace the app's own")


include_extensions(protected)
refuse_shadowing_public_routes([(e.name, e.public_router) for e in extensions.loaded() if e.public_router is not None],
                               [protected, auth_router, passkey_login_router, ws_router])
api_router.include_router(protected)

# WebSocket: checks session and origin itself (HTTP dependencies do not apply to WS)
api_router.include_router(ws_router)
