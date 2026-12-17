"""Fuel prices outside Spain: France, Italy and Portugal (services/fuel_stations.py uses them like the Ministry's Spanish list).

Each country is one bulk file of the whole country, without a key, downloaded only when somebody looks at a map there or a refuel
there needs its price, at most once an hour (owner's request, 07-12-2026; sources checked live that night):

- **France** — prix-carburants.gouv.fr (`donnees.roulez-eco.fr/opendata/instantane`): a ZIP (≈1 MB) with one XML of ≈9 800
  stations, ISO-8859-1, coordinates × 100 000, one date per price. Licence Ouverte 2.0 (Etalab). **No brand or name**: the station
  is named by its address, so the brand discounts never apply there. E10 is the common petrol; SP95 is sold by fewer than a third.
- **Italy** — the Ministry (MIMIT) open data: two CSV files separated by `|` whose first line is «Estrazione del YYYY-MM-DD»
  (`anagrafica_impianti_attivi.csv`, ≈23 900 stations, and `prezzo_alle_8.csv`, the prices of the day before). IODL 2.0: the
  source is named under the list. «Benzina» has no E5/E10 label (it is taken as 95); the premium petrols are brand names (100
  octane), taken as 98. A few rows carry a `|` inside a name: the id is read from the left and the position from the right.
  Self-service and served prices: the self-service one.
- **Portugal** — DGEG (`precoscombustiveis.dgeg.gov.pt/api/PrecoComb/PesquisarPostos`): one JSON for the whole mainland. The
  API is not documented and publishes no terms: it may change without notice. Prices are text («1,609 €»).

Germany is left out on purpose (owner, 07-12-2026): its data needs a personal key and a contract for commercial use.
Prices older than STALE_DAYS are dropped: France and Italy keep a station's last price however old (some from 2025).
"""
from __future__ import annotations

import csv
import datetime
import io
import logging
import xml.etree.ElementTree as ET
import zipfile
from typing import Dict, List, Optional, Tuple

import aiohttp

from app.timeutil import utcnow

_LOGGER = logging.getLogger(__name__)

TIMEOUT = 60                     # seconds
STALE_DAYS = 30

FR_URL = "https://donnees.roulez-eco.fr/opendata/instantane"
IT_STATIONS_URL = "https://www.mimit.gov.it/images/exportCSV/anagrafica_impianti_attivi.csv"
IT_PRICES_URL = "https://www.mimit.gov.it/images/exportCSV/prezzo_alle_8.csv"
PT_URL = ("https://precoscombustiveis.dgeg.gov.pt/api/PrecoComb/PesquisarPostos"
          "?idsTiposComb=3201,3205,3400,3405&qtdPorPagina=99999&pagina=1")

FR_FUELS = {"SP95": "g95e5", "E10": "g95e10", "SP98": "g98e5"}
IT_FUELS = {"benzina": "g95e5", "blue super": "g98e5", "hiq perform+": "g98e5", "benzina wr 100": "g98e5",
            "benzina shell v power": "g98e5"}
PT_FUELS = {"gasolina simples 95": "g95e5", "gasolina especial 95": "g95e5p", "gasolina 98": "g98e5", "gasolina especial 98": "g98e5"}


async def _get(url: str) -> bytes:
    timeout = aiohttp.ClientTimeout(total=TIMEOUT)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": "EVbro"}) as client:
        async with client.get(url) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            return await resp.read()


def _price(text) -> Optional[float]:
    """«1.857», «1,609 €» → a price in €/l; None when it is not one (0.3–5 €)."""
    try:
        value = float(str(text).replace("€", "").replace(",", ".").strip())
    except (TypeError, ValueError):
        return None
    return value if 0.3 < value < 5 else None


def _fresh(when: Optional[datetime.datetime], now: datetime.datetime) -> bool:
    return when is not None and now - when <= datetime.timedelta(days=STALE_DAYS)


def _tidy(text) -> str:
    return " ".join(str(text or "").split())


def _keep(prices: Dict[str, float], key: str, value: float) -> None:
    """Two fuels that map to the same key (Italy's premium petrols): the cheapest one."""
    if key not in prices or value < prices[key]:
        prices[key] = value


# ───────────────────────── France ─────────────────────────
def _department(postcode) -> str:
    """The department of a French postcode: its first two digits (three overseas, Corsica's 20 kept as one)."""
    code = str(postcode or "").strip()
    if len(code) != 5 or not code.isdigit():
        return ""
    return code[:3] if code.startswith("97") else code[:2]


def parse_france(xml_bytes: bytes, now: Optional[datetime.datetime] = None) -> Tuple[List[Dict], Optional[str]]:
    """The XML of prix-carburants → stations (dicts with the fields of fuel_stations.Station) and the newest price's time."""
    now = now or utcnow()
    root = ET.fromstring(xml_bytes)
    out, newest = [], None
    for pdv in root.iter("pdv"):
        try:
            lat, lon = float(pdv.get("latitude") or 0) / 100000, float(pdv.get("longitude") or 0) / 100000
        except ValueError:
            continue
        if not lat or not lon or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        prices: Dict[str, float] = {}
        for prix in pdv.iter("prix"):
            key = FR_FUELS.get(prix.get("nom") or "")
            value = _price(prix.get("valeur"))
            try:
                when = datetime.datetime.strptime(prix.get("maj") or "", "%Y-%m-%d %H:%M:%S")
            except ValueError:
                when = None
            if key and value is not None and _fresh(when, now):
                prices[key] = value
                newest = max(newest, when) if newest else when
        if not prices:
            continue
        hours = pdv.find("horaires")
        out.append({"id": f"fr:{pdv.get('id')}", "name": "", "address": _tidy(pdv.findtext("adresse")),
                    "town": _tidy(pdv.findtext("ville")).title(), "hours": "24 h" if hours is not None and hours.get("automate-24-24") == "1" else "",
                    "lat": lat, "lon": lon, "prices": prices, "country": "fr", "zone": _department(pdv.get("cp"))})
    return out, newest.strftime("%d/%m/%Y %H:%M") if newest else None


async def fetch_france() -> Tuple[List[Dict], Optional[str]]:
    data = await _get(FR_URL)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".xml"))
        xml_bytes = z.read(name)
    return parse_france(xml_bytes)


# ───────────────────────── Italy ─────────────────────────
def _rows(text: str) -> List[List[str]]:
    """The MIMIT CSV without its first line («Estrazione del …») and its header."""
    lines = text.splitlines()
    return [row for row in csv.reader(lines[2:], delimiter="|", quoting=csv.QUOTE_NONE) if row]


def parse_italy(stations_csv: str, prices_csv: str, now: Optional[datetime.datetime] = None) -> Tuple[List[Dict], Optional[str]]:
    now = now or utcnow()
    prices: Dict[str, Dict[str, float]] = {}
    served: Dict[str, Dict[str, float]] = {}
    for row in _rows(prices_csv):
        if len(row) < 5:
            continue
        ident, desc, value, self_service, when_text = row[0], row[1].strip().lower(), _price(row[2]), row[3].strip(), row[4].strip()
        key = IT_FUELS.get(desc)
        try:
            when = datetime.datetime.strptime(when_text, "%d/%m/%Y %H:%M:%S")
        except ValueError:
            when = None
        if not key or value is None or not _fresh(when, now):
            continue
        _keep(prices.setdefault(ident, {}) if self_service == "1" else served.setdefault(ident, {}), key, value)
    out = []
    for row in _rows(stations_csv):
        if len(row) < 10:
            continue
        ident = row[0]
        own = dict(served.get(ident, {}))
        own.update(prices.get(ident, {}))                    # the self-service price wins where there are both
        if not own:
            continue
        try:
            lat, lon = float(row[-2]), float(row[-1])
        except ValueError:
            continue
        if not lat or not lon or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        brand = _tidy(row[2]) if len(row) == 10 else ""
        name = brand if brand and brand.lower() != "pompe bianche" else _tidy(row[-6])
        out.append({"id": f"it:{ident}", "name": name, "address": _tidy(row[-5]).title(), "town": _tidy(row[-4]).title(), "hours": "",
                    "lat": lat, "lon": lon, "prices": own, "country": "it", "zone": _tidy(row[-3]).upper()})
    first = stations_csv.splitlines()[0] if stations_csv else ""
    extracted = first.replace("Estrazione del", "").strip()
    try:
        source_time = datetime.datetime.strptime(extracted, "%Y-%m-%d").strftime("%d/%m/%Y")
    except ValueError:
        source_time = None
    return out, source_time


async def fetch_italy() -> Tuple[List[Dict], Optional[str]]:
    stations_csv = (await _get(IT_STATIONS_URL)).decode("utf-8", "replace")
    prices_csv = (await _get(IT_PRICES_URL)).decode("utf-8", "replace")
    return parse_italy(stations_csv, prices_csv)


# ───────────────────────── Portugal ─────────────────────────
def parse_portugal(rows: List[Dict], now: Optional[datetime.datetime] = None) -> Tuple[List[Dict], Optional[str]]:
    now = now or utcnow()
    by_id: Dict[str, Dict] = {}
    newest = None
    for r in rows:
        key = PT_FUELS.get(_tidy(r.get("Combustivel")).lower())
        value = _price(r.get("Preco"))
        try:
            when = datetime.datetime.strptime(str(r.get("DataAtualizacao") or ""), "%Y-%m-%d %H:%M")
        except ValueError:
            when = None
        lat, lon = r.get("Latitude"), r.get("Longitude")
        if not key or value is None or not _fresh(when, now) or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue
        ident = f"pt:{r.get('Id')}"
        station = by_id.setdefault(ident, {"id": ident, "name": _tidy(r.get("Marca")) or _tidy(r.get("Nome")), "address": _tidy(r.get("Morada")),
                                           "town": _tidy(r.get("Localidade") or r.get("Municipio")), "hours": "", "lat": float(lat),
                                           "lon": float(lon), "prices": {}, "country": "pt", "zone": _tidy(r.get("Distrito"))})
        if key == "g98e5" and "especial" in _tidy(r.get("Combustivel")).lower() and "g98e5" in station["prices"]:
            continue                                         # the plain 98 first; the «especial» only where there is no plain one
        station["prices"][key] = value
        newest = max(newest, when) if newest else when
    return list(by_id.values()), newest.strftime("%d/%m/%Y %H:%M") if newest else None


async def fetch_portugal() -> Tuple[List[Dict], Optional[str]]:
    import json
    payload = json.loads((await _get(PT_URL)).decode("utf-8", "replace"))
    if not payload.get("status") or not isinstance(payload.get("resultado"), list):
        raise RuntimeError(f"status={payload.get('status')!r}")
    return parse_portugal(payload["resultado"])
