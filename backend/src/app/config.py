"""Central configuration of EVbro."""
from __future__ import annotations

import os
from typing import Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # docker-compose passes `VAR=` (empty) when the user does not set it: it must mean "default",
        # not break the startup (e.g. an empty COOKIE_SECURE is not a valid boolean).
        env_ignore_empty=True,
    )

    # PostgreSQL database
    DATABASE_URL: str = "postgresql+asyncpg://evbro:evbro_password@localhost:5432/evbro"

    # Ebro account credentials
    EBRO_PHONE: str = ""
    EBRO_PASSWORD: str = ""
    EBRO_PIN: str = ""
    EBRO_AREA_CODE: str = "34"
    EBRO_VIN: Optional[str] = None  # if empty, discovered on login

    # Ebro servers (Europe by default)
    EBRO_BFF_HOST: str = "https://legend.ebroauto.com/api"
    EBRO_TSP_HOST: str = "https://tspconsole-eu.ebroauto.com"
    EBRO_CHANNEL_ID: str = "4"
    # The other brands of the same Chery platform (Omoda/Jaecoo, Chery, Lepas: core/brands.py) are always offered; the three
    # settings above only change Ebro's. (EXTRA_BRANDS_ENABLED, which kept them off, went away on 19-12-2026: an old .env line
    # is ignored.)

    # smart polling intervals (in minutes; 0 = do not poll)
    POLL_INTERVAL_PARKED_MIN: int = 60
    POLL_INTERVAL_PLUGGED_MIN: int = 30
    POLL_INTERVAL_CHARGING_MIN: int = 2
    POLL_INTERVAL_DRIVING_MIN: int = 1
    POLL_INTERVAL_DRIVING_IDLE_MIN: int = 3

    # Web server
    WEB_HOST: str = "0.0.0.0"
    WEB_PORT: int = 8080
    DEBUG: bool = False

    # Time zone used to read and write the scheduled charge times (the car stores them in UTC).
    # Mainland Spain by default; use an IANA name (e.g. Atlantic/Canary).
    TIMEZONE: str = "Europe/Madrid"

    # Contact declared to the Web Push services (Google FCM, Mozilla, Apple) when sending notices.
    # Apple rejects obviously fake addresses: use an email of yours if you use an iPhone.
    VAPID_SUBJECT: str = "mailto:evbro@example.com"

    # Frontend folder (templates + static files). Empty = `frontend/` is looked up next to the backend.
    FRONTEND_DIR: str = ""

    # On-disk persistence (tokens, taskId, invoices, encryption key). Empty = ./data
    DATA_DIR: str = ""

    # Where the live Ebro sessions are read and renewed (services/ebro_sessions.py): a folder in memory (the image sets
    # /run/evbro/sessions, a tmpfs of deploy/docker-compose.yml), never the data volume. They are rebuilt at every start from the
    # encrypted copy in the database, and every renewal is copied back there. Empty = DATA_DIR/sessions (tests and local runs).
    SESSIONS_DIR: str = ""

    # Encryption of secrets in the database (Ebro password and PIN, tokens, notification
    # channels). Empty = a random key is generated in DATA_DIR/secret.key. If set, it takes
    # precedence (at least 16 characters; e.g. `openssl rand -base64 32`). Losing it means
    # logging in to the Ebro account again and reconfiguring the channels.
    ENCRYPTION_KEY: Optional[str] = None

    # Access to EVbro (own login, cookie session)
    SESSION_DAYS: int = 30                 # days a session lasts without being used; renewed with use
    # Days from the sign-in after which a session ends however much it is used (security audit of 27-11-2026, E4). Equal to
    # SESSION_DAYS = no renewal at all: everybody signs in again every SESSION_DAYS.
    SESSION_MAX_DAYS: int = 180
    # Admin console: a second web interface on its own port, for the server administrator. 0 = disabled. The container listens on
    # ADMIN_BIND; what makes it local-only is how the port is published (deploy/docker-compose.yml): never put it behind a public proxy.
    ADMIN_PORT: int = 8082
    ADMIN_BIND: str = "0.0.0.0"
    # Webhooks of the managers may point to private addresses (e.g. Home Assistant on the LAN)? Off by default: a webhook is made
    # by the server, so it could otherwise be used to reach the server's own network.
    ALLOW_PRIVATE_WEBHOOKS: bool = False
    # `false` starts the web and the admin console only: no reads of the cloud, charge manager, climate schedules, MQTT, Traccar,
    # car channel or anonymous reports. For a restored copy, a rehearsal or a staging server, which must never sign in to the
    # managers' Ebro accounts (each sign-in can end the session of the real server) nor send orders or notices (operations audit C2).
    BACKGROUND_TASKS: bool = True
    # `true`: this process opens no connection outside the machine (only loopback and the database's host); every outside call
    # fails as without internet and the log names the host (security/offline.py). The demo of the browser tests runs with it;
    # it needs uvicorn on asyncio's loop (`--loop asyncio` or UVICORN_LOOP=asyncio), not uvloop (audit of 27-11-2026, item 39).
    OFFLINE_MODE: bool = False
    # May the managers' own servers (Traccar, MQTT broker) sit on a private address? Yes on a self-hosted EVbro: that is where they
    # usually are. `false` on a server shared with other people: the links must then resolve to public addresses only, or any
    # account could make the server connect to whatever is next to it.
    ALLOW_PRIVATE_LINKS: bool = True
    # With ALLOW_PRIVATE_LINKS=false, the managers (user ids, comma-separated) whose Traccar and broker may still sit on the LAN: the
    # operator's own account while the rest of the server only reaches public addresses (security audit of 27-11-2026, M8).
    PRIVATE_LINKS_MANAGERS: str = ""
    # Limits a new manager starts with (-1 unlimited, 0 none); the admin can change them per account.
    DEFAULT_VEHICLE_LIMIT: int = 2
    DEFAULT_MEMBER_LIMIT: int = 5
    # MB of files (documents, maintenance invoices, car photos) a manager may keep when their account has no limit of its own (-1 unlimited).
    DEFAULT_STORAGE_MB: int = 50
    COOKIE_SECURE: Optional[bool] = None   # None = automatic (Secure if the request came over HTTPS)
    ALLOWED_ORIGINS: str = ""              # extra origins allowed for POST/WS, comma-separated
    SETUP_CODE: Optional[str] = None       # code to create the first user; empty = generated and printed in the log
    # Fingerprint login (passkeys/WebAuthn). Empty = the name the browser opens the site with (the proxy's Host header).
    WEBAUTHN_RP_ID: Optional[str] = None   # e.g. evbro.example.com (no scheme or port)
    WEBAUTHN_ORIGIN: Optional[str] = None  # e.g. https://evbro.example.com (several, comma-separated)
    # The address people open EVbro at, e.g. https://evbro.example.com: the links in the e-mails are built on it, never on the
    # request's Host header. Empty = the first WEBAUTHN_ORIGIN.
    PUBLIC_URL: Optional[str] = None

    # E-mail (optional): only for the «¿Olvidaste la contraseña?» links. Without SMTP_HOST and SMTP_FROM the option is not offered.
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_FROM: Optional[str] = None        # e.g. "EVbro <no-responder@example.com>"
    SMTP_SECURITY: str = "starttls"        # starttls (port 587) | ssl (port 465) | none (only a relay on the same machine)

    # Optional MQTT integration
    MQTT_ENABLED: bool = False
    MQTT_HOST: str = "localhost"
    MQTT_PORT: int = 1883
    MQTT_USER: Optional[str] = None
    MQTT_PASSWORD: Optional[str] = None
    MQTT_TOPIC_PREFIX: str = "evbro"
    # Whose cars go to that broker: "owner" = only the cars of the oldest manager (the person who runs the server); "all" = every
    # manager's cars (only for a server where everybody trusts whoever reads the broker: positions and state travel through it).
    MQTT_PUBLISH_SCOPE: str = "owner"
    # Home Assistant: describe the car through MQTT discovery (same entities as the Home Assistant integration) and accept its commands
    MQTT_HA_DISCOVERY: bool = True
    MQTT_HA_PREFIX: str = "homeassistant"

    # The CAR's MQTT channel (Chery push: doors, locks, cable, engine and command confirmations).
    # Not to be confused with MQTT_*, which PUBLISHES the telemetry to your own broker.
    # It only works with the vehicle's OWNER account. Always on, with no setting to switch it off (owner's decision, 18-12-2026):
    # without it no order is confirmed by the car. If another client takes the account (the Home Assistant integration uses the
    # same clientId), services/car_events.py stops by itself and stays stopped. A CAR_MQTT_ENABLED left in an old .env or
    # docker-compose.yml is ignored (extra="ignore").
    # EXPERIMENT (09-11-2026): some days the cloud repeats the same position for hours while the car drives (docs/trips.md,
    # «Posición congelada»). With this on, EVbro sends «Localizar coche (GPS)» itself when it sees it (same point for 3 min with the
    # odometer advancing, at most one every 5 min, with the stored PIN). On by default since it was seen working on 21-11-2026.
    AUTO_LOCATE_ENABLED: bool = True                  # seen working on 21-11-2026 (docs/trips.md, «Posición congelada»)
    CAR_MQTT_HOST: str = "tspemqx-app-eu.ebroauto.com"
    CAR_MQTT_PORT: int = 8083
    CAR_MQTT_CERTS_SRC: str = ""   # folder with ca.pem/client.pem/client.key if the bundle is not used

    # Addresses of trips, charges, refuels and zones (services/geocoder.py): OpenStreetMap's Nominatim, or any server that speaks
    # its API (your own, or a provider's: a key the provider asks for goes in the URL itself, `https://host/v1?key=…`).
    # NOMINATIM_ENABLED=false: nothing is asked and nothing gets an address.
    NOMINATIM_URL: str = "https://nominatim.openstreetmap.org"
    NOMINATIM_ENABLED: bool = True
    # Decimals of the coordinates sent to it (what is stored is never rounded). 3 = a grid of about 111 m: the street is right
    # or the next one over, no house is told from its neighbours and the house number is left out. 4 = about 11 m: the right
    # street, and the building. 5 or more = the exact point and the house number, for a geocoder of your own. Between 2 and 6.
    NOMINATIM_COORD_DECIMALS: int = 4
    # How the person who runs this server can be reached, added to the User-Agent of those requests as the public service's
    # usage policy asks (an e-mail or a web address). Empty = only the program, its version and where its source is.
    # Never a user's data: nothing of an account is ever sent with it.
    NOMINATIM_CONTACT: str = ""
    # The whole User-Agent, to replace the one EVbro builds («EVbro/<version> (+<source>; <contact>)»). Empty = built.
    NOMINATIM_USER_AGENT: str = ""
    # Map tiles, as a Leaflet template ({z}/{x}/{y}, optionally {s}). The second one is tried when a tile of the first fails.
    # Read from the environment, empty means the default below and «none» turns the fallback off (the compose file passes them
    # empty: an older Docker Compose, like Synology's, cuts a «${VAR:-default}» at the first «}» of «{z}»). Once loaded, an
    # empty fallback means there is none. OpenStreetMap's own servers are meant for light use: a busy or paid server should
    # bring its own provider. MAP_ATTRIBUTION: the credit shown on the maps when the tiles are not OpenStreetMap's (plain text).
    MAP_TILE_URL: str = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    MAP_TILE_FALLBACK_URL: str = "https://a.tile.openstreetmap.fr/hot/{z}/{x}/{y}.png"
    MAP_ATTRIBUTION: str = ""

    @field_validator("MAP_TILE_URL", "MAP_TILE_FALLBACK_URL", mode="before")
    @classmethod
    def _map_tiles_default_when_empty(cls, value, info):
        text = str(value or "").strip()
        if not text:
            return cls.model_fields[info.field_name].default
        if info.field_name == "MAP_TILE_FALLBACK_URL" and text.lower() == "none":
            return ""
        return text

    LEGAL_OPERATOR: str = ""               # who runs this server (name shown in /legal); empty = "el administrador de este servidor"
    LEGAL_CONTACT: str = ""                # how to reach them for data requests (e-mail); shown in /legal
    # Where the source code of what runs here can be read (/legal and Ajustes → Sistema). Whoever runs a MODIFIED EVbro may point
    # this at their copy (the licence asks a modified copy to say so). Empty = the public repository.
    SOURCE_URL: str = "https://github.com/jcortizronda/EVbro"
    ANDROID_ASSETLINKS_JSON: str = ""      # /.well-known/assetlinks.json for the Android app (TWA); empty = not served
    # Fuel stations and prices from the Ministry's open service (services/fuel_stations.py): the map in Repostajes and the price
    # of a detected refuel. Downloaded only when needed, at most once an hour. False = neither is offered.
    FUEL_PRICES_ENABLED: bool = True
    # The countries whose prices are offered (services/fuel_sources.py): es, fr, it, pt. Each one is downloaded only when somebody
    # looks there; leaving one out means its source is never contacted. Germany is not offered (its data needs a key and a contract).
    FUEL_PRICE_COUNTRIES: str = "es,fr,it,pt"
    # A daily snapshot of the prices of the countries where the cars are (services/fuel_history.py): the price history of each zone and
    # of the stations near the cars. false = nothing is written (the map still works).
    FUEL_PRICE_HISTORY: bool = True
    # Carga → «Cargadores cercanos»: the official list of public charging points in Spain (DGT's National Access Point, once a day
    # and only when somebody opens the map; services/charge_stations.py). false = the card is not shown and nothing is downloaded.
    CHARGE_STATIONS_ENABLED: bool = True

    # Shared consumables catalogue: the server a bare key (`ebc_…`) belongs to. A full link (`https://server#key`) always wins.
    CATALOG_DEFAULT_URL: str = "https://catalog.evbro.app"

    # Anonymous usage statistics and error reports (services/usage_reports.py, docs/telemetry.md). Nothing is sent until the
    # administrator turns it on in the console; empty = never sent and the console says so.
    TELEMETRY_URL: str = "https://data.evbro.app"
    # Once a day, when a manager opens Ajustes → Sistema, ask GitHub for the latest EVbro release and say if it is newer
    # (services/update_check.py). On by default (owner's decision of 01-12-2026: a self-hosted server must learn that a newer
    # release exists); false = the server never asks. The request carries nothing about the users or the cars.
    UPDATE_CHECK: bool = True


settings = Settings()

if settings.OFFLINE_MODE:                   # before anything else can open a connection (security/offline.py)
    from urllib.parse import urlparse as _urlparse

    from app.security import offline as _offline
    _offline.install([_urlparse(settings.DATABASE_URL).hostname or ""])


def get_timezone():
    """Configured time zone (UTC if the name does not exist)."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        return ZoneInfo(settings.TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def get_data_dir() -> str:
    """Persistent data folder (Docker volume `evbro_data` mounted at /app/data)."""
    return settings.DATA_DIR or os.path.join(os.getcwd(), "data")
