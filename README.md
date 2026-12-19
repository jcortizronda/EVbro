<p align="center">
  <img src="frontend/static/icons/icon.svg" width="112" alt="EVbro">
</p>

<h1 align="center">EVbro</h1>
<p align="center"><strong>El compañero de tu coche.</strong><br>
Tu Ebro, Omoda, Jaecoo, Chery o Lepas en el móvil: datos en directo, control remoto, viajes, cargas, mantenimiento y costes. En tu propio servidor, sin suscripciones.</p>

<p align="center"><strong>Web del proyecto:</strong> <a href="https://evbro.app">evbro.app</a>: capturas, funciones y cómo probar la demo.</p>

<p align="center"><strong>🌍 Idioma:</strong> <strong>Español</strong> · <a href="README.en.md">English</a></p>

<p align="center">
  <a href="https://github.com/jcortizronda/EVbro/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/jcortizronda/EVbro/ci.yml?branch=main&label=build" alt="Build"></a>
  <a href="https://github.com/jcortizronda/EVbro/pkgs/container/evbro"><img src="https://img.shields.io/badge/imagen-ghcr.io%2Fjcortizronda%2Fevbro-2496ED?logo=docker&logoColor=white" alt="Imagen Docker"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licencia-Elastic%202.0-blue" alt="Licencia"></a>
  <a href="https://github.com/jcortizronda/EVbro/stargazers"><img src="https://img.shields.io/github/stars/jcortizronda/EVbro?style=flat" alt="Estrellas"></a>
</p>

---

## Índice

- [Qué es](#qué-es)
- [Capturas](#capturas)
- [Qué hace](#qué-hace)
- [Estado](#estado)
- [Instalación](#instalación)
- [Documentación](#documentación)
- [Idiomas](#idiomas)
- [Apoya el proyecto](#apoya-el-proyecto)
- [Licencia](#licencia)

## Qué es

EVbro es una aplicación **autoalojada** para coches **Ebro** (S700, S800, S900 PHEV…) y para los **Omoda**, **Jaecoo**, **Chery** y **Lepas** de la misma plataforma europea. Habla con la nube de cada marca con el mismo protocolo que su app oficial y junta en un solo sitio lo que esa app no guarda: el historial completo del coche, su mantenimiento, lo que cuesta y los avisos que te importan. Se instala en un ordenador de casa con Docker, se usa desde el móvil como una app y los datos no salen de tu servidor.

## Capturas

<p align="center">
  <img src="docs/images/home.png" width="180" alt="Inicio">
  <img src="docs/images/energy.png" width="180" alt="Carga">
  <img src="docs/images/trips.png" width="180" alt="Viajes">
  <img src="docs/images/maintenance.png" width="180" alt="Mantenimiento">
  <img src="docs/images/stats.png" width="180" alt="Estadísticas">
</p>

## Qué hace

- **Inicio en vivo:** batería, autonomía, gasolina, odómetro, cierre, puertas, ventanillas, techo, neumáticos y mapa, con una figura del coche que enseña lo que está abierto.
- **Control remoto seguro:** cierre, maletero, ventanillas, techo, clima, asientos, volante, desempañado, alarma y «localizar». Lo que **abre** el coche pide el PIN en cada envío. **Climatización programada** por hora y días.
- **Carga:** objetivo de batería, parar/iniciar y programar la carga, curva y coste de cada carga según la tarifa del sitio (fija, gratuita, 2.0TD o PVPC).
- **Históricos:** viajes con ruta (reproducir, GPX), viajes largos, lugares frecuentes, geocercas con registro de entradas y salidas, repostajes con **consumo real** entre llenados, gastos y balance de costes, estadísticas mensuales y salud de la batería.
- **Mantenimiento:** plan oficial de la marca o personalizado, ITV, intervenciones con factura, consumibles y referencias; ficha del coche con seguro y documentación; **libro del coche** en PDF.
- **Avisos:** notificaciones en el móvil, Telegram, Pushover y webhook: geocercas, carga, batería, combustible, ventanas abiertas, mantenimiento, presión de neumáticos y vencimientos.
- **Varias cuentas:** gestor con sus coches, cuentas asociadas por nivel (ver, editar, controlar) y una consola de administración aparte.
- **Integraciones:** Home Assistant (los coches aparecen solos por MQTT) y posición por GPS desde un servidor Traccar.
- **Tus datos son tuyos:** exporta toda la cuenta en un ZIP, impórtala en otro servidor, y una página `/legal` dice sin letra pequeña qué se guarda y quién lo ve.

## Estado

- **Funciona con** los Ebro S900, S800 y S700, y con los Omoda, Jaecoo, Chery y Lepas de la plataforma europea de Chery, que se conectan
  con la cuenta de la app de su marca. Coches de los tres modelos de Ebro lo usan a diario.
- **Depende de la nube de cada marca**, que no tiene una API pública: si cambia, algo puede dejar de funcionar hasta que se adapte.
- **Ayuda:** abre una [incidencia](https://github.com/jcortizronda/EVbro/issues/new/choose) (en español o en inglés). Un fallo de seguridad va por [SECURITY.md](SECURITY.md).

## Instalación

Docker y veinte minutos. La guía paso a paso, para quien nunca ha montado un servidor: **[docs/instalacion.md](docs/instalacion.md)**.

Con Docker instalado (la guía explica cómo), una sola orden lo descarga, lo configura y lo arranca; te hace cuatro preguntas y al
final te dice qué abrir:

```bash
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/instalar.sh && bash instalar.sh
```

La imagen es `ghcr.io/jcortizronda/evbro`, para PC (amd64) y Raspberry Pi u otras placas ARM de 64 bits: `latest` es la última que pasó todas las pruebas, y una versión (`2026.12.1`, por fecha; ver [CHANGELOG.md](CHANGELOG.md)) fija una concreta. Actualizar es `cd ~/evbro && bash actualizar.sh` (hace antes una copia de la base de datos y dice cómo volver atrás). Para HTTPS, avisos en el móvil y copias de seguridad, sigue la guía. ¿Un fallo de seguridad? Avísalo en privado: [SECURITY.md](SECURITY.md).

## Documentación

La [guía de instalación](docs/instalacion.md) ([in English](docs/en/install.md)) explica cómo instalarlo, ponerlo con HTTPS, hacer copias de seguridad y actualizarlo.

## Idiomas

La aplicación, los avisos, el libro del coche y la consola están en **español, inglés y portugués**; cada cuenta elige el suyo en Ajustes → Sistema.

## Apoya el proyecto

Si EVbro te resulta útil, puedes apoyar su desarrollo:

[![Ko-fi](https://img.shields.io/badge/Ko--fi-Apoyar-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/jcortizronda)
[![PayPal](https://img.shields.io/badge/PayPal-Donar-00457C?logo=paypal&logoColor=white)](https://www.paypal.me/jcortizronda/)

## Licencia

[Elastic License 2.0](LICENSE): puedes instalarlo y usarlo en tu servidor; ofrecerlo a otros como servicio necesita permiso del autor.
EVbro no está afiliado a Ebro, Chery, Omoda, Jaecoo ni Lepas.
Lo que EVbro incluye de otros (Leaflet, los paquetes de Python…), con su licencia: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
