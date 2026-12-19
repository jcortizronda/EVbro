<p align="center">
  <img src="frontend/static/icons/icon.svg" width="112" alt="EVbro">
</p>

<h1 align="center">EVbro</h1>
<p align="center"><strong>Your car's companion.</strong><br>
Your Ebro, Omoda, Jaecoo, Chery or Lepas on your phone: live data, remote control, trips, charges, maintenance and costs. On your own server, no subscriptions.</p>

<p align="center"><strong>Project website:</strong> <a href="https://evbro.app">evbro.app</a> (in Spanish): screenshots, features and how to try the demo.</p>

<p align="center"><strong>🌍 Language:</strong> <a href="README.md">Español</a> · <strong>English</strong></p>

<p align="center">
  <a href="https://github.com/jcortizronda/EVbro/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/jcortizronda/EVbro/ci.yml?branch=main&label=build" alt="Build"></a>
  <a href="https://github.com/jcortizronda/EVbro/pkgs/container/evbro"><img src="https://img.shields.io/badge/image-ghcr.io%2Fjcortizronda%2Fevbro-2496ED?logo=docker&logoColor=white" alt="Docker image"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-Elastic%202.0-blue" alt="Licence"></a>
  <a href="https://github.com/jcortizronda/EVbro/stargazers"><img src="https://img.shields.io/github/stars/jcortizronda/EVbro?style=flat" alt="Stars"></a>
</p>

---

## Contents

- [What it is](#what-it-is)
- [Screenshots](#screenshots)
- [What it does](#what-it-does)
- [Status](#status)
- [Installation](#installation)
- [Documentation](#documentation)
- [Languages](#languages)
- [Support the project](#support-the-project)
- [Licence](#licence)

## What it is

EVbro is a **self-hosted** application for **Ebro** cars (S700, S800, S900 PHEV…) and for the **Omoda**, **Jaecoo**, **Chery** and **Lepas** cars of the same European platform. It talks to each brand's cloud with the same protocol as its official app and gathers in one place what that app does not keep: the car's full history, its maintenance, what it costs and the alerts that matter to you. It installs on a home computer with Docker, is used from the phone like an app, and the data never leaves your server.

## Screenshots

<p align="center">
  <img src="docs/images/home.png" width="180" alt="Home">
  <img src="docs/images/energy.png" width="180" alt="Charging">
  <img src="docs/images/trips.png" width="180" alt="Trips">
  <img src="docs/images/maintenance.png" width="180" alt="Maintenance">
  <img src="docs/images/stats.png" width="180" alt="Statistics">
</p>

## What it does

- **Live home screen:** battery, range, petrol, odometer, lock, doors, windows, sunroof, tyres and map, with a car figure that shows what is open.
- **Safe remote control:** lock, boot, windows, sunroof, climate, seats, steering wheel, defrost, alarm and "find me". Whatever **opens** the car asks for the PIN on every send. **Scheduled climate** by time and days.
- **Charging:** battery target, stop/start and schedule charging, curve and cost of each charge from the tariff of the place (fixed, free, Spanish 2.0TD or PVPC).
- **History:** trips with route (replay, GPX), journeys, frequent places, geofences with an arrival/departure log, fuel-ups with **real consumption** between fill-ups, expenses and cost balance, monthly statistics and battery health.
- **Maintenance:** the brand's official plan or a custom one, roadworthiness test, jobs with invoices, consumables and part numbers; car sheet with insurance and documents; **car book** as PDF.
- **Alerts:** phone notifications, Telegram, Pushover and webhook: geofences, charging, battery, fuel, windows left open, maintenance, tyre pressure and due dates.
- **Several accounts:** a manager with their cars, linked accounts by level (view, edit, control) and a separate admin console.
- **Integrations:** Home Assistant (the cars appear on their own over MQTT) and GPS position from a Traccar server.
- **Your data is yours:** export the whole account as a ZIP, import it on another server, and a `/legal` page says plainly what is stored and who sees it.

## Status

- **Works with** the Ebro S900, S800 and S700, and with the Omoda, Jaecoo, Chery and Lepas cars of Chery's European platform, which
  connect with the account of their brand's app. Cars of all three Ebro models use it every day.
- **Depends on each brand's cloud**, which has no public API: if it changes, something may stop working until EVbro adapts.
- **Help:** open an [issue](https://github.com/jcortizronda/EVbro/issues/new/choose) (Spanish or English). A security flaw goes through [SECURITY.md](SECURITY.md).

## Installation

Docker and twenty minutes. The step-by-step guide, for people who have never set up a server: **[docs/en/install.md](docs/en/install.md)**.

With Docker installed (the guide explains how), one command downloads, configures and starts it; it asks four questions and
tells you what to open at the end:

```bash
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/instalar.sh && bash instalar.sh --en
```

The image is `ghcr.io/jcortizronda/evbro`, for PCs (amd64) and Raspberry Pi or other 64-bit ARM boards: `latest` is the newest one that passed every test, and a version (`2026.12.1`, dated; see [CHANGELOG.md](CHANGELOG.md)) pins a specific one. Updating is `cd ~/evbro && bash actualizar.sh` (it backs up the database first and tells you how to go back). For HTTPS, phone alerts and backups, follow the guide. Found a security flaw? Report it privately: [SECURITY.md](SECURITY.md).

## Documentation

The [installation guide](docs/en/install.md) ([en español](docs/instalacion.md)) explains how to install it, put it behind HTTPS, back it up and update it.

## Languages

The app, the alerts, the car book and the console are in **Spanish, English and Portuguese**; every account picks its own in Settings → System.

## Support the project

If EVbro is useful to you, you can support its development:

[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/jcortizronda)
[![PayPal](https://img.shields.io/badge/PayPal-Donate-00457C?logo=paypal&logoColor=white)](https://www.paypal.me/jcortizronda/)

## Licence

[Elastic License 2.0](LICENSE): you may install it and use it on your server; offering it to others as a service needs the author's
permission. EVbro is not affiliated with Ebro, Chery, Omoda, Jaecoo or Lepas.
What EVbro ships that belongs to others (Leaflet, the Python packages…), with its licence: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
