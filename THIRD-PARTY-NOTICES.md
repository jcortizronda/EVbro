# Avisos de terceros

EVbro se distribuye con la [Elastic License 2.0](LICENSE). Este fichero lista lo que el proyecto **incluye o sirve y es de otros**, con la licencia con la que cada parte se distribuye. Las licencias completas van con cada parte: la de Leaflet en `frontend/static/vendor/leaflet/LICENSE`, y las de los paquetes de Python dentro de cada paquete instalado (en la imagen Docker, en `site-packages/<paquete>-<versión>.dist-info/`).

*Third-party notices: what EVbro ships or serves that belongs to someone else, with the licence each part is distributed under. The table of Python packages is generated from the metadata of the installed packages; nothing in it is guessed.*

## En el navegador

| Parte | Versión | Licencia | Dónde |
| :--- | :--- | :--- | :--- |
| [Leaflet](https://leafletjs.com) (mapas) | 1.9.4 | BSD-2-Clause, © 2010-2023 Volodymyr Agafonkin, © 2010-2011 CloudMade | `frontend/static/vendor/leaflet/` (con su `LICENSE` y sus imágenes) |

La interfaz no carga fuentes, guiones ni hojas de estilo de terceros: usa las fuentes del sistema y todo se sirve desde el propio servidor.

**Mapas.** Las imágenes de los mapas no van en EVbro: el navegador las pide al servidor de teselas configurado (por defecto, los de OpenStreetMap y, de reserva, OpenStreetMap France). Los datos son © colaboradores de OpenStreetMap, con licencia ODbL, y cada mapa de la app lo dice. Las condiciones de uso de esos servidores son las de sus dueños.

## En el servidor (paquetes de Python)

Los paquetes de `backend/requirements.lock`, que es lo que instala la imagen Docker. La licencia es la que **declara el propio paquete** en sus metadatos instalados (`License-Expression`, si no `License`, si no sus clasificadores `License ::`), tal cual.

Para generarla de nuevo, con el entorno de `backend/` activado y los paquetes de `requirements.lock` instalados: para cada línea `paquete==versión`, `importlib.metadata.distribution(paquete).metadata` (los campos de arriba).

| Paquete | Versión | Licencia declarada |
| :--- | :--- | :--- |
| aiohappyeyeballs | 2.7.1 | PSF-2.0 (Python Software Foundation License) |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT |
| aiosignal | 1.4.0 | Apache 2.0 (Apache Software License) |
| alembic | 1.20.1 | MIT |
| annotated-doc | 0.0.5 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.15.1 | MIT |
| asyncpg | 0.32.0 | Apache-2.0 |
| attrs | 26.1.0 | MIT |
| cbor2 | 6.1.5 | MIT |
| certifi | 2026.10.23 | MPL-2.0 (Mozilla Public License 2.0 (MPL 2.0)) |
| cffi | 2.1.1 | MIT-0 |
| charset-normalizer | 3.5.2 | MIT |
| click | 8.5.0 | BSD-3-Clause |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| defusedxml | 0.7.1 | PSFL (Python Software Foundation License) |
| et_xmlfile | 2.0.0 | MIT (MIT License) |
| fastapi | 0.162.0 | MIT |
| frozenlist | 1.8.0 | Apache-2.0 |
| greenlet | 3.5.6 | MIT AND PSF-2.0 |
| h11 | 0.16.0 | MIT (MIT License) |
| http_ece | 1.2.1 | MIT (MIT License) |
| httptools | 0.9.0 | MIT |
| idna | 3.20 | BSD-3-Clause |
| Jinja2 | 3.1.6 | BSD License |
| Mako | 1.4.3 | MIT |
| MarkupSafe | 3.0.4 | BSD-3-Clause |
| multidict | 7.2.1 | Apache-2.0 |
| openpyxl | 3.1.5 | MIT (MIT License) |
| opentelemetry-api | 1.45.2 | Apache-2.0 |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause |
| paho-mqtt | 2.1.0 | EPL-2.0 OR BSD-3-Clause (OSI Approved) |
| pillow | 13.0.0 | MIT-CMU |
| propcache | 0.5.4 | Apache-2.0 |
| py-vapid | 1.9.6 | MPL-2.0 |
| pyasn1_modules | 0.4.2 | BSD (BSD License) |
| pyasn1 | 0.6.5 | BSD-2-Clause |
| pycparser | 3.12 | BSD-3-Clause |
| pycryptodome | 4.2.0 | BSD-2-Clause AND Unlicense AND MIT |
| pydantic_core | 2.50.2 | MIT |
| pydantic-settings | 2.16.2 | MIT |
| pydantic | 2.14.2 | MIT |
| pyOpenSSL | 26.4.0 | Apache License, Version 2.0 (Apache Software License) |
| python-dotenv | 1.2.4 | BSD-3-Clause |
| python-multipart | 0.0.32 | Apache-2.0 |
| pywebpush | 2.5.0 | MPL-2.0 |
| PyYAML | 6.0.3 | MIT (MIT License) |
| reportlab | 5.1.0 | BSD License |
| requests | 2.34.2 | Apache-2.0 (Apache Software License) |
| SQLAlchemy | 2.1.6 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| typing_extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.4 | MIT |
| tzdata | 2026.6 | Apache-2.0 |
| urllib3 | 2.8.0 | MIT |
| uvicorn | 0.54.0 | BSD-3-Clause |
| uvloop | 0.23.0 | MIT License |
| watchfiles | 1.3.0 | MIT (MIT License) |
| webauthn | 3.0.1 | BSD-3-Clause |
| websockets | 17.3 | BSD-3-Clause |
| yarl | 1.25.1 | Apache-2.0 |

**La imagen Docker** se construye sobre la imagen oficial `python:3.11-slim` (Debian) y le añade `curl` y `gosu` con `apt`. Python y cada paquete de Debian llevan su licencia dentro de la imagen (`/usr/share/doc/<paquete>/copyright`). La base de datos (`postgres:16-alpine`) es una imagen aparte que Docker descarga de su sitio; EVbro no la redistribuye.

## Código de otros proyectos

La comunicación con la nube del coche (`backend/src/app/core/` y `backend/src/app/vehicle/`) parte, a través de la integración de Home Assistant para Ebro del mismo autor que EVbro, de **omoda9-ha**, la integración de Home Assistant para el Omoda 9 (misma plataforma de Chery). Lo que viene de ahí está sobre todo en `core/ebro_auth.py` (el cifrado SM4 y la firma), `core/tsp_sign.py`, `core/wake.py`, `core/context.py`, `core/probe.py`, `core/pin_lockout.py`, `core/commands.py`, `core/codes.py`, `core/brands.py` (las constantes de Omoda/Jaecoo), `vehicle/cert_bundle.py` y `vehicle/certs/store.json`. omoda9-ha se distribuye con esta licencia:

```
MIT License

Copyright (c) 2026 Caslinovich

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Lo que este fichero no cubre

- **El logotipo y la marca de Ebro** (`frontend/static/icons/ebro-logo.png` y el nombre en los textos) son de su titular. EVbro no es de Ebro ni de Chery ni tiene acuerdo con ellas.
- **Los datos públicos** que el servidor descarga al usarse (precios de los carburantes del Ministerio, puntos de recarga de la DGT, precio de la luz de Red Eléctrica) no van en EVbro; la app cita su fuente donde los enseña.
